#!/bin/bash
#
# Usage:
#   ./render_tiles.sh [--bbox xmin,ymin,xmax,ymax] [--project path] [--out dir]
#                     [--zmin N] [--zmax N] [--metatile N|N,Z:M] [--gutter N]
#                     [--dpi N] [--background #rrggbb] [--format webp|png|jpg] [--quality N] [--jobs N|dynamic] [--resume] [--inside] [--tile-list FILE [--whole-metatiles|--adaptive-blocks]] [--no-clip]
#
#   --bbox         Optional WGS84 extent (xmin,ymin,xmax,ymax). Without it, the
#                  boundary clip area (if the DB has one, see --no-clip) or the
#                  combined project layer extent is used.
#   --project      QGIS project (.qgz/.qgs). Default: <repo>/style/strassenraumkarte.qgz
#   --out          Output directory for XYZ tiles. Default: <repo>/render/tiles
#   --zmin         Minimum zoom (default: 15)
#   --zmax         Maximum zoom (default: 20)
#   --metatile     Metatile size in tiles per side: N for every zoom, or N,Z:M to
#                  use M from zoom Z on (default: 8,18:16 = 8 below z18, 16 from
#                  z18); with --jobs dynamic only a single remaining worker under
#                  memory pressure gets smaller ones (min 2)
#   --gutter       Extra tiles around each metatile for labels/symbols (default: 1);
#                  rendered then discarded (not written)
#   --dpi          Render DPI (default: 96)
#   --background   Tile background colour as #rrggbb (default: #ededed)
#   --format       webp, png or jpg (default: webp)
#   --quality      JPEG/WebP quality 0-100 (default: 90; 100 = lossless WebP)
#   --jobs         QGIS workers: dynamic (default; grow by measured RAM, brake at
#                  95% RAM or on swap growth) or N >= 1 (1 = sequential)
#   --resume       Skip metatiles whose tiles are already in --out
#   --inside       Write only tiles fully inside the bbox (edge tiles are skipped)
#   --tile-list    Write only the tiles listed in FILE (z/x/y per line), with the
#                  metatiles of a full render of the bbox (incremental updates)
#   --whole-metatiles  With --tile-list: write every tile of the rendered metatiles
#   --adaptive-blocks  With --tile-list: render the listed tiles in the cheapest
#                  smaller blocks (quadtree down to 2x2) instead of whole metatiles
#   --no-clip      Ignore the boundary clip stored in the DB (data_preparation.sh
#                  --clip-relation): write all tiles of the bbox, no fade. Without
#                  a stored clip this changes nothing.
#
# Rendering uses a custom PyQGIS metatile loop (render/xyz_tiles.py) with
# per-metatile progress. Tiles are rendered directly in EPSG:3857; ground-metre
# symbol sizes use @mercator_scale (1/cos φ).
#

set -euo pipefail

# Prefer macOS QGIS.app PyQGIS when available (override with QGIS_APP / PYTHON).
# shellcheck source=qgis_env.sh
source "$(dirname "${BASH_SOURCE[0]}")/qgis_env.sh"
PYTHON="${PYTHON:-python3}"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)
# shellcheck source=../data/db_config.sh
source "$REPO_ROOT/data/db_config.sh"
# shellcheck source=../log_tee.sh
source "$REPO_ROOT/log_tee.sh"

BBOX=""
PROJECT="$REPO_ROOT/style/strassenraumkarte.qgz"
OUT="$REPO_ROOT/render/tiles"
ZMIN=15
ZMAX=20
METATILE=8,18:16
GUTTER=1
DPI=96
BACKGROUND="#ededed"
FORMAT="webp"
QUALITY=90
JOBS=""
RESUME="false"
INSIDE="false"
NO_CLIP="false"
TILE_LIST=""
WHOLE_METATILES="false"
ADAPTIVE_BLOCKS="false"

log() {
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [$1] $2"
}

