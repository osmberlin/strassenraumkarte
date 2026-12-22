# Shared PostgreSQL connection defaults for Straßenraumkarte scripts.
# Override via environment variables if needed.

DB_NAME="${DB_NAME:-strassenraumkarte}"
DB_USER="${DB_USER:-postgres}"
DB_HOST="${DB_HOST:-localhost}"
DB_PORT="${DB_PORT:-5433}"

# Project CRS (EPSG code) for osm2pgsql import / PostGIS storage.
# Must match the QGIS project CRS (default: 3857 = WGS 84 / Pseudo-Mercator).
CRS="${CRS:-3857}"

# Driving side for the whole map: right = right-hand traffic, left = left-hand traffic.
# Single definition. Lua (lanes.lua) and SQL (public._processing_crs.driving_side) read it.
# Unset means right-hand traffic. An invalid value aborts import and processing.
DRIVING_SIDE="${DRIVING_SIDE:-right}"

# https://www.postgresql.org/docs/current/libpq-pgpass.html
export PGPASSFILE="${PGPASSFILE:-$HOME/.pgpass}"

# Default user for libpq tools (psql, osm2pgsql). Rendering sets DB_USER on each QGIS layer.
export PGUSER="${PGUSER:-$DB_USER}"

# Exported so osm2pgsql Lua (osm_import.lua) and helper scripts can read them.
export CRS
export DRIVING_SIDE

psql_base() {
  psql -U "$DB_USER" -h "$DB_HOST" -p "$DB_PORT" "$@"
}
