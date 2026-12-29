#!/usr/bin/env bash
# Deploy one demo product with the publishing scripts of its own pipeline: deploy_product.sh ID good|bad
set -euo pipefail
id=${1:?} data=${2:?}
here=$(cd "$(dirname "$0")" && pwd)
out="$(mktemp -d)/project"
uv run --no-project --python 3.12 --with pyyaml python "$here/build_product.py" "$id" --kit "${KIT_DIR:?}" --out "$out"
cd "$out"
export PYTHONPATH=src:deploy/scripts DP_ENV=demo
py=.venv/bin/python
run="demo_${GITHUB_RUN_ID:-0}_${GITHUB_RUN_ATTEMPT:-1}"

"$py" deploy/scripts/check_secrets_exist.py
# First: it refuses a product someone made by hand, before anything of theirs is replaced. And once published, the
# publisher's catalog entry could no longer be told from a hand-made one.
credentials=$("$py" -c 'from _common import base_url, cfg, secrets
c = cfg()
print(base_url(c, "openmetadata"), secrets.get(c, c["openmetadata"]["secret_ref"])["jwt"])')
read -r OM_URL OM_TOKEN <<<"$credentials"
echo "::add-mask::$OM_TOKEN"
OM_URL="$OM_URL" OM_TOKEN="$OM_TOKEN" python3 "$here/seed_catalog.py" "$id"
if [ "$data" = bad ]; then
  "$py" deploy/scripts/publish_nifi.py --data bad
  "$py" deploy/scripts/run_dag.py "$run" --expect-failed-at dq.bronze
  "$py" deploy/scripts/publish_dq_results.py --strict
  exit 0
fi

"$py" deploy/scripts/publish_bundle.py
"$py" deploy/scripts/publish_nifi.py
"$py" deploy/scripts/run_dag.py "$run"
"$py" deploy/scripts/publish_ranger.py
"$py" deploy/scripts/scan_trino.py
"$py" deploy/scripts/publish_openmetadata.py
"$py" deploy/scripts/publish_dq_results.py --strict
"$py" deploy/scripts/check_published.py
