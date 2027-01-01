"""Tell OpenMetadata about the last run of a data product: publish_run.py results|refresh PRODUCT_ID.

results: the newest result of every quality rule, passed or failed, on the test case its deployment created.
refresh: when each table was last written. Airflow runs it only when every gate passed.
A table or rule that OpenMetadata does not know yet is left to the deployment, which creates it after this run.
Exit code 99 when OpenMetadata cannot be told: Airflow shows the task as skipped, and the run's data stays good.
"""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from pyspark.sql import SparkSession

SKIPPED = 99  # data_products.py knows it too
SAFE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
# The registry's id is the product's name in this table with a dash: network.outages is network-outages.
NEWEST = """SELECT * FROM (
  SELECT data_product, layer, table_name, rule, observed, expected, status, description, unix_millis(check_ts) AS ts,
         row_number() OVER (PARTITION BY table_name, rule ORDER BY check_ts DESC) AS rn
  FROM lakehouse.dq.check_results WHERE replace(data_product, '.', '-') = '{}') WHERE rn = 1"""


def connect():
    """A function that calls OpenMetadata and returns its answer, or None for a GET of something missing."""
    def api(method, path, body=None, headers=None):
        kind = "application/json-patch+json" if method == "PATCH" else "application/json"
        request = urllib.request.Request(
            f"{os.environ['OPENMETADATA_URL']}/api/v1/{path}", method=method,
            data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": kind, **(headers or login)})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404 and method == "GET":
                return None
            raise

    login = {}
    password = base64.b64encode(os.environ["OPENMETADATA_PASSWORD"].encode()).decode()
    token = api("POST", "users/login", {"email": os.environ["OPENMETADATA_USER"], "password": password})["accessToken"]
    login["Authorization"] = f"Bearer {token}"
    return api


def known_tables(api, rows):
    """(schema, table, its name in OpenMetadata, its id there, its rows) for each table OpenMetadata knows."""
    tables = {}
    for row in rows:
        schema = f"{row['data_product'].split('.')[0]}_{row['layer']}"
        tables.setdefault((schema, row["table_name"]), []).append(row)
    for (schema, table), found in sorted(tables.items()):
        name = f"trino.lakehouse.{schema}.{table}"
        entity = api("GET", f"tables/name/{urllib.parse.quote(name, safe='')}")
        if entity:
            yield schema, table, name, entity["id"], found
        else:
            print(f"{schema}.{table}: not in OpenMetadata yet")


def results(api, rows):
    sent = 0
    for _, _, name, _, found in known_tables(api, rows):
        query = urllib.parse.urlencode({"entityLink": f"<#E::table::{name}>", "includeAllTests": "true",
                                        "fields": "testCaseResult", "limit": 1000}, quote_via=urllib.parse.quote)
        cases = {case["name"]: case for case in api("GET", f"dataQuality/testCases?{query}")["data"]}
        for row in found:
            case = cases.get(re.sub(r"[^A-Za-z0-9_]", "_", row["rule"]))  # the name the deployment gives it
            # Sent once: an old failure sent again could reopen its incident.
            if not case or (case.get("testCaseResult") or {}).get("timestamp", 0) >= row["ts"]:
                continue
            api("POST", f"dataQuality/testCases/testCaseResults/{urllib.parse.quote(case['fullyQualifiedName'], safe='')}", {
                "timestamp": row["ts"], "testCaseStatus": row["status"],
                "result": row["description"] or f"observed={row['observed']} expected {row['expected']}",
                "testResultValue": [{"name": "value", "value": str(row["observed"])}]})
            sent += 1
    print(f"{sent} new quality results sent to OpenMetadata")


def refresh(api, rows, written):
    for schema, table, _, ident, found in known_tables(api, rows):
        timestamp = written(schema, table)
        if timestamp:
            # OpenMetadata keeps the newest time, and the rest of the life cycle.
            api("PATCH", f"tables/{ident}", [{"op": "add", "path": "/lifeCycle", "value": {
                "updated": {"timestamp": timestamp, "accessedByAProcess": found[0]["data_product"]}}}])
            print(f"{schema}.{table}: refresh time sent to OpenMetadata")


def main(what, product):
    if what not in ("results", "refresh") or not SAFE.match(product):
        raise SystemExit("usage: publish_run.py results|refresh PRODUCT_ID")
    try:
        spark = SparkSession.builder.appName(f"{product}:catalog.{what}").getOrCreate()
        rows = [row.asDict() for row in spark.sql(NEWEST.format(product)).collect()]
        print(f"{len(rows)} quality rules read")
        if what == "results":
            results(connect(), rows)
        else:
            refresh(connect(), rows, lambda schema, table: spark.sql(
                f"SELECT unix_millis(max(committed_at)) FROM lakehouse.`{schema}`.`{table}`.snapshots").first()[0])
    except Exception as error:
        # Other messages could hold an answer of the server or a setting.
        print(f"OpenMetadata was not told: {error if isinstance(error, urllib.error.HTTPError) else type(error).__name__}")
        return SKIPPED
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: publish_run.py results|refresh PRODUCT_ID")
    sys.exit(main(*sys.argv[1:]))
