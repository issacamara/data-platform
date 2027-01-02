"""publish_run.py with a stubbed Spark and OpenMetadata. publish-run-check.py runs it against the real OpenMetadata."""
import contextlib
import io
import os
import runpy
import sys
import types
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

with mock.patch.dict(sys.modules, {"pyspark": types.ModuleType("pyspark"), "pyspark.sql": mock.MagicMock()}):
    RUN = runpy.run_path(str(Path(__file__).resolve().parents[1] / "compose/spark/jobs/publish_run.py"))
GOLD = "trino.lakehouse.sales_gold.orders"


def row(**changes):
    return {"data_product": "sales.orders", "layer": "gold", "table_name": "orders", "rule": "orders.id.not-null",
            "observed": 0.0, "expected": "mustBe 0", "status": "Success", "description": None, "ts": 2000, **changes}


class Catalog:
    """OpenMetadata with one table, and the test case its deployment created for the rule of row()."""

    def __init__(self, last=None):
        case = {"name": "orders_id_not_null", "fullyQualifiedName": f"{GOLD}.id.orders_id_not_null"}
        self.cases = [{**case, "testCaseResult": {"timestamp": last}} if last else case]
        self.writes = []

    def __call__(self, method, path, body=None):
        path = urllib.parse.unquote(path)
        if method != "GET":
            self.writes.append((method, path, body))
            return {}
        if path.startswith("tables/name/"):
            return {"id": "t1"} if path == f"tables/name/{GOLD}" else None
        assert f"<#E::table::{GOLD}>" in path, path
        return {"data": self.cases}


