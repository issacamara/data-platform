"""publish_run.py against a running OpenMetadata: results and refresh times arrive once, and nothing else changes."""
import json
import os
import runpy
import sys
import time
import types
import urllib.parse
from pathlib import Path
from unittest import mock

os.environ.update(OPENMETADATA_URL="http://127.0.0.1:8585", OPENMETADATA_USER="om-admin@open-metadata.org",
                  OPENMETADATA_PASSWORD="Admin1234567")  # the fixed demo login  # pragma: allowlist secret
with mock.patch.dict(sys.modules, {"pyspark": types.ModuleType("pyspark"), "pyspark.sql": mock.MagicMock()}):
    run = runpy.run_path(str(Path(__file__).resolve().parents[1] / "compose/spark/jobs/publish_run.py"))
api = run["connect"]()
TABLE = "trino.lakehouse.runcheck_gold.orders"


def row(rule, ts, status="Success"):
    return {"data_product": "runcheck.orders", "layer": "gold", "table_name": "orders", "rule": rule, "observed": 0.0,
            "expected": "mustBe 0", "status": status, "description": None, "ts": ts}


api("PUT", "databaseSchemas", {"name": "runcheck_gold", "database": "trino.lakehouse"})
api("PUT", "tables", {"name": "orders", "databaseSchema": "trino.lakehouse.runcheck_gold",
                      "columns": [{"name": "id", "dataType": "INT"}]})
# As the kit creates them: one on a column, one on the table.
for name, link, kind, values in (
        ("orders_id_not_null", f"<#E::table::{TABLE}::columns::id>", "columnValuesToBeNotNull", []),
        ("orders_rows", f"<#E::table::{TABLE}>", "tableRowCountToBeBetween", [{"name": "minValue", "value": "1"}])):
    api("PUT", "dataQuality/testCases", {"name": name, "entityLink": link, "testDefinition": kind, "parameterValues": values})


def last(case):
    name = urllib.parse.quote(f"{TABLE}.{case}", safe="")
    return api("GET", f"dataQuality/testCases/name/{name}?fields=testCaseResult").get("testCaseResult") or {}


now = 1_700_000_000_000
posts = []


def watched(method, path, body=None):
    if method == "POST":
        posts.append(path)
    return api(method, path, body)


rows = [row("orders.id.not-null", now), row("orders.rows", now, "Failed"), {**row("x", now), "table_name": "unknown"}]
run["results"](watched, rows)
assert last("id.orders_id_not_null")["testCaseStatus"] == "Success", last("id.orders_id_not_null")
assert last("orders_rows")["testCaseStatus"] == "Failed", last("orders_rows")
run["results"](watched, rows)
assert len(posts) == 2, f"a known result was sent again: {posts}"
run["results"](watched, [row("orders.rows", now + 1000)])
assert last("orders_rows")["testCaseStatus"] == "Success", last("orders_rows")

path = f"tables/name/{TABLE}?fields=lifeCycle"
version = api("GET", path)["version"]
for written, expected in ((now, now), (now + 5000, now + 5000), (now, now + 5000)):
    run["refresh"](api, rows, lambda *_: written)
    table = api("GET", path)
    assert table["lifeCycle"]["updated"]["timestamp"] == expected, table["lifeCycle"]
assert table["version"] == version, "a refresh time made a new version of the table"

# The installation ran twice and the server restarted: the nightly check that would replace our results stays off.
schedule = api("GET", "apps/name/DataContractValidationApplication")["appSchedule"]
assert schedule["scheduleTimeline"] == "None" and not schedule.get("cronExpression"), schedule

# The contract, as the kit creates it. Its table was "refreshed" in 2023: the SLA is missed, whatever the tests say.
def contract(sla):
    table = api("GET", f"tables/name/{TABLE}")
    cases = [api("GET", f"dataQuality/testCases/name/{urllib.parse.quote(f'{TABLE}.{case}', safe='')}")
             for case in ("id.orders_id_not_null", "orders_rows")]
    api("PUT", "dataContracts", {
        "name": "runcheck_orders", "entity": {"id": table["id"], "type": "table"}, "entityStatus": "Approved",
        "schema": [{"name": "id", "dataType": "INT"}], "sla": sla,
        "qualityExpectations": [{"id": case["id"], "type": "testCase"} for case in cases]})


def verdict():
    found = api("GET", f"dataContracts/name/{TABLE}.dataContract_runcheck_orders?fields=latestResult")
    full = api("GET", f"dataContracts/{found['id']}/results/latest")
    assert full["contractExecutionStatus"] == found["latestResult"]["status"], (found["latestResult"], full)
    print("contract:", json.dumps(full))
    return full


daily = {"refreshFrequency": {"interval": 1, "unit": "day"}, "maxLatency": {"value": 1, "unit": "day"}}
contract(daily)
run["contracts"](api, rows)
missed = verdict()
assert missed["contractExecutionStatus"] == "Failed" and missed["qualityValidation"]["failed"] == 0, missed
run["refresh"](api, rows, lambda *_: int(time.time() * 1000) - 60_000)
run["contracts"](api, rows)
kept = verdict()
assert kept["contractExecutionStatus"] == "Success", kept
# The latency is not evaluated: that needs a profile of the table.
assert kept["slaValidation"]["refreshFrequencyMet"], kept
assert kept["qualityValidation"]["total"] == 2, kept
run["results"](api, [row("orders.rows", now + 2000, "Failed")])
run["contracts"](api, rows)
warned = verdict()
assert warned["contractExecutionStatus"] == "Success" and warned["qualityValidation"]["failed"] == 1, warned
print("publish-run: ok")
