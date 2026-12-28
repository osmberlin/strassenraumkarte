#!/bin/bash
#
# Usage:
#   ./data_preparation.sh [--data <url|path>] [--bbox xmin,ymin,xmax,ymax]
#                         [--crs EPSG] [--refresh] [--skip-processing]
#                         [--parking <tilda-region>] [--parking-table <table>]
#                         [--clip-relation <osm relation id>] [--clip-fade <metres>] [--clip-line]
#
#   --data              OSM PBF source (URL or local path). If omitted, only SQL processing runs on the existing DB.
#   --bbox              Optional WGS84 extract before import (requires --data). Without --bbox the full PBF is
#                       imported, or, with --clip-relation, the bbox of that boundary + fade is used.
#   --crs               Project CRS as EPSG code (default: from env CRS / 3857). Used by osm2pgsql Lua import.
#   --refresh           Drop and recreate the public schema before import/processing.
#   --skip-processing   Skip SQL processing steps (import only, if --data is set).
#   --parking           TILDA region slug (e.g. parkraum-berlin-euvm): download street parking from
#                       tilda-geo.de into parking/street_parking.gpkg before import (uses --bbox if set).
#                       Needs TILDA_API_KEY (env or data/.env, see data/.env.example). Without it the
#                       existing files in parking/ are used.
#   --parking-table     TILDA export table for --parking (default: parkings).
#   --clip-relation     Optional: limit the map to this administrative boundary (OSM relation id,
#                       must be in the imported data). Data outside the boundary + fade is removed,
#                       labels are cut to the boundary (processing/sql/render_clip.sql); the
#                       renderer then writes only tiles touching that area and fades the map out.
#                       Without --bbox the extract is the boundary's bbox plus the fade.
#   --clip-fade         Fade width outside the boundary in metres (default: 250; 0 = hard edge).
#   --clip-line         Also draw the boundary as a red dash-dot line on the map (needs --clip-relation).
#
# After processing, render tables get a missing GIST index, a tid key for QGIS,
# and VACUUM ANALYZE (processing/sql/render_prepare.sql).
#

# postgres database specifications (override via env: DB_NAME, DB_USER, DB_HOST, DB_PORT, CRS)
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$DIR/.." && pwd)
# shellcheck source=db_config.sh
source "$DIR/db_config.sh"
# shellcheck source=../log_tee.sh
source "$REPO_ROOT/log_tee.sh"
# shellcheck source=../audit/lib.sh
source "$REPO_ROOT/audit/lib.sh"

# directories
OSM_DATA_DIR="$DIR/osm"
CALLER_PWD=$(pwd)

# lua file for osm2pgsql import
IMPORT_LUA="lua/osm_import.lua"

# parameters
# SQL tuning variables: processing/sql/params/params.sql (included by each script)
DATA_SOURCE="false"     # --data: URL or path to osm pbf. If omitted, only processing on existing DB.
DATA_EXTRACT="false"    # --bbox: optional osmium extract (e.g. 13.3924,52.4543,13.4859,52.5009)
DB_REFRESH="false"      # --refresh: drop/recreate public schema
SKIP_PROCESSING="false" # --skip-processing: skip SQL processing
PARKING_REGION=""       # --parking: TILDA region slug for street parking download
PARKING_TABLE="parkings" # --parking-table: TILDA export table
CLIP_RELATION=""        # --clip-relation: OSM boundary relation id (empty = no clip)
CLIP_FADE="250"         # --clip-fade: fade width outside the boundary in metres
CLIP_LINE="false"       # --clip-line: draw the boundary as a line

usage() {
  echo "Usage: $0 [--data <url|path>] [--bbox xmin,ymin,xmax,ymax] [--crs EPSG] [--refresh] [--skip-processing] [--parking <tilda-region>] [--parking-table <table>] [--clip-relation <id>] [--clip-fade <metres>] [--clip-line]"
}