usage() {
  echo "Usage: $0 [--bbox xmin,ymin,xmax,ymax] [--project path] [--out dir] [--zmin N] [--zmax N] [--metatile N|N,Z:M] [--gutter N] [--dpi N] [--background #rrggbb] [--format webp|png|jpg] [--quality N] [--jobs N|dynamic] [--resume] [--inside] [--tile-list FILE [--whole-metatiles|--adaptive-blocks]] [--no-clip]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bbox)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--bbox requires xmin,ymin,xmax,ymax"; usage; exit 1; }
      BBOX="$2"
      shift 2
      ;;
    --project)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--project requires a path"; usage; exit 1; }
      PROJECT="$2"
      shift 2
      ;;
    --out)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--out requires a directory"; usage; exit 1; }
      OUT="$2"
      shift 2
      ;;
    --zmin)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--zmin requires a number"; usage; exit 1; }
      ZMIN="$2"
      shift 2
      ;;
    --zmax)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--zmax requires a number"; usage; exit 1; }
      ZMAX="$2"
      shift 2
      ;;
    --metatile)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--metatile requires a size (N or N,Z:M)"; usage; exit 1; }
      METATILE="$2"
      shift 2
      ;;
    --gutter)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--gutter requires a number"; usage; exit 1; }
      GUTTER="$2"
      shift 2
      ;;
    --dpi)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--dpi requires a number"; usage; exit 1; }
      DPI="$2"
      shift 2
      ;;
    --background)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--background requires #rrggbb"; usage; exit 1; }
      BACKGROUND="$2"
      shift 2
      ;;
    --format)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--format requires webp, png or jpg"; usage; exit 1; }
      FORMAT="$2"
      shift 2
      ;;
    --quality)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--quality requires a number 0-100"; usage; exit 1; }
      QUALITY="$2"
      shift 2
      ;;
    --jobs)
      [[ -z "${2:-}" || "$2" == --* ]] && { log ERROR "--jobs requires dynamic or a number >= 1"; usage; exit 1; }
      JOBS="$2"
      shift 2
      ;;
    --resume)
      RESUME="true"
      shift
      ;;
    --tile-list)
      [[ -z "${2:-}" || "$2" == --* ]] && { echo "--tile-list requires a file" >&2; usage; exit 1; }
      TILE_LIST="$2"
      shift 2
      ;;
    --whole-metatiles)
      WHOLE_METATILES="true"
      shift
      ;;
    --adaptive-blocks)
      ADAPTIVE_BLOCKS="true"
      shift
      ;;
    --no-clip)
      NO_CLIP="true"
      shift
      ;;
    --inside)
      INSIDE="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log ERROR "Unknown parameter: $1"
      usage
      exit 1
      ;;
  esac
done

