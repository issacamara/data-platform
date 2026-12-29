#!/usr/bin/env bash
# Deploy the demo products one after the other: deploy.sh good|bad [ID...]  (no ID: every product with a data.py)
# Needs KIT_DIR (the kit at KIT_REF) and the GCP_* variables. DEPLOY_PRODUCT replaces the per-product script in tests.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
data=${1:?usage: deploy.sh good|bad [ID...]}
shift
if [ $# -eq 0 ]; then
  for file in "$here"/products/*/data.py; do set -- "$@" "$(basename "$(dirname "$file")")"; done
fi
if [ -z "${DEPLOY_PRODUCT:-}" ]; then
  # Opened once: a second call would take the same local ports.
  tunnels=$(bash "${KIT_DIR:?}/template/deploy/scripts/iap_tunnels.sh" ozone:dp-ozone:9878:http nifi:dp-nifi:8443:https \
    airflow:dp-airflow:8080:http ranger:dp-ranger:6080:http openmetadata:dp-openmetadata:8585:http trino:dp-trino:8443:https) || exit 1
  eval "$tunnels"
fi
failed=()
for id in "$@"; do
  echo "::group::$id"
  bash "${DEPLOY_PRODUCT:-$here/deploy_product.sh}" "$id" "$data" || failed+=("$id")
  echo "::endgroup::"
done
if [ ${#failed[@]} -gt 0 ]; then
  echo "failed: ${failed[*]}"
  exit 1
fi