def quiet(function, *args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        return function(*args), output.getvalue()


class ResultsTest(unittest.TestCase):
    def test_a_result_is_posted_on_its_test_case(self):
        om = Catalog(last=1000)
        quiet(RUN["results"], om, [row(status="Failed", observed=3.0)])
        (method, path, body), = om.writes
        self.assertEqual((method, path), ("POST", f"dataQuality/testCases/testCaseResults/{GOLD}.id.orders_id_not_null"))
        self.assertEqual((body["timestamp"], body["testCaseStatus"]), (2000, "Failed"))
        self.assertIn("3.0", body["result"])
        self.assertEqual(body["testResultValue"], [{"name": "value", "value": "3.0"}])

    def test_the_first_result_of_a_test_case(self):
        om = Catalog()
        quiet(RUN["results"], om, [row()])
        self.assertEqual(len(om.writes), 1)

    def test_a_known_result_is_not_sent_again(self):
        # An old failure sent again could reopen its incident.
        om = Catalog(last=2000)
        quiet(RUN["results"], om, [row(status="Failed")])
        self.assertEqual(om.writes, [])

    def test_what_the_catalog_does_not_know_yet_is_left_to_the_deployment(self):
        om = Catalog()
        _, output = quiet(RUN["results"], om, [row(table_name="new"), row(rule="orders.new.rule")])
        self.assertEqual(om.writes, [])
        self.assertIn("sales_gold.new", output)


class RefreshTest(unittest.TestCase):
    def test_each_table_gets_the_time_it_was_written(self):
        om = Catalog()
        written = mock.Mock(return_value=(5000, 42, 1234))
        quiet(RUN["refresh"], om, [row(), row(rule="another"), row(table_name="new")], written)
        written.assert_called_once_with("sales_gold", "orders")
        patch, (method, path, body) = om.writes
        self.assertEqual(patch, ("PATCH", "tables/t1", [
            {"op": "add", "path": "/lifeCycle", "value": {"updated": {"timestamp": 5000, "accessedByAProcess": "sales.orders"}}}]))
        self.assertEqual((method, path), ("PUT", "tables/t1/tableProfile"))
        self.assertEqual((body["tableProfile"]["rowCount"], body["tableProfile"]["sizeInByte"]), (42, 1234))
        self.assertEqual(body["columnProfile"], [])  # OpenMetadata fails without it

    def test_a_table_never_written_has_no_time(self):
        om = Catalog()
        quiet(RUN["refresh"], om, [row()], lambda *_: (None, 0, None))
        self.assertEqual(om.writes, [])


class RunTest(unittest.TestCase):
    TASKS = [{"name": "silver.orders", "downstreamTasks": ["dq.silver"]}, {"name": "dq.silver", "downstreamTasks": []}]

    def report(self, *jobs, pipeline=None, service=None):
        sent = []

        def om(method, path, body=None):
            if method == "GET":
                return pipeline if path.startswith("pipelines/") else service
            sent.append((method, path, body))

        quiet(RUN["record"], om, "sales-orders", "1700000000000", *jobs)
        return sent

    def test_the_first_run_creates_the_pipeline(self):
        service, pipeline, (method, path, body) = self.report("silver.orders.success", "dq.silver.success")
        self.assertEqual(service, ("PUT", "services/pipelineServices", {"name": "airflow", "serviceType": "Airflow"}))
        self.assertEqual(pipeline, ("PUT", "pipelines", {"name": "dp_sales_orders", "service": "airflow", "tasks": self.TASKS}))
        self.assertEqual((method, path), ("PUT", "pipelines/airflow.dp_sales_orders/status"))
        self.assertEqual((body["timestamp"], body["executionStatus"]), (1700000000000, "Successful"))
        self.assertGreater(body["endTime"], body["timestamp"])

    def test_a_failed_run(self):
        known = {"id": "p1", "tasks": self.TASKS}
        (_, _, body), = self.report("silver.orders.failed", "dq.silver.upstream_failed", pipeline=known)
        self.assertEqual(body["executionStatus"], "Failed")
        self.assertEqual(body["taskStatus"], [{"name": "silver.orders", "executionStatus": "Failed"},
                                              {"name": "dq.silver", "executionStatus": "Skipped"}])

    def test_changed_jobs_update_the_pipeline_and_nothing_else_of_it(self):
        patch, _ = self.report("silver.orders.success", "dq.silver.success", pipeline={"id": "p1", "tasks": self.TASKS[:1]})
        self.assertEqual(patch, ("PATCH", "pipelines/p1", [{"op": "add", "path": "/tasks", "value": self.TASKS}]))


class LineageTest(unittest.TestCase):
    def link(self, *edges, pipeline=True):
        sent = []

        def om(method, path, body=None):
            if method == "PATCH":
                sent.append((path, body))
            elif path.startswith("pipelines/"):
                return {"id": "p1"} if pipeline else None
            elif path.startswith("lineage/"):
                return {"nodes": [{"id": "raw", "type": "table"}, {"id": "flow", "type": "pipeline"}], "upstreamEdges": list(edges)}
            else:
                return {"id": "t1"}

        quiet(RUN["lineage"], om, "sales-orders", [row()])
        return sent

    def test_the_pipeline_is_added_to_the_links_between_tables(self):
        # The link from the NiFi flow already starts at a pipeline.
        (path, body), = self.link({"fromEntity": "raw", "toEntity": "t1", "lineageDetails": {"source": "Manual"}},
                                  {"fromEntity": "flow", "toEntity": "t1"})
        self.assertEqual(path, "lineage/table/raw/table/t1")
        self.assertEqual(body, [{"op": "add", "path": "/pipeline", "value": {"id": "p1", "type": "pipeline"}}])

    def test_a_known_link_is_not_sent_again(self):
        self.assertEqual(self.link({"fromEntity": "raw", "toEntity": "t1", "lineageDetails": {"pipeline": {"id": "p1"}}}), [])

    def test_without_pipeline(self):
        self.assertEqual(self.link({"fromEntity": "raw", "toEntity": "t1"}, pipeline=False), [])


class ContractTest(unittest.TestCase):
    def check(self, statuses=("Success", "Success"), expected=2, contract=True, **answer):
        """Validate the contract of the gold table: its tests have these statuses, and `answer` is OpenMetadata's own verdict."""
        answer = {"id": "r1", "timestamp": 1, "contractExecutionStatus": "Aborted", "result": "Failed to trigger DQ validation",
                  "slaValidation": {"refreshFrequencyMet": True, "latencyMet": True}, **answer}
        sent = []

        def om(method, path, body=None):
            if method == "PUT":
                sent.append((path, body))
            elif method == "POST":
                self.assertEqual((path, body), ("dataContracts/c1/validate", None))
                return dict(answer)
            elif path.startswith("tables/name/"):
                return {"id": "t1"}
            elif path.startswith("dataContracts/entity?"):
                self.assertIn("entityId=t1", path)
                return {"id": "c1", "qualityExpectations": [{"id": f"case{n}"} for n in range(expected)]} if contract else None
            else:
                return {"data": [{"id": f"case{n}", "name": "x", **({"testCaseResult": {"testCaseStatus": status}} if status else {})}
                                 for n, status in enumerate(statuses)] + [{"id": "other", "name": "y"}]}

        _, output = quiet(RUN["contracts"], om, [row(), row(layer="silver")])
        return sent, output

    def test_a_contract_that_is_kept(self):
        ((path, body),), _ = self.check()
        self.assertEqual(path, "dataContracts/c1/results")
        self.assertEqual((body["id"], body["contractExecutionStatus"]), ("r1", "Success"))  # the same result, completed
        self.assertEqual(body["qualityValidation"], {"total": 2, "passed": 2, "failed": 0, "qualityScore": 100.0})
        self.assertNotIn("trigger", body["result"])

    def test_a_warning_shows_but_does_not_fail_it(self):
        # Every gate passed before this runs, so a test that failed is one that does not stop a run.
        ((_, body),), _ = self.check(("Success", "Failed"))
        self.assertEqual(body["contractExecutionStatus"], "Success")
        self.assertIn("1 of 2 quality tests passed", body["result"])
        self.assertIn("warning", body["result"])
        self.assertEqual(body["qualityValidation"], {"total": 2, "passed": 1, "failed": 1, "qualityScore": 50.0})

    def test_what_openmetadata_finds_fails_it(self):
        for answer in ({"slaValidation": {"latencyMet": False}}, {"schemaValidation": {"failed": 1}}, {"semanticsValidation": {"failed": 2}}):
            ((_, body),), _ = self.check(**answer)
            self.assertEqual(body["contractExecutionStatus"], "Failed", answer)

    def test_an_sla_that_was_not_evaluated_does_not_fail_it(self):
        ((_, body),), _ = self.check(slaValidation={"message": "Not evaluated"})
        self.assertEqual(body["contractExecutionStatus"], "Success")

    def test_a_test_without_result_proves_nothing(self):
        self.assertEqual(self.check(("Success", "Aborted"))[0][0][1]["contractExecutionStatus"], "Aborted")
        ((_, body),), _ = self.check(("Success", None))
        self.assertEqual(body["contractExecutionStatus"], "Aborted")
        self.assertIn("1 of 2", body["result"])

    def test_openmetadata_decides_when_it_can(self):
        # Without tests its verdict is complete; while Running, a test runner of its own will complete it.
        self.assertEqual(self.check(expected=0, contractExecutionStatus="Success")[0], [])
        self.assertEqual(self.check(contractExecutionStatus="Running")[0], [])

    def test_a_table_without_contract(self):
        self.assertEqual(self.check(contract=False)[0], [])


class MainTest(unittest.TestCase):
    def run_main(self, *args, rows=(), login=None):
        spark = mock.MagicMock()
        spark.sql.return_value.collect.return_value = [mock.Mock(asDict=lambda r=r: r) for r in rows]
        env = {"OPENMETADATA_URL": "http://om", "OPENMETADATA_USER": "u", "OPENMETADATA_PASSWORD": "made-up-password"}
        changes = {"SparkSession": mock.Mock(**{"builder.appName.return_value.getOrCreate.return_value": spark}),
                   "connect": login or (lambda: Catalog())}
        with mock.patch.dict(RUN["main"].__globals__, changes), mock.patch.dict(os.environ, env):
            return quiet(RUN["main"], *args), spark

    def test_success(self):
        (code, output), spark = self.run_main("results", "sales-orders", rows=[row()])
        self.assertEqual(code, 0)
        self.assertIn("'sales-orders'", spark.sql.call_args[0][0])

    def test_contracts_are_checked_after_the_refresh_times(self):
        done = []
        steps = {name: (lambda *_, name=name: done.append(name)) for name in ("refresh", "contracts", "lineage")}
        with mock.patch.dict(RUN["main"].__globals__, steps):
            self.run_main("refresh", "sales-orders", rows=[row()])
        self.assertEqual(done, ["refresh", "contracts", "lineage"])

    def test_the_run_is_recorded_with_its_jobs(self):
        record = mock.Mock()
        with mock.patch.dict(RUN["main"].__globals__, record=record):
            self.run_main("results", "sales-orders", "1700000000000", "gold.x.success")
        self.assertEqual(record.call_args[0][1:], ("sales-orders", "1700000000000", "gold.x.success"))

    def test_openmetadata_down_skips_the_task(self):
        (code, output), _ = self.run_main("results", "sales-orders", rows=[row()],
                                          login=mock.Mock(side_effect=urllib.error.URLError("made-up-password")))
        self.assertEqual(code, RUN["SKIPPED"])
        self.assertIn("URLError", output)
        self.assertNotIn("made-up-password", output)

    def test_bad_arguments_are_refused(self):
        for args in (("other", "sales-orders"), ("results", "x' OR '1'='1")):
            with self.assertRaises(SystemExit):
                self.run_main(*args)


if __name__ == "__main__":
    unittest.main()