CALLER_PWD=$(pwd)
resolve_path() {
  local path="$1"
  if [[ "$path" = /* ]]; then
    echo "$path"
  elif [[ -e "$CALLER_PWD/$path" ]]; then
    echo "$CALLER_PWD/$path"
  else
    echo "$REPO_ROOT/$path"
  fi
}

PROJECT=$(resolve_path "$PROJECT")
OUT=$(resolve_path "$OUT")

if [[ ! -f "$PROJECT" ]]; then
  log ERROR "QGIS project not found: $PROJECT"
  exit 1
fi

if ! [[ "$ZMIN" =~ ^[0-9]+$ && "$ZMAX" =~ ^[0-9]+$ && "$ZMIN" -le "$ZMAX" ]]; then
  log ERROR "Invalid zoom range: zmin=$ZMIN zmax=$ZMAX"
  exit 1
fi

if ! [[ "$METATILE" =~ ^[1-9][0-9]*(,[0-9]+:[1-9][0-9]*)*$ ]]; then
  log ERROR "Invalid --metatile: $METATILE"
  exit 1
fi

if ! [[ "$GUTTER" =~ ^[0-9]+$ ]]; then
  log ERROR "Invalid --gutter: $GUTTER"
  exit 1
fi

bg_hex="${BACKGROUND#\#}"
if ! [[ "$bg_hex" =~ ^[0-9A-Fa-f]{6}$ ]]; then
  log ERROR "Invalid --background (expected #rrggbb): $BACKGROUND"
  exit 1
fi
BACKGROUND="#$(printf '%s' "$bg_hex" | tr '[:upper:]' '[:lower:]')"

case "$FORMAT" in
  webp|WEBP|png|PNG|jpg|jpeg|JPG|JPEG) ;;
  *)
    log ERROR "Invalid --format: $FORMAT (use webp, png or jpg)"
    exit 1
    ;;
esac

if ! [[ "$QUALITY" =~ ^[0-9]+$ && "$QUALITY" -ge 0 && "$QUALITY" -le 100 ]]; then
  log ERROR "Invalid --quality: $QUALITY (use 0-100)"
  exit 1
fi

if [[ -n "$JOBS" ]]; then
  jobs_lc="$(printf '%s' "$JOBS" | tr '[:upper:]' '[:lower:]')"
  if [[ "$jobs_lc" != "dynamic" ]] && ! [[ "$JOBS" =~ ^[0-9]+$ && "$JOBS" -ge 1 ]]; then
    log ERROR "Invalid --jobs: $JOBS (use dynamic or >= 1)"
    exit 1
  fi
fi

if [[ -n "$BBOX" ]]; then
  if ! [[ "$BBOX" =~ ^-?[0-9]+(\.[0-9]+)?,-?[0-9]+(\.[0-9]+)?,-?[0-9]+(\.[0-9]+)?,-?[0-9]+(\.[0-9]+)?$ ]]; then
    log ERROR "Invalid --bbox (expected xmin,ymin,xmax,ymax): $BBOX"
    exit 1
  fi
  IFS=',' read -r XMIN YMIN XMAX YMAX <<< "$BBOX"
  EXTENT="${XMIN},${YMIN},${XMAX},${YMAX} [EPSG:4326]"
  log INFO "Using bbox extent: $EXTENT"
else
  CLIP_EXTENT=""
  if [[ "$NO_CLIP" != "true" ]]; then
    # Boundary clip from data preparation (render_clip): its area is the extent.
    CLIP_EXTENT=$(psql_base -d "$DB_NAME" -At -v ON_ERROR_STOP=1 -c "
      SELECT format('%s,%s,%s,%s [EPSG:4326]',
                    round(ST_XMin(e)::numeric, 6), round(ST_YMin(e)::numeric, 6),
                    round(ST_XMax(e)::numeric, 6), round(ST_YMax(e)::numeric, 6))
      FROM (SELECT ST_Transform(clip, 4326)::box2d AS e FROM public.render_clip
            WHERE to_regclass('public.render_clip') IS NOT NULL LIMIT 1) s" 2>/dev/null || true)
  fi
  if [[ -n "$CLIP_EXTENT" ]]; then
    EXTENT="$CLIP_EXTENT"
    log INFO "No --bbox given; using the boundary clip area: $EXTENT"
  else
    log INFO "No --bbox given; computing combined project layer extent..."
    EXTENT=$("$PYTHON" "$SCRIPT_DIR/project_extent.py" "$PROJECT") || {
      log ERROR "Failed to determine project extent."
      exit 1
    }
    log INFO "Using project extent: $EXTENT"
  fi
fi

mkdir -p "$OUT"

log INFO "Starting PyQGIS metatile renderer..."
log INFO "  project=$PROJECT"
log INFO "  out=$OUT"
log INFO "  zoom=${ZMIN}-${ZMAX} metatile=$METATILE gutter=$GUTTER dpi=$DPI format=$FORMAT quality=$QUALITY jobs=${JOBS:-dynamic} bg=$BACKGROUND"

XYZ_ARGS=(
  --project "$PROJECT"
  --extent "$EXTENT"
  --out "$OUT"
  --zmin "$ZMIN"
  --zmax "$ZMAX"
  --metatile "$METATILE"
  --gutter "$GUTTER"
  --dpi "$DPI"
  --background "$BACKGROUND"
  --format "$FORMAT"
  --quality "$QUALITY"
)
[[ -n "$JOBS" ]] && XYZ_ARGS+=(--jobs "$JOBS")
[[ "$RESUME" = "true" ]] && XYZ_ARGS+=(--resume)
[[ "$INSIDE" = "true" ]] && XYZ_ARGS+=(--inside)
[[ "$NO_CLIP" = "true" ]] && XYZ_ARGS+=(--no-clip)
[[ -n "$TILE_LIST" ]] && XYZ_ARGS+=(--tile-list "$TILE_LIST")
[[ "$WHOLE_METATILES" == "true" ]] && XYZ_ARGS+=(--whole-metatiles)
[[ "$ADAPTIVE_BLOCKS" == "true" ]] && XYZ_ARGS+=(--adaptive-blocks)

exec "$PYTHON" "$SCRIPT_DIR/xyz_tiles.py" "${XYZ_ARGS[@]}"