# parse long options
while [[ $# -gt 0 ]]; do
  case "$1" in
    --data)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] --data requires a value." >&2
        usage
        exit 1
      fi
      DATA_SOURCE="$2"
      shift 2
      ;;
    --bbox)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] --bbox requires a value (xmin,ymin,xmax,ymax)." >&2
        usage
        exit 1
      fi
      DATA_EXTRACT="$2"
      shift 2
      ;;
    --crs)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] --crs requires an EPSG code (e.g. 3857)." >&2
        usage
        exit 1
      fi
      CRS="$2"
      export CRS
      shift 2
      ;;
    --parking|--parking-table)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] $1 requires a value." >&2
        usage
        exit 1
      fi
      if [[ "$1" == "--parking" ]]; then PARKING_REGION="$2"; else PARKING_TABLE="$2"; fi
      shift 2
      ;;
    --clip-relation)
      if ! [[ "${2:-}" =~ ^[0-9]+$ ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] --clip-relation requires an OSM relation id (number)." >&2
        usage
        exit 1
      fi
      CLIP_RELATION="$2"
      shift 2
      ;;
    --clip-fade)
      if ! [[ "${2:-}" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] --clip-fade requires a width in metres (>= 0)." >&2
        usage
        exit 1
      fi
      CLIP_FADE="$2"
      shift 2
      ;;
    --clip-line)
      CLIP_LINE="true"
      shift
      ;;
    --refresh)
      DB_REFRESH="true"
      shift
      ;;
    --skip-processing)
      SKIP_PROCESSING="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Unknown parameter: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if ! [[ "$CRS" =~ ^[0-9]+$ ]]; then
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Invalid --crs / CRS (expected EPSG code): $CRS" >&2
  exit 1
fi
export CRS

# Abort with an error message. The script has no `set -e`, so every step whose
# failure would only surface later as an unrelated error (missing tables in a
# later SQL file) must check its exit code and call this.
abort() {
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] $* Aborting script." >&2
  exit 1
}

echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Start script for updating strassenraumkarte data..."
echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Project CRS: EPSG:$CRS"

if [[ "$DATA_EXTRACT" != "false" && "$DATA_SOURCE" = "false" ]]; then
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [WARNING] Passed --bbox, but no --data. Skipping extract."
  DATA_EXTRACT="false"
fi

