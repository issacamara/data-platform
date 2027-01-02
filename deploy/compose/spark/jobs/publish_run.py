"""Tell OpenMetadata about the last run of a data product: publish_run.py results|refresh PRODUCT_ID [TIME JOB.STATE...].

results: how the run and its jobs ended, when Airflow gives them, and the newest result of every quality rule, passed or
failed, on the test case its deployment created.
refresh: when each table was last written and its size, then whether each data contract is kept, and which pipeline fills the
tables. Airflow runs it only when every gate passed.
A table or rule that OpenMetadata does not know yet is left to the deployment, which creates it after this run.
Exit code 99 when OpenMetadata cannot be told: Airflow shows the task as skipped, and the run's data stays good.
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from pyspark.sql import SparkSession

SKIPPED = 99  # data_products.py knows it too
SERVICE = "airflow"
STATES = {"success": "Successful", "failed": "Failed"}  # any other state of a finished run: the job did not run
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
                return json.loads(response.read() or "null")  # some writes are answered with nothing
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


def test_cases(api, table):
    """The test cases of a table and its columns, each with its last result."""
    query = urllib.parse.urlencode({"entityLink": f"<#E::table::{table}>", "includeAllTests": "true",
                                    "fields": "testCaseResult", "limit": 1000}, quote_via=urllib.parse.quote)
    return api("GET", f"dataQuality/testCases?{query}")["data"]


def results(api, rows):
    sent = 0
    for _, _, name, _, found in known_tables(api, rows):
        cases = {case["name"]: case for case in test_cases(api, name)}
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


def pipeline_name(product):
    return f"dp_{product.replace('-', '_')}"  # the DAG's name in data_products.py


def record(api, product, due, *jobs):
    """The run on the product's pipeline, which the first run creates. One entry per run: a repeated one replaces it."""
    name = pipeline_name(product)
    ended = [job.rpartition(".")[::2] for job in jobs]
    names = [job for job, _ in ended]
    tasks = [{"name": job, "downstreamTasks": names[number:number + 1]} for number, job in enumerate(names, 1)]
    pipeline = api("GET", f"pipelines/name/{SERVICE}.{name}?fields=tasks")
    if not pipeline:
        if not api("GET", f"services/pipelineServices/name/{SERVICE}"):
            api("PUT", "services/pipelineServices", {"name": SERVICE, "serviceType": "Airflow"})
        api("PUT", "pipelines", {"name": name, "service": SERVICE, "tasks": tasks})
    elif [(task["name"], task.get("downstreamTasks") or []) for task in pipeline.get("tasks") or []] != [
            (task["name"], task["downstreamTasks"]) for task in tasks]:
        api("PATCH", f"pipelines/{pipeline['id']}", [{"op": "add", "path": "/tasks", "value": tasks}])
    status = "Successful" if all(state == "success" for _, state in ended) else "Failed"
    api("PUT", f"pipelines/{SERVICE}.{name}/status", {
        "timestamp": int(due), "endTime": int(time.time() * 1000), "executionStatus": status,
        "taskStatus": [{"name": job, "executionStatus": STATES.get(state, "Skipped")} for job, state in ended]})
    print(f"{name}: run sent to OpenMetadata as {status}")


def lineage(api, product, rows):
    """Name the pipeline on the links between tables. The links themselves come from the product's deployment."""
    pipeline = api("GET", f"pipelines/name/{SERVICE}.{pipeline_name(product)}")
    if not pipeline:
        return
    linked = 0
    for _, _, name, ident, _ in known_tables(api, rows):
        graph = api("GET", f"lineage/table/name/{urllib.parse.quote(name, safe='')}?upstreamDepth=1&downstreamDepth=0")
        tables = {node["id"] for node in graph.get("nodes") or [] if node["type"] == "table"}
        for edge in graph.get("upstreamEdges") or []:
            known = ((edge.get("lineageDetails") or {}).get("pipeline") or {}).get("id")
            if edge["toEntity"] == ident and edge["fromEntity"] in tables and known != pipeline["id"]:
                api("PATCH", f"lineage/table/{edge['fromEntity']}/table/{ident}", [
                    {"op": "add", "path": "/pipeline", "value": {"id": pipeline["id"], "type": "pipeline"}}])
                linked += 1
    print(f"{linked} lineage links now name the pipeline")


