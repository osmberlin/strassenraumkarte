# Tee stdout/stderr to logs/srk-*.log once per process tree.
# Source after REPO_ROOT is set. Nested scripts inherit SRK_LOG_FILE and skip.
#
# shellcheck shell=bash

if [[ -z "${SRK_LOG_FILE:-}" ]]; then
  if [[ -z "${REPO_ROOT:-}" ]]; then
    echo "log_tee.sh: REPO_ROOT must be set before sourcing" >&2
    return 1 2>/dev/null || exit 1
  fi
  mkdir -p "$REPO_ROOT/logs"
  export SRK_LOG_FILE="$REPO_ROOT/logs/srk-$(date +'%Y%m%d-%H%M%S').log"
  # Process substitution keeps the console live while appending to the file.
  # tee must outlive a lost console (closed terminal, ended preview server) and
  # Ctrl+C / SIGTERM, so the pipeline never dies of SIGPIPE and its final
  # messages still reach the log. GNU tee keeps writing the file on output
  # errors with --output-error=warn; other tee builds fall back to plain -a.
  if tee --output-error=warn </dev/null >/dev/null 2>&1; then
    _srk_tee=(tee -a --output-error=warn)
  else
    _srk_tee=(tee -a)
  fi
  exec > >(trap '' INT TERM HUP PIPE; exec "${_srk_tee[@]}" "$SRK_LOG_FILE") 2>&1
  unset _srk_tee
  echo "$(date +'%Y-%m-%d %H:%M:%S')  [INFO] Logging to $SRK_LOG_FILE"
fi