# resolve local --data paths relative to caller cwd (before cd into data/)
if [[ "$DATA_SOURCE" != "false" && ! "$DATA_SOURCE" =~ ^(http|https|ftp):// ]]; then
  if [[ "$DATA_SOURCE" = /* ]]; then
    :
  elif [[ -e "$CALLER_PWD/$DATA_SOURCE" ]]; then
    DATA_SOURCE="$CALLER_PWD/$DATA_SOURCE"
  elif [[ -e "$DIR/$DATA_SOURCE" ]]; then
    DATA_SOURCE="$DIR/$DATA_SOURCE"
  fi
fi

cd "$DIR"

# check data source:
if ! [ "$DATA_SOURCE" = "false" ]; then
  OSM_FILENAME=$(basename "$DATA_SOURCE")
  OSM_FILE="$OSM_DATA_DIR/$OSM_FILENAME"
  mkdir -p "$OSM_DATA_DIR"

  # if it's an URL, download data
  if [[ "$DATA_SOURCE" =~ ^(http|https|ftp):// ]]; then
    if curl -I -f -L -s -o /dev/null "$DATA_SOURCE"; then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Downloading osm data for data import..."
      curl -f -L --progress-bar -o "$OSM_FILE" "$DATA_SOURCE" \
        || abort "Download of $DATA_SOURCE failed."
    else
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Data source URL "$DATA_SOURCE" isn't valid/reachable. Aborting script."
      exit 1
    fi

  # if it's a local file path, use this data
  elif [[ -e "$DATA_SOURCE" ]]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Using osm file for data import..."
    OSM_FILE="$DATA_SOURCE"

  # abort if no valid data source is passed
  else
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] OSM data source "$DATA_SOURCE" isn't existing (neither a URL nor a valid local file path). Aborting script."
    exit 1
  fi

  # The boundary relation (complete, all members) for --clip-relation: gives
  # the extract bbox when --bbox is missing and is merged back into a bbox
  # extract (which cuts it) below.
  CLIP_FILE=""
  if [[ -n "$CLIP_RELATION" ]]; then
    CLIP_FILE="$OSM_DATA_DIR/clip_r${CLIP_RELATION}.osm.pbf"
    if ! osmium getid -r -O "$OSM_FILE" "r$CLIP_RELATION" -o "$CLIP_FILE" \
       || [[ "$(osmium fileinfo -e -g data.count.relations "$CLIP_FILE")" -lt 1 ]]; then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Boundary relation $CLIP_RELATION not found in $OSM_FILE. Aborting script." >&2
      rm -f "$CLIP_FILE"
      exit 1
    fi
    if [[ "$DATA_EXTRACT" = "false" ]]; then
      # bbox of all member nodes, widened by the fade (+2 % and 10 m slack, so
      # the extract surely covers boundary + fade; rounded outwards)
      CLIP_BBOX=$(osmium fileinfo -e -g data.bbox "$CLIP_FILE" | tr -d '()')
      DATA_EXTRACT=$(LC_NUMERIC=C awk -v b="$CLIP_BBOX" -v f="$CLIP_FADE" 'BEGIN {
        split(b, c, ",")
        m = f * 1.02 + 10
        lat = (c[2] + c[4]) / 2 * atan2(0, -1) / 180
        dy = m / 111320
        dx = m / (111320 * cos(lat))
        printf "%.6f,%.6f,%.6f,%.6f", int((c[1] - dx) * 1e6 - 1) / 1e6, int((c[2] - dy) * 1e6 - 1) / 1e6,
                                      int((c[3] + dx) * 1e6 + 1) / 1e6, int((c[4] + dy) * 1e6 + 1) / 1e6
      }')
      if ! [[ "$DATA_EXTRACT" =~ ^-?[0-9.]+,-?[0-9.]+,-?[0-9.]+,-?[0-9.]+$ ]]; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Could not determine the bbox of boundary relation $CLIP_RELATION. Aborting script." >&2
        exit 1
      fi
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] No --bbox given; using boundary relation $CLIP_RELATION + ${CLIP_FADE} m: $DATA_EXTRACT"
    fi
  fi

  # if required, extract area of interest from data source
  if ! [ "$DATA_EXTRACT" = "false" ]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Create osm data extract..."
    EXTRACT_FILE="$OSM_DATA_DIR/extract_$OSM_FILENAME"
    osmium extract -b "$DATA_EXTRACT" "$OSM_FILE" -o "$EXTRACT_FILE" -O -s smart \
      || abort "osmium extract (bbox $DATA_EXTRACT) failed."
    IMPORT_FILE=$EXTRACT_FILE
    # A bbox extract cuts the boundary relation; add it back complete (all members).
    if [[ -n "$CLIP_FILE" ]]; then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Add boundary relation $CLIP_RELATION (complete) to the extract..."
      MERGED_FILE="$OSM_DATA_DIR/extract_clip_$OSM_FILENAME"
      if ! osmium merge -O "$EXTRACT_FILE" "$CLIP_FILE" -o "$MERGED_FILE"; then
        echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Could not add boundary relation $CLIP_RELATION from $OSM_FILE. Aborting script." >&2
        exit 1
      fi
      IMPORT_FILE=$MERGED_FILE
    fi
  else
    IMPORT_FILE=$OSM_FILE
  fi
  [[ -n "$CLIP_FILE" ]] && rm -f "$CLIP_FILE"
fi

# street parking from TILDA (before touching the DB, so a failed download aborts early;
# after the data source, so a bbox derived from --clip-relation is used too)
if [[ -n "$PARKING_REGION" ]]; then
  if [[ "$SKIP_PROCESSING" = "true" ]]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [WARNING] --parking ignored with --skip-processing (street parking is imported during processing)."
  else
    PARKING_DL_ARGS=(--region "$PARKING_REGION" --table "$PARKING_TABLE" --out "$DIR/parking/street_parking.gpkg")
    if [[ "$DATA_EXTRACT" != "false" ]]; then
      PARKING_DL_ARGS+=(--bbox "$DATA_EXTRACT")
    fi
    if ! bash "$DIR/parking_download.sh" "${PARKING_DL_ARGS[@]}"; then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] Street parking download from TILDA failed. Aborting script." >&2
      exit 1
    fi
  fi
fi


# Both extensions are required: PostGIS everywhere, SFCGAL (CG_StraightSkeleton,
# CG_ApproximateMedialAxis) in label_highway.sql / roof_shape.sql and others.
# Checked before the import so a missing SFCGAL fails here and not ~20 minutes
# later in an unrelated SQL step.
ensure_extensions() {
  PGOPTIONS="${PGOPTIONS:-} -c client_min_messages=warning" psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -qc "CREATE EXTENSION IF NOT EXISTS postgis;" >/dev/null \
    || abort "Could not enable the PostGIS extension in '$DB_NAME' (is PostGIS installed? See Requirements in README.md)."
  PGOPTIONS="${PGOPTIONS:-} -c client_min_messages=warning" psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -qc "CREATE EXTENSION IF NOT EXISTS postgis_sfcgal;" >/dev/null \
    || abort "Could not enable the postgis_sfcgal extension in '$DB_NAME' (PostGIS SFCGAL support not installed? See Requirements in README.md)."
  # platform.sql needs directed line merging (ST_LineMerge(geom, true)): GEOS >= 3.11.
  local geos geos_major geos_minor
  geos=$(psql_base -d "$DB_NAME" -Atc "SELECT split_part(postgis_geos_version(), '-', 1)" 2>/dev/null)
  IFS=. read -r geos_major geos_minor _ <<< "$geos"
  [[ "$geos_major" =~ ^[0-9]+$ && "$geos_minor" =~ ^[0-9]+$ ]] \
    || abort "Could not determine the GEOS version of PostGIS (postgis_geos_version() returned '${geos}')."
  (( geos_major > 3 || (geos_major == 3 && geos_minor >= 11) )) \
    || abort "PostGIS is built against GEOS ${geos}; GEOS >= 3.11 is required (directed line merging in platform.sql). See Requirements in README.md."
}

# if required, refresh database
if [ "$DB_REFRESH" = "true" ]; then
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Refresh database..."
  psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" \
    || abort "Database refresh (DROP/CREATE SCHEMA public) failed."
  ensure_extensions
elif ! [[ -z "${IMPORT_FILE:-}" ]]; then
  # Ensure PostGIS is available before import (idempotent)
  ensure_extensions
fi

# import data if valid data source was provided
if ! [[ -z "${IMPORT_FILE:-}" ]]; then
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Importing OSM Data (CRS EPSG:$CRS)..."
  # CRS is read by lua/osm_import.lua via os.getenv("CRS")
  osm2pgsql -c -H "$DB_HOST" -P "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -O flex -S "$IMPORT_LUA" "$IMPORT_FILE" \
    || abort "osm2pgsql import failed (see its output above)."

  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Snapshot import lanes (for segment splitting on re-runs)..."
  psql_base -d "$DB_NAME" -v ON_ERROR_STOP=1 -c "DROP TABLE IF EXISTS lanes_import; CREATE TABLE lanes_import AS SELECT * FROM lanes;" \
    || abort "Snapshot of table lanes failed."
fi

# processing data (bunch of SQL processing steps for rendering and styling)
if [ "$SKIP_PROCESSING" = "true" ]; then
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Skipped OSM Data Processing."
else
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Processing OSM Data..."

  #          + # Script adds new tables only, no changes in existing tables
  #          * # Script changes existing tables
  #      00:00 # Script runtime (MM:SS) – Berlin Innenstadt (~180 km²; bbox 13.2746,52.4431,13.4849,52.5582)
  #              on a reference machine (32 GB RAM, i7-7700HQ × 8 CPU); total SQL ~22 min
  # Dependency # Information about requirements (tables) that must be generated earlier by other scripts

  # Optional mid-latitude from --bbox (WGS84 ymin,ymax → mean) for mercator scale.
  # LC_NUMERIC=C: awk must emit a dot decimal (de_DE would print "52,47…" which PostgreSQL rejects).
  BBOX_MID_LAT=""
  if [[ "$DATA_EXTRACT" != "false" ]]; then
    IFS=',' read -r _bbox_xmin _bbox_ymin _bbox_xmax _bbox_ymax <<< "$DATA_EXTRACT"
    if [[ -n "${_bbox_ymin:-}" && -n "${_bbox_ymax:-}" ]]; then
      BBOX_MID_LAT=$(LC_NUMERIC=C awk -v a="$_bbox_ymin" -v b="$_bbox_ymax" 'BEGIN { printf "%.8f", (a + b) / 2 }')
    fi
  fi

  run_sql() {
    # Pass CRS / optional bbox mid-lat so crs_scale.sql (and others) can read them.
    # ON_ERROR_STOP: abort the pipeline instead of cascading missing-table errors.
    # jit=off: on large extracts the planner cost crosses jit_optimize_above_cost and
    # LLVM spends minutes compiling the huge CASE/LATERAL expressions (e.g. tunnel_entrance).
    # max_parallel_workers_per_gather=0: parallel workers return rows in varying order,
    # which makes order-dependent steps (row_number() OVER (), DISTINCT ON / LIMIT 1 ties,
    # geometry aggregates) differ between runs. No measurable runtime cost (36 km²: 275 s vs 279 s).
    # perf_step only records timings when PERF_AUDIT_DIR is set (audit/README.md).
    if ! PGOPTIONS="${PGOPTIONS:-} -c jit=off -c max_parallel_workers_per_gather=0" \
      perf_step "sql:$(basename "$1")" "processing" -- psql_base -d "$DB_NAME" \
      -v ON_ERROR_STOP=1 \
      -v crs="$CRS" \
      -v bbox_mid_lat="$BBOX_MID_LAT" \
      -v driving_side="$DRIVING_SIDE" \
      -v clip_relation="$CLIP_RELATION" \
      -v clip_fade="$CLIP_FADE" \
      -v clip_line="$CLIP_LINE" \
      -f "$1"
    then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] SQL failed: $1" >&2
      exit 1
    fi
  }

  # + | 00:00 | must run before any metres()/line_offset use
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive CRS / Mercator scale factor..."
  run_sql "processing/sql/crs_scale.sql"

  # * | 00:25
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Interpolate forest trees..."
  run_sql "processing/sql/tree.sql"

  # * | 00:00 | Dependency: feature_node, building, barrier_way, highway from import; before feature_direction.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Orient wall-mounted advertising to walls..."
  run_sql "processing/sql/advertising_wall.sql"

  # * | 00:02
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Adjust feature direction..."
  run_sql "processing/sql/feature_direction.sql"

  # * | 00:00 | Dependency: landscape_way, tree from import; tree.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Generate trees along tree rows..."
  run_sql "processing/sql/tree_row.sql"

  # * | 00:01 | Dependency: feature_node, feature_way (power_*), railway_way, highway from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Orient and size power supports..."
  run_sql "processing/sql/power.sql"

  # * | 00:00 | Dependency: feature_node, feature_way (weir, dam, waterfall), waterway from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive flow direction of weirs, dams and waterfalls..."
  run_sql "processing/sql/water_feature_direction.sql"

  # * | 00:00 | Dependency: building outlines from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Remove elevators inside buildings..."
  run_sql "processing/sql/feature_elevator.sql"

  # * | 00:00
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Generate textures for pitches..."
  run_sql "processing/sql/pitch.sql"

  # * | 00:00 | Dependency: pitch_markings from pitch.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Convert table tennis areas to points..."
  run_sql "processing/sql/table_tennis.sql"

  # * | 01:32
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Process building outlines..."
  run_sql "processing/sql/building.sql"

  # * | 03:41 | Dependency: building outlines and height from building.sql; roof_lines from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive roof shapes..."
  run_sql "processing/sql/roof_shape.sql"

  # + | 01:00 | Dependency: building outlines and roof:shape from building.sql; must run after
  #           roof_shape.sql, which drops the tables of the same name
  # DESIGN_ROOFS=false skips the roof tables of the design styles (srk-render la / ink / bold)
  if [[ "${DESIGN_ROOFS:-true}" == "true" ]]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Roof masses, facets and ridge lines for the design styles..."
    run_sql "processing/sql/design_roofs.sql"
  fi

  # * | 00:15 | Dependency: building_parts from building.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Uniform housenumbers..."
  run_sql "processing/sql/housenumber.sql"

  # + | 00:01
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Generate tactile paving..."
  run_sql "processing/sql/tactile_paving.sql"

  # * | 00:08
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Prepare highway segments..."
  run_sql "processing/sql/highway_preparation.sql"

  # * | 00:06 | Dependency: highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive traffic_calming / barrier node direction and width from highway..."
  run_sql "processing/sql/node_highway_direction.sql"

  # * | 00:02 | Dependency: railway_node, railway_way from import; metres() from crs_scale.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive railway node direction from railway lines..."
  run_sql "processing/sql/node_railway_direction.sql"

  # + | 00:01 | Dependency: platform, railway_way from import; metres() from crs_scale.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Dissolve platforms and create platform shade..."
  run_sql "processing/sql/platform.sql"

  # + | 00:00 | Dependency: bus_stop_node, bus_stop_way, bus_stop_polygon from import; metres() from crs_scale.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Place bus stop signs at bus platforms..."
  run_sql "processing/sql/bus_stop.sql"

  # * | 00:04 | Dependency: highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Split lanes to highway segments..."
  run_sql "processing/sql/lanes_split.sql"

  # + | 00:02 | Dependency: highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Spread dual carriageway branches..."
  run_sql "processing/sql/lanes_spread_dual_carriageway.sql"

  # * | 00:01 | Dependency: highway, lanes from lanes_split.sql; highway_transformed from lanes_spread_dual_carriageway.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Spread oneway Y-junctions..."
  run_sql "processing/sql/lanes_spread_y_junctions.sql"

  # * | 00:05 | Dependency: lanes from lanes_split.sql; highway_transformed from lanes_spread_dual_carriageway.sql / lanes_spread_y_junctions.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Offset lanes..."
  run_sql "processing/sql/lanes_offset.sql"

  # * | 00:37 | Dependency: lanes from lanes_offset.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Compute lane connectivity (prev/next) ..."
  run_sql "processing/sql/lanes_connectivity.sql"

  # * | 00:04 | Dependency: lanes from lanes_connectivity.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Snap lane endpoints to connected neighbours ..."
  run_sql "processing/sql/lanes_connect_endpoints.sql"

  # + | 00:17 | Dependency: highway_transformed from lanes_spread_dual_carriageway.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create highway areas from centerlines..."
  run_sql "processing/sql/highway_area_centerline.sql"

  # * | 00:35 | Dependency: highway_areas, highway_junctions from highway_area_centerline.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create stop lines (road_marking_stop_lines)..."
  run_sql "processing/sql/road_marking_stop_lines.sql"

  # + | 00:15 | Dependency: highway_areas, highway_junctions from highway_area_centerline.sql; road_marking_way stop_line rows from road_marking_stop_lines.sql; lanes from lanes_connect_endpoints.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Clip lanes at junctions (road_marking_lanes_prepare)..."
  run_sql "processing/sql/road_marking_lanes_prepare.sql"

  # * | 00:04 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql; lanes, highway
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Barred area polygons..."
  run_sql "processing/sql/road_marking_barred_area.sql"

  # + | 00:11 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql; lanes, highway
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Separation lines..."
  run_sql "processing/sql/road_marking_separation.sql"

  # * | 00:12 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql; highway_areas from highway_area_centerline.sql; lanes, highway
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Lane divider markings..."
  run_sql "processing/sql/road_marking_lane_divider.sql"

  # * | 00:01 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql; highway_areas from highway_area_centerline.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Crossing edge markings..."
  run_sql "processing/sql/road_marking_crossing_edge.sql"

  # * | 00:05 | Dependency: lanes_clipped_for_arrows from road_marking_lanes_prepare.sql; lanes from lanes_connect_endpoints.sql; road_marking_stop_lines.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Turn lane arrows..."
  run_sql "processing/sql/road_marking_arrows.sql"

  # * | 00:00 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Snap directional road marking nodes..."
  run_sql "processing/sql/road_marking_nodes.sql"

  # * | 00:27 | Dependency: highway_areas from highway_area_centerline.sql; highway_junctions_clipping_areas from road_marking_lanes_prepare.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Merge centerline areas at junctions..."
  run_sql "processing/sql/highway_area_centerline_junctions.sql"

  # * | 00:15 | Dependency: highway_areas from highway_area_centerline_junctions.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Merge centerline areas into highway_area..."
  run_sql "processing/sql/highway_area_merge.sql"

  # + | 04:38 | Dependency: highway_transformed; highway_area from highway_area_merge.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create path/service areas from centerlines..."
  run_sql "processing/sql/highway_area_path_centerline.sql"

  # + | 00:01 | Dependency: highway_transformed; highway_area from highway_area_path_centerline.sql;
  #            highway_steps_tags from osm_import.lua
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Clip step lines to steps areas..."
  run_sql "processing/sql/highway_steps.sql"

  # * | 00:11 | Dependency: highway_transformed; highway_area from highway_area_merge.sql;
  #            highway_area_tunnel from highway_area_centerline.sql;
  #            railway_way / waterway / tunnel_way: shared OSM vertices (no distance snap)
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create tunnel entrance polygons..."
  run_sql "processing/sql/tunnel_entrance.sql"

  # * | 00:02 | Dependency: highway_area from highway_area_merge.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive surface for OSM highway_area without surface..."
  run_sql "processing/sql/highway_area_surface.sql"

  # + | 03:21 | Dependency: highway_area from highway_area_merge.sql;
  #            parking/street_parking.gpkg (TILDA) or parking/street_parking_lines.geojson
  PARKING_FILE=""
  if [ -f "$DIR/parking/street_parking.gpkg" ]; then
    PARKING_FILE="$DIR/parking/street_parking.gpkg"
  elif [ -f "$DIR/parking/street_parking_lines.geojson" ]; then
    PARKING_FILE="$DIR/parking/street_parking_lines.geojson"
  elif [ -f "$DIR/parking/street_parking.geojson" ]; then
    PARKING_FILE="$DIR/parking/street_parking.geojson"
  fi
  if [ -n "$PARKING_FILE" ]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Import street parking ($(basename "$PARKING_FILE")) and snap to carriageway edges..."
    OGR_PARKING_ARGS=(
      -f PostgreSQL
      "PG:dbname=${DB_NAME} host=${DB_HOST} port=${DB_PORT} user=${DB_USER}"
      "$PARKING_FILE"
      -nln street_parking_import
      -overwrite
      -t_srs "EPSG:${CRS}"
      -nlt LINESTRING
      -dim XY
      -lco GEOMETRY_NAME=geom
      -lco FID=fid
    )
    if [ "$DATA_EXTRACT" != "false" ]; then
      IFS=',' read -r _pxmin _pymin _pxmax _pymax <<< "$DATA_EXTRACT"
      OGR_PARKING_ARGS+=(-spat "$_pxmin" "$_pymin" "$_pxmax" "$_pymax" -spat_srs EPSG:4326)
    fi
    if ! ogr2ogr "${OGR_PARKING_ARGS[@]}"; then
      echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] ogr2ogr failed: $PARKING_FILE" >&2
      exit 1
    fi
    run_sql "processing/sql/street_parking.sql"
    # + | 01:01 | Dependency: street_parking; landuse
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Place vehicle points on street parking..."
    run_sql "processing/sql/street_parking_point.sql"
  else
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Skip street parking (no parking/street_parking.gpkg or *.geojson)."
    psql_base -d "$DB_NAME" -c "DROP TABLE IF EXISTS street_parking;"
    psql_base -d "$DB_NAME" -c "DROP TABLE IF EXISTS street_parking_point;"
  fi

  # * | 00:07 | Dependency: highway_area from highway_area_merge.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Derive street class for parking highway_area..."
  run_sql "processing/sql/highway_area_parking_class.sql"

  # * | 00:12 | Dependency: highway_area from highway_area_merge.sql; highway_transformed from lanes_spread_dual_carriageway.sql; lanes
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Parking road markings (outlines + symbols)..."
  run_sql "processing/sql/road_marking_parking.sql"

  # * | 00:01 | Dependency: lanes_clipped from road_marking_lanes_prepare.sql; highway_area from highway_area_merge.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Surface colour road markings (lanes + highway_area)..."
  run_sql "processing/sql/road_marking_colour.sql"

  # * | 00:04 | Dependency: highway_area (osm_feature) from import / highway_area_merge.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Split OSM area:highway polygons at centerline bends..."
  run_sql "processing/sql/highway_area_osm_bend_split.sql"

  # * | 00:11 | Dependency: highway_transformed from lanes_spread_dual_carriageway.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Get direction of area polygons (highway, landuse paving_stones/sett, road marking)..."
  run_sql "processing/sql/highway_area_direction.sql"

  # * | 00:01 | Dependency: road_marking_polygon.direction from highway_area_direction.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Generate restriction road marking patterns..."
  run_sql "processing/sql/road_marking_restriction.sql"

  # * | 00:45 | Dependency: highway_area from highway_area_merge.sql; highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Crossing road markings..."
  run_sql "processing/sql/road_marking_crossing.sql"

  # * | 00:03 | Dependency: highway_area from highway_area_merge.sql; zebra_stripe polygons from road_marking_crossing.sql; lanes, highway
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Buffer marking road markings..."
  run_sql "processing/sql/road_marking_buffer_marking.sql"

  # + | 00:17 | Dependency: highway from highway_preparation.sql; highway_area from highway_area_merge.sql; lanes.turn
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create one-way street lines..."
  run_sql "processing/sql/oneway.sql"

  # + | 00:00 | Dependency: highway_transformed; railway_way.bridge; bridge from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Generate generic bridge areas from lines..."
  run_sql "processing/sql/bridge_generic.sql"

  # + | 00:01 | Dependency: bridge (import + generic)
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create bridge shadow areas..."
  run_sql "processing/sql/bridge.sql"

  # + | 00:00
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Dissolve water body..."
  run_sql "processing/sql/water_body.sql"

  # + | 01:00 | Dependency: water_body_dissolved from water_body.sql; Python 3 + GDAL bindings + numpy; PostGIS >= 3.4 (ST_CoverageSimplify)
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Compute water depth shading..."
  if ! DB_NAME="$DB_NAME" DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_USER="$DB_USER" \
    python3 processing/water_depth.py; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [ERROR] processing/water_depth.py failed (Python GDAL bindings and numpy installed? See Requirements in README.md)" >&2
    exit 1
  fi

  # * | 00:00 | Dependency: water_body_dissolved from water_body.sql; feature_way from import
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Orient quay lines towards the water..."
  run_sql "processing/sql/quay.sql"

  # + | 00:01 | Dependency: water_body_dissolved from water_body.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Clip waterways..."
  run_sql "processing/sql/waterway.sql"

  # + | 00:02 | Dependency: water_body_dissolved from water_body.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create geometries for waterway labeling..."
  run_sql "processing/sql/label_waterway.sql"

  # + | 00:27 | Dependency: highway from highway_preparation.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Create geometries for highway labeling..."
  run_sql "processing/sql/label_highway.sql"

  # * | 00:03 | Dependency: barrier_node, barrier_way, highway; after scripts that cover/clip against kerbs
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Copy kerb=lowered/flush from nodes onto kerb lines, split flush;lowered..."
  run_sql "processing/sql/kerb_height.sql"

  # * | 00:01 | Dependency: barrier_way after kerb_height.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Open closed kerb rings for Lineburst offset..."
  run_sql "processing/sql/barrier_kerb_open_rings.sql"

  # * | 01:12 | Dependency: highway_area, highway. After scripts that snap to sharp
  #            carriageway edges (street parking, tunnel portals, road markings).
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Fringe informal paths and soft tracks..."
  run_sql "processing/sql/highway_area_fringe.sql"

  # + | 00:08 | Dependency: highway_area after fringe; building outlines from building.sql
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Clip highway areas to building outlines for passages..."
  run_sql "processing/sql/highway_area_building_passage.sql"

  # * | 00:00 | Optional boundary clip (--clip-relation); without it only creates an empty render_clip
  if [[ -n "$CLIP_RELATION" ]]; then
    echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Clip render tables to boundary relation $CLIP_RELATION (fade ${CLIP_FADE} m$([[ "$CLIP_LINE" == "true" ]] && echo ", boundary line"))..."
  fi
  run_sql "processing/sql/render_clip.sql"

  # + | 02:17 | GIST + tid key + VACUUM ANALYZE for every rendered table
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO]    - Index, tid key and VACUUM ANALYZE render tables..."
  run_sql "processing/sql/render_prepare.sql"

fi

echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Script completed."
exit 0