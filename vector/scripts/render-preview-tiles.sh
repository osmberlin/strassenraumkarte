#!/bin/bash
# Raster tiles for the online preview (`bun run preview:build`): QGIS and the Rust styles.
#   scripts/render-preview-tiles.sh [name…]     default: all; writes tmp/preview-tiles/<name>/{z}/{x}/{y}.webp
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=tmp/preview-tiles ZMIN=15 ZMAX=19
BBOX=13.4080,52.4695,13.4400,52.4860 # Schillerkiez and Hasenheide, all compare locations
export PGPASSWORD=${PGPASSWORD:-postgres} DB_PORT=${DB_PORT:-5433}
want() { [[ $# -eq 1 || " ${*:2} " == *" $1 "* ]]; }

rust() { # folder preset [env]
  echo "· $1"
  rm -rf "${OUT:?}/$1"
  env ${3:-} "${SRK_BIN:-rust/srk-render/target/release/srk-render}" --bbox "$BBOX" --zmin $ZMIN --zmax $ZMAX --layers "$2" \
    --metatile 4 --gutter 1 --workers 3 --format webp --quality 85 --out "$OUT/$1" --quiet
}

mkdir -p "$OUT"
want full-approx "$@" && rust full-approx full-approx
want la-cars "$@" && rust la-cars la SRK_CARS=on
want ink-cars "$@" && rust ink-cars ink SRK_CARS=on
want bold "$@" && rust bold bold
if want qgis "$@"; then
  echo "· qgis"
  source render/qgis_env.sh
  PGUSER=postgres "$PYTHON" render/xyz_tiles.py --project style/strassenraumkarte.qgz --extent "$BBOX EPSG:4326" \
    --out "$OUT/qgis" --zmin $ZMIN --zmax $ZMAX --quality 85 --jobs "${QGIS_JOBS:-3}"
fi