def refresh(api, rows, written):
    for schema, table, _, ident, found in known_tables(api, rows):
        timestamp, count, size = written(schema, table)
        if timestamp:
            # OpenMetadata keeps the newest time, and the rest of the life cycle.
            api("PATCH", f"tables/{ident}", [{"op": "add", "path": "/lifeCycle", "value": {
                "updated": {"timestamp": timestamp, "accessedByAProcess": found[0]["data_product"]}}}])
            api("PUT", f"tables/{ident}/tableProfile", {"columnProfile": [], "tableProfile": {
                "timestamp": int(time.time() * 1000), "rowCount": count, "sizeInByte": size}})
            print(f"{schema}.{table}: refresh time and {count} rows sent to OpenMetadata")


def contracts(api, rows):
    """Check the contract of each gold table.

    OpenMetadata checks the schema, the semantics and the SLA. It cannot run the tests here, as it has no test runner, and
    says Aborted: their results are added to its answer. Every gate has passed when this runs, so a test that failed is a
    warning: it lowers the score, but does not fail the contract.
    """
    for schema, table, name, ident, _ in known_tables(api, [row for row in rows if row["layer"] == "gold"]):
        contract = api("GET", f"dataContracts/entity?entityId={ident}&entityType=table&fields=qualityExpectations")
        if not contract:
            continue
        answer = api("POST", f"dataContracts/{contract['id']}/validate")
        expected = {case["id"] for case in contract.get("qualityExpectations") or []}
        if expected and answer["contractExecutionStatus"] != "Running":  # a test runner completes a running one
            statuses = [(case.get("testCaseResult") or {}).get("testCaseStatus")
                        for case in test_cases(api, name) if case["id"] in expected]
            passed, failed = statuses.count("Success"), statuses.count("Failed")
            known = passed + failed
            sla = answer.get("slaValidation") or {}
            if (any((answer.get(part) or {}).get("failed") for part in ("schemaValidation", "semanticsValidation"))
                    or any(sla.get(term) is False for term in ("refreshFrequencyMet", "latencyMet", "availabilityMet"))):
                status = "Failed"
            else:
                status = "Success" if known == len(expected) else "Aborted"
            answer.update(contractExecutionStatus=status, result=f"{passed} of {len(expected)} quality tests passed"
                          + (f", {failed} failed as a warning" if failed else ""))
            if known:
                answer["qualityValidation"] = {"total": known, "passed": passed, "failed": failed,
                                               "qualityScore": 100 * passed / known}
            api("PUT", f"dataContracts/{contract['id']}/results", answer)
        print(f"{schema}.{table}: data contract {answer['contractExecutionStatus']}")


def main(what, product, *run):
    if what not in ("results", "refresh") or not SAFE.match(product):
        raise SystemExit("usage: publish_run.py results|refresh PRODUCT_ID")
    try:
        spark = SparkSession.builder.appName(f"{product}:catalog.{what}").getOrCreate()
        rows = [row.asDict() for row in spark.sql(NEWEST.format(product)).collect()]
        print(f"{len(rows)} quality rules read")
        if what == "results":
            api = connect()
            if run:
                record(api, product, *run)
            results(api, rows)
        else:
            api = connect()
            refresh(api, rows, lambda schema, table: spark.sql(f"""
                SELECT unix_millis(max(committed_at)), (SELECT count(*) FROM lakehouse.`{schema}`.`{table}`),
                       CAST(max_by(summary['total-files-size'], committed_at) AS bigint)
                FROM lakehouse.`{schema}`.`{table}`.snapshots""").first())
            contracts(api, rows)  # after the refresh times: they decide the SLA
            lineage(api, product, rows)
    except Exception as error:
        # Other messages could hold an answer of the server or a setting.
        print(f"OpenMetadata was not told: {error if isinstance(error, urllib.error.HTTPError) else type(error).__name__}")
        return SKIPPED
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: publish_run.py results|refresh PRODUCT_ID [TIME JOB.STATE...]")
    sys.exit(main(*sys.argv[1:]))
