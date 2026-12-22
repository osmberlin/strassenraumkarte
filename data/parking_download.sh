#!/bin/bash
#
# Download street parking lines from TILDA (tilda-geo.de) as GeoPackage.
#
# Usage:
#   ./parking_download.sh --region <slug> [--table parkings] [--bbox xmin,ymin,xmax,ymax]
#                         [--out parking/street_parking.gpkg]
#
#   --region   TILDA region slug, e.g. parkraum-berlin-euvm
#   --table    TILDA export table (default: parkings)
#   --bbox     Optional WGS84 bbox; without it TILDA exports the whole region
#   --out      Target file (default: data/parking/street_parking.gpkg)
#
# Credentials: TILDA_API_KEY from the environment, else from data/.env
# (see data/.env.example; keep it chmod 600 and never commit it).
# TILDA_BASE_URL overrides the server (default: https://tilda-geo.de).
#
# The key never appears on a command line, in the log or in an error message:
# curl reads the request from a config on stdin. The target file is only
# replaced after the download was checked to be a readable GeoPackage with
# features, so a failed download never leaves a broken or stale-looking file.
#

set -euo pipefail
# never trace this script (bash -x would print the API key into the log)
{ set +x; } 2>/dev/null

DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE="$DIR/.env"

REGION=""
TABLE="parkings"
BBOX=""
OUT="$DIR/parking/street_parking.gpkg"

log() { echo "$(date +'%Y-%m-%d %H:%M:%S')  [$1] $2" >&2; }
usage() { echo "Usage: $0 --region <slug> [--table parkings] [--bbox xmin,ymin,xmax,ymax] [--out file.gpkg]" >&2; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region|--table|--bbox|--out)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        log ERROR "$1 requires a value."
        usage
        exit 1
      fi
      case "$1" in
        --region) REGION="$2" ;;
        --table) TABLE="$2" ;;
        --bbox) BBOX="$2" ;;
        --out) OUT="$2" ;;
      esac
      shift 2
      ;;
    -h|--help) usage; exit 0 ;;
    *) log ERROR "Unknown parameter: $1"; usage; exit 1 ;;
  esac
done

if [[ -z "$REGION" ]]; then
  log ERROR "--region is required."
  usage
  exit 1
fi
# slugs and table names go into the URL path unescaped, so allow only safe characters
if ! [[ "$REGION" =~ ^[a-z0-9_-]+$ && "$TABLE" =~ ^[a-z0-9_]+$ ]]; then
  log ERROR "Invalid TILDA region or table name: $REGION / $TABLE"
  exit 1
fi

# --- API key -----------------------------------------------------------------
API_KEY="${TILDA_API_KEY:-}"
BASE_URL="${TILDA_BASE_URL:-}"
if [[ -f "$ENV_FILE" ]]; then
  if [[ -n "$(find "$ENV_FILE" -perm /077 2>/dev/null)" ]]; then
    log WARNING "$ENV_FILE is readable by others; run: chmod 600 $ENV_FILE"
  fi
  # parse only the keys we need; never source the file
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${line#*=}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    if [[ ${#value} -ge 2 && ( "$value" == \"*\" || "$value" == \'*\' ) ]]; then
      value="${value:1:${#value}-2}"
    fi
    case "$key" in
      TILDA_API_KEY) [[ -z "$API_KEY" ]] && API_KEY="$value" ;;
      TILDA_BASE_URL) [[ -z "$BASE_URL" ]] && BASE_URL="$value" ;;
    esac
  done < "$ENV_FILE"
fi
BASE_URL="${BASE_URL:-https://tilda-geo.de}"
BASE_URL="${BASE_URL%/}"

if [[ -z "$API_KEY" ]]; then
  log ERROR "No TILDA API key: set TILDA_API_KEY or add it to $ENV_FILE (see data/.env.example)."
  exit 1
fi
if [[ "$API_KEY" == *[$'\n\r"\\']* ]]; then
  log ERROR "TILDA_API_KEY contains invalid characters (quote, backslash or line break)."
  exit 1
