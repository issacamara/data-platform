#!/usr/bin/env bash
set -euo pipefail

if [[ ! -f .setup-done ]]; then
  echo "Ranger setup started"
  umask 077
  python3 - <<'PY'
from pathlib import Path

properties = Path("install.properties")
overrides = Path("/config/install-overrides.properties").read_text().splitlines()
keys = {override.split("=", 1)[0] for override in overrides}
defaults = [line for line in properties.read_text().splitlines() if line.split("=", 1)[0] not in keys]
properties.write_text("\n".join(defaults + overrides) + "\n")
properties.chmod(0o600)
PY
  # Record the pinned installer's exit location without tracing its arguments.
  bash -c '
    exit() {
      local rc=${1:-$?}
      if (( rc != 0 )); then
        printf "Ranger installer exit=%d line=%d\n" "$rc" "${BASH_LINENO[0]}" >&2
      fi
      builtin exit "$rc"
    }
    source ./setup.sh
  ' ./setup.sh 2>&1 | python3 -W ignore::SyntaxWarning /config/report-setup.py
  touch .setup-done
  echo "Ranger setup finished"
fi

./ews/ranger-admin-services.sh start
pid=$(cat /var/run/ranger/rangeradmin.pid)
kill -0 "$pid"
echo "Ranger Admin process started"
tail --pid="$pid" -F /var/log/ranger/catalina.out &
log_pid=$!
trap 'kill -TERM "$pid"; wait "$log_pid"' TERM INT
wait "$log_pid"
