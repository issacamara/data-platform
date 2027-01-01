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
        written = mock.Mock(return_value=5000)
        quiet(RUN["refresh"], om, [row(), row(rule="another"), row(table_name="new")], written)
        written.assert_called_once_with("sales_gold", "orders")
        self.assertEqual(om.writes, [("PATCH", "tables/t1", [
            {"op": "add", "path": "/lifeCycle", "value": {"updated": {"timestamp": 5000, "accessedByAProcess": "sales.orders"}}}])])

    def test_a_table_never_written_has_no_time(self):
        om = Catalog()
        quiet(RUN["refresh"], om, [row()], lambda *_: None)
        self.assertEqual(om.writes, [])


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