fi
if [[ "$BASE_URL" == *[$'\n\r"\\ ']* ]] || [[ "$BASE_URL" != https://* && "$BASE_URL" != http://localhost* && "$BASE_URL" != http://127.0.0.1* ]]; then
  log ERROR "TILDA_BASE_URL must use https (got: $BASE_URL)."
  exit 1
fi

# --- request -----------------------------------------------------------------
QUERY=("format=gpkg")
BBOX_INFO="region bbox"
if [[ -n "$BBOX" ]]; then
  IFS=',' read -r _xmin _ymin _xmax _ymax _extra <<< "$BBOX"
  num='^-?[0-9]+(\.[0-9]+)?$'
  if [[ -n "${_extra:-}" ]] || ! [[ "${_xmin:-}" =~ $num && "${_ymin:-}" =~ $num && "${_xmax:-}" =~ $num && "${_ymax:-}" =~ $num ]]; then
    log ERROR "Invalid bbox (expected xmin,ymin,xmax,ymax): $BBOX"
    exit 1
  fi
  QUERY+=("minlon=$_xmin" "minlat=$_ymin" "maxlon=$_xmax" "maxlat=$_ymax")
  BBOX_INFO="bbox $BBOX"
fi
URL="$BASE_URL/api/export/$REGION/$TABLE?$(IFS='&'; echo "${QUERY[*]}")"

mkdir -p "$(dirname "$OUT")"
TMP=$(mktemp "$(dirname "$OUT")/.tilda_download.XXXXXX")
trap 'rm -f "$TMP"' EXIT
chmod 600 "$TMP"

log INFO "Downloading TILDA $REGION/$TABLE ($BBOX_INFO) from $BASE_URL ..."
# Request config on stdin: URL and key stay out of argv (ps, shell history) and the log.
# url-query URL-encodes the key.
set +e
HTTP_CODE=$(
  curl --config - --silent --show-error --location --proto '=https,http' \
    --retry 3 --retry-delay 10 --connect-timeout 30 --max-time 3600 \
    --output "$TMP" --write-out '%{http_code}' <<EOF
url = "$URL"
url-query = "apiKey=$API_KEY"
EOF
)
CURL_RC=$?
set -e
unset API_KEY

if [[ $CURL_RC -ne 0 ]]; then
  log ERROR "TILDA download failed (curl exit code $CURL_RC)."
  exit 1
fi
if [[ "$HTTP_CODE" != "200" ]]; then
  case "$HTTP_CODE" in
    401) reason="API key rejected" ;;
    403) reason="no access to this region" ;;
    404) reason="unknown region, or table '$TABLE' is not exported for it" ;;
    400) reason="invalid request (format or bbox)" ;;
    *)   reason="unexpected response" ;;
  esac
  # error bodies are short JSON messages from TILDA; show a bounded, single-line excerpt
  body=$(head -c 300 "$TMP" | tr -d '\r' | tr '\n' ' ')
  log ERROR "TILDA download failed: HTTP $HTTP_CODE ($reason). ${body:+Response: $body}"
  exit 1
fi

# --- check and replace ---------------------------------------------------------
if [[ "$(head -c 15 "$TMP")" != "SQLite format 3" ]]; then
  log ERROR "TILDA response is not a GeoPackage; keeping the existing file."
  exit 1
fi
FEATURES=$(ogrinfo -ro -so -al "$TMP" 2>/dev/null | awk -F': ' '/^Feature Count:/ { n += $2 } END { print n + 0 }')
if [[ "$FEATURES" -eq 0 ]]; then
  log ERROR "TILDA GeoPackage is unreadable or has no features; keeping the existing file."
  exit 1
fi

mv -f "$TMP" "$OUT"
trap - EXIT
chmod 644 "$OUT"
log INFO "Saved $FEATURES TILDA features to $OUT ($(du -h "$OUT" | cut -f1))."
