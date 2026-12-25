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
    """Return the loaded DAG ids and the options each DAG was created with."""
    created = {}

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
        def __init__(self, **_):
            pass

        def __rshift__(self, other):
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
    return {name for name in loaded if name.startswith("dp_")}, created


class TestDataProducts(unittest.TestCase):
    def test_bad_entries_are_skipped_and_logged(self):
        bad = {
            "truncated": '{"id":',
            "not-an-object": "[]",
            "no-jobs": '{"id": "no-jobs"}',
            "bad-second-job": product("half", jobs=[JOB, {"layer": "gold"}]),
        }
        with self.assertLogs(level="ERROR") as logs:
            loaded, created = load({"a": product("first-one"), **bad, "z": product("last")})
        self.assertEqual(loaded, {"dp_first_one", "dp_last"})
        self.assertEqual(len(logs.records), len(bad))
        # Airflow would otherwise load the half-built DAG by itself.
        self.assertIn("dp_half", created)
        self.assertTrue(all(options["auto_register"] is False for options in created.values()))


if __name__ == "__main__":
    unittest.main()
