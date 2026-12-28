"""storage-service.py against a fake NiFi."""
import contextlib
import io
import json
import runpy
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "compose/nifi/storage-service.py"
STORAGE = runpy.run_path(str(SCRIPT))
KEYS = {"admin_password": "Admin1234567", "OZONE_ACCESS_KEY_ID": "made-up-id", "OZONE_SECRET_ACCESS_KEY": "made-up-secret"}
SERVICE = "/controller-services/svc-1"


class NiFi:
    """Holds at most one controller service and, like NiFi, changes its state only some reads after the request."""

    def __init__(self, errors=(), refuse=None):
        self.service = None
        self.version = 0
        self.target = None
        self.writes = []
        self.errors = list(errors)
        self.refuse = refuse

    def open(self, request, **_):
        method, path = request.get_method(), request.full_url.split("/nifi-api")[1]
        if path == "/access/token":
            return io.BytesIO(b"token")
        body = json.loads(request.data) if request.data else None
        if self.refuse == method:
            raise urllib.error.HTTPError(path, 400, "bad", {}, io.BytesIO(request.data))
        return io.BytesIO(json.dumps(self.answer(method, path, body)).encode())

    def answer(self, method, path, body):
        if path == "/flow/process-groups/root":
            return {"processGroupFlow": {"id": "root"}}
        if path == "/flow/process-groups/root/controller-services":
            other = {"id": "other", "component": {"name": "other", "state": "ENABLED"}}
            return {"controllerServices": [other] + ([self.entity()] if self.service else [])}
        if method == "POST":
            assert path == "/process-groups/root/controller-services" and body["revision"] == {"version": 0}
            self.writes.append("create")
            self.service = {**body["component"], "id": "svc-1", "state": "DISABLED"}
            return self.entity()
        if method == "PUT":
            assert body["revision"] == {"version": self.version}, "stale revision"
            self.version += 1
            if path == SERVICE + "/run-status":
                self.writes.append(body["state"])
                self.target = body["state"]
                self.service["state"] = body["state"][:-2] + "ING"  # ENABLING or DISABLING
            else:
                assert path == SERVICE and self.service["state"] == "DISABLED", "update needs a disabled service"
                self.writes.append("update")
                self.service.update(body["component"])
            return self.entity()
        assert path == SERVICE
        entity = self.entity()
        if self.target and not (self.errors and self.target == "ENABLED"):
            self.service["state"], self.target = self.target, None
        return entity

    def entity(self):
        component = {key: value for key, value in self.service.items() if key != "properties"}
        if self.errors:
            component["validationErrors"] = self.errors
        return {"id": "svc-1", "revision": {"version": self.version}, "component": component}


def run(nifi, **changes):
    out = io.StringIO()
    with mock.patch("urllib.request.urlopen", nifi.open), mock.patch("time.sleep"), \
            mock.patch("sys.stdin", io.StringIO(json.dumps({**KEYS, **changes}))), contextlib.redirect_stdout(out):
        STORAGE["main"]()
    return json.loads(out.getvalue())


class StorageService(unittest.TestCase):
    def test_creates_and_enables(self):
        nifi = NiFi()
        self.assertEqual(run(nifi), {"changed": True, "state": "ENABLED", "validationErrors": []})
        self.assertEqual(nifi.writes, ["create", "ENABLED"])
        self.assertEqual(nifi.service["name"], "platform-storage")
        self.assertEqual(nifi.service["type"], "org.apache.nifi.processors.aws.credentials.provider.service."
                                               "AWSCredentialsProviderControllerService")
        self.assertEqual(nifi.service["properties"],
                         {"Access Key ID": "made-up-id", "Secret Access Key": "made-up-secret"})
        self.assertNotIn("made-up", nifi.service["comments"])

    def test_same_keys_touch_nothing(self):
        nifi = NiFi()
        run(nifi)
        nifi.writes.clear()
        self.assertEqual(run(nifi), {"changed": False, "state": "ENABLED", "validationErrors": []})
        self.assertEqual(nifi.writes, [])

    def test_changed_keys_disable_update_enable(self):
        for name in ("OZONE_ACCESS_KEY_ID", "OZONE_SECRET_ACCESS_KEY"):
            nifi = NiFi()
            run(nifi)
            nifi.writes.clear()
            self.assertEqual(run(nifi, **{name: "rotated"})["changed"], True)
            self.assertEqual(nifi.writes, ["DISABLED", "update", "ENABLED"])
            self.assertIn("rotated", nifi.service["properties"].values())

    def test_enables_a_service_left_disabled(self):
        nifi = NiFi()
        run(nifi)
        nifi.writes.clear()
        nifi.service["state"] = "DISABLED"
        self.assertEqual(run(nifi), {"changed": True, "state": "ENABLED", "validationErrors": []})
        self.assertEqual(nifi.writes, ["ENABLED"])

    def test_reports_a_service_that_does_not_enable(self):
        self.assertEqual(run(NiFi(errors=["not valid"])),
                         {"changed": True, "state": "ENABLING", "validationErrors": ["not valid"]})

    def test_an_error_answer_shows_no_key(self):
        with self.assertRaises(SystemExit) as stop:
            run(NiFi(refuse="POST"))
        self.assertIn("HTTP 400", str(stop.exception))
        self.assertNotIn("made-up", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
