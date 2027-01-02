"""Load the real product DAG file against a stubbed registry and Airflow."""
import io
import json
import os
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

DAG_FILE = Path(__file__).resolve().parents[1] / "compose/airflow/dags/data_products.py"
JOB = {"layer": "gold", "name": "x"}


def product(ident, **changes):
    return json.dumps({"id": ident, "bucket": "b", "version": "1", "jobs": [JOB], **changes})


def load(entries):
    """Return the loaded DAG ids, the options each DAG was created with, and the tasks."""
    created, tasks = {}, {}

    class Client:
        exceptions = types.SimpleNamespace(NoSuchBucket=type("NoSuchBucket", (Exception,), {}))

        def get_paginator(self, _):
            return self

        def paginate(self, **_):
            return [{"Contents": [{"Key": key} for key in entries]}]

        def get_object(self, Bucket, Key):
            return {"Body": io.BytesIO(entries[Key].encode())}

    class DAG:
        def __init__(self, dag_id, **options):
            self.dag_id = dag_id
            created[dag_id] = options

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Operator:
        def __init__(self, **options):
            self.options, self.after = options, set()
            tasks[options["task_id"]] = self

        def __rshift__(self, other):
            other.after.add(self.options["task_id"])
            return other

    ssh = "airflow.providers.ssh.operators.ssh"
    stubs = {name: types.ModuleType(name) for name in (
        "boto3", "botocore", "botocore.config", "airflow", "airflow.sdk", "airflow.providers",
        "airflow.providers.ssh", "airflow.providers.ssh.operators", ssh)}
    stubs["boto3"].client = lambda *_, **__: Client()
    stubs["botocore.config"].Config = lambda **_: None
    stubs["airflow.sdk"].DAG = DAG
    stubs[ssh].SSHOperator = Operator
    with mock.patch.dict(sys.modules, stubs), mock.patch.dict(os.environ, DP_S3_ENDPOINT="http://test"):
        loaded = runpy.run_path(str(DAG_FILE))
    return {name for name in loaded if name.startswith("dp_")}, created, tasks


class TestDataProducts(unittest.TestCase):
    def test_bad_entries_are_skipped_and_logged(self):
        bad = {
            "truncated": '{"id":',
            "not-an-object": "[]",
            "no-jobs": '{"id": "no-jobs"}',
            "bad-second-job": product("half", jobs=[JOB, {"layer": "gold"}]),
        }
        with self.assertLogs(level="ERROR") as logs:
            loaded, created, _ = load({"a": product("first-one"), **bad, "z": product("last")})
        self.assertEqual(loaded, {"dp_first_one", "dp_last"})
        self.assertEqual(len(logs.records), len(bad))
        # Airflow would otherwise load the half-built DAG by itself.
        self.assertIn("dp_half", created)
        self.assertTrue(all(options["auto_register"] is False for options in created.values()))

    def test_every_run_ends_by_telling_openmetadata(self):
        jobs = [{"layer": "gold", "name": "x"}, {"layer": "dq", "name": "gold"}]
        _, _, tasks = load({"a": product("sales-orders", jobs=jobs)})
        results, refresh = tasks["catalog.results"], tasks["catalog.refresh"]
        # Airflow fills in the time and the state of each job: platform-smoke.sh checks it with a real one.
        self.assertRegex(results.options["command"], r"%}publish-run results sales-orders {{ .*run_after.* }}"
                                                     r" gold\.x\.{{ states\['gold\.x'\] }} dq\.gold\.{{ states\['dq\.gold'\] }}$")
        self.assertEqual(refresh.options["command"], "publish-run refresh sales-orders")
        # Results also after a failed gate. The refresh, the last task, only after success: it decides the run's state,
        # which a last task that always runs would turn green.
        self.assertEqual((results.after, results.options["trigger_rule"]), ({"dq.gold"}, "all_done"))
        self.assertEqual(refresh.after, {"dq.gold", "catalog.results"})
        self.assertNotIn("trigger_rule", refresh.options)
        for task in (results, refresh):
            self.assertEqual(task.options["skip_on_exit_code"], 99)


if __name__ == "__main__":
    unittest.main()
