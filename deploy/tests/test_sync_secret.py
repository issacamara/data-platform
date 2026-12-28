import contextlib
import io
import json
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = str(Path(__file__).parents[1] / "sync-secret.py")


class SyncSecretTest(unittest.TestCase):
    def sync(self, access, wanted):
        calls = []

        def run(command, **options):
            calls.append((command[3], options.get("input")))
            return access if command[3] == "access" else subprocess.CompletedProcess(command, 0, "", "")

        with mock.patch("subprocess.run", run), mock.patch("sys.argv", ["sync", "p", "S"]), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(wanted))), contextlib.redirect_stdout(io.StringIO()):
            runpy.run_path(SCRIPT, run_name="__main__")
        return calls

    def version(self, code=0, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)

    def test_adds_a_version_only_on_a_change_and_keeps_other_keys(self):
        current = self.version(out='{"a": "1", "other": "kept"}')
        self.assertEqual(self.sync(current, {"a": "1"}), [("access", None)])
        added = self.sync(current, {"a": "2"})[1]
        self.assertEqual(json.loads(added[1]), {"a": "2", "other": "kept"})

    def test_an_empty_secret_gets_its_first_version(self):
        empty = self.version(1, err="ERROR: NOT_FOUND: Secret Version [latest] not found")
        self.assertEqual(json.loads(self.sync(empty, {"a": "1"})[1][1]), {"a": "1"})

    def test_an_unreadable_secret_is_not_overwritten(self):
        with self.assertRaises(SystemExit):
            self.sync(self.version(1, err="PERMISSION_DENIED"), {"a": "1"})


if __name__ == "__main__":
    unittest.main()
