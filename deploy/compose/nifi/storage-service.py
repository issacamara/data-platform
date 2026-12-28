"""Give NiFi the storage keys once, as the controller service `platform-storage` that every flow uses.

Usage: storage-service.py, with a JSON object on stdin: admin_password, OZONE_ACCESS_KEY_ID, OZONE_SECRET_ACCESS_KEY.
"""

import hashlib
import json
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

NAME = "platform-storage"
TYPE = "org.apache.nifi.processors.aws.credentials.provider.service.AWSCredentialsProviderControllerService"
base = "https://localhost:8443/nifi-api"
# shortcut: NiFi's self-signed certificate is not verified on loopback; use a CA-signed one before exposing it.
tls = ssl._create_unverified_context()


def main():
    secrets = json.load(sys.stdin)
    keys = {"Access Key ID": secrets["OZONE_ACCESS_KEY_ID"], "Secret Access Key": secrets["OZONE_SECRET_ACCESS_KEY"]}
    # NiFi never gives a sensitive value back, so the comment records which keys the service holds.
    digest = "sha256:" + hashlib.sha256(json.dumps(keys).encode()).hexdigest()
    token = ""

    def call(method, path, body=None, form=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, context=tls, timeout=30) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            detail = error.read().decode()
            for value in (secrets["admin_password"], *keys.values()):
                detail = detail.replace(value, "***")
            sys.exit(f"{method} {path} -> HTTP {error.code}: {detail[:300]}")
        return text if form is not None else json.loads(text or "{}")

    def set_state(service, state):
        """Ask for a state and wait for it: NiFi gets there after it has answered."""
        path = f"/controller-services/{service['id']}"
        # NiFi 2 stops the processors that use a service before it disables it.
        call("PUT", path + "/run-status", {"revision": service["revision"], "state": state})
        for _ in range(60):
            service = call("GET", path)
            if service["component"]["state"] == state:
                break
            time.sleep(1)
        return service

    token = call("POST", "/access/token", form={"username": "admin", "password": secrets["admin_password"]})
    root = call("GET", "/flow/process-groups/root")["processGroupFlow"]["id"]
    services = call("GET", f"/flow/process-groups/{root}/controller-services")["controllerServices"]
    service = next((found for found in services if found["component"]["name"] == NAME), None)
    changed = True
    if service is None:
        service = call("POST", f"/process-groups/{root}/controller-services", {
            "revision": {"version": 0},
            "component": {"type": TYPE, "name": NAME, "comments": digest, "properties": keys},
        })
    elif service["component"].get("comments") != digest:
        if service["component"]["state"] != "DISABLED":
            service = set_state(service, "DISABLED")
        service = call("PUT", f"/controller-services/{service['id']}", {
            "revision": service["revision"],
            "component": {"id": service["id"], "comments": digest, "properties": keys},
        })
    else:
        changed = service["component"]["state"] != "ENABLED"
    if service["component"]["state"] != "ENABLED":
        service = set_state(service, "ENABLED")
    component = service["component"]
    print(json.dumps({"changed": changed, "state": component["state"],
                      "validationErrors": component.get("validationErrors", [])}))


if __name__ == "__main__":
    main()
