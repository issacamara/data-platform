#!/usr/bin/env bash
# Validate an ODCS contract against the pinned release schema, and prove the check
# can fail by removing the required "kind" field.
set -euo pipefail

contract=${1:?usage: odcs-validate.sh CONTRACT.yaml}
work=$(mktemp -d)
python3 -m venv "$work/venv"
"$work/venv/bin/pip" install --quiet 'jsonschema==4.25.1' 'PyYAML==6.0.2'
curl -fsSL https://raw.githubusercontent.com/bitol-io/open-data-contract-standard/v3.0.2/schema/odcs-json-schema-v3.0.2.json \
  -o "$work/odcs.schema.json"
"$work/venv/bin/python" - "$work/odcs.schema.json" "$contract" <<'PY'
import json, sys, yaml
from jsonschema.validators import validator_for

schema = json.load(open(sys.argv[1]))
cls = validator_for(schema)
cls.check_schema(schema)
v = cls(schema)
contract = yaml.safe_load(open(sys.argv[2]))
v.validate(contract)
assert not v.is_valid({k: value for k, value in contract.items() if k != "kind"}), "contract without kind passed"
print("ODCS contract is valid and the negative check fails as expected")
PY
