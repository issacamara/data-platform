"""Build a GenerateFlowFile -> PublishKafka flow through the NiFi REST API and run it once.

Usage: smoke-flow.py BOOTSTRAP TOPIC MARKER, with the admin password on stdin.
"""

import json
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

bootstrap, topic, marker = sys.argv[1:4]
password = sys.stdin.readline().rstrip("\n")
base = "https://localhost:8443/nifi-api"
# shortcut: NiFi's self-signed certificate is not verified on loopback; use a CA-signed one before exposing it.
tls = ssl._create_unverified_context()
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
        sys.exit(f"{method} {path} -> HTTP {error.code}: {error.read().decode()[:300]}")
    return text if form is not None else json.loads(text or "{}")


def create(path, component):
    return call("POST", path, {"revision": {"version": 0}, "component": component})["id"]


def require_valid(kind, ident):
    component = call("GET", f"/{kind}/{ident}")["component"]
    if component.get("validationErrors"):
        sys.exit(f"{component['name']} is invalid: {component['validationErrors']}")


def set_state(kind, ident, state):
    revision = call("GET", f"/{kind}/{ident}")["revision"]
    call("PUT", f"/{kind}/{ident}/run-status", {"revision": revision, "state": state})


token = call("POST", "/access/token", form={"username": "demo-admin", "password": password})
root = call("GET", "/flow/process-groups/root")["processGroupFlow"]["id"]
group = create(f"/process-groups/{root}/process-groups", {"name": f"install-smoke-{marker}"})

service = create(f"/process-groups/{group}/controller-services", {
    "type": "org.apache.nifi.kafka.service.Kafka3ConnectionService",
    "name": "kafka",
    "properties": {"bootstrap.servers": bootstrap, "security.protocol": "PLAINTEXT"},
})
set_state("controller-services", service, "ENABLED")
for _ in range(30):
    if call("GET", f"/controller-services/{service}")["component"]["state"] == "ENABLED":
        break
    time.sleep(2)
else:
    sys.exit("Kafka connection service did not enable")

generate = create(f"/process-groups/{group}/processors", {
    "type": "org.apache.nifi.processors.standard.GenerateFlowFile",
    "name": "generate",
    "config": {"properties": {"Data Format": "Text", "Custom Text": marker}},
})
publish = create(f"/process-groups/{group}/processors", {
    "type": "org.apache.nifi.kafka.processors.PublishKafka",
    "name": "publish",
    "config": {
        "properties": {
            "Kafka Connection Service": service,
            "Topic Name": topic,
            "Transactions Enabled": "false",
        },
        "autoTerminatedRelationships": ["success", "failure"],
    },
})
create(f"/process-groups/{group}/connections", {
    "source": {"id": generate, "groupId": group, "type": "PROCESSOR"},
    "destination": {"id": publish, "groupId": group, "type": "PROCESSOR"},
    "selectedRelationships": ["success"],
})
# A processor is only valid once its relationships are connected or terminated.
for ident in (generate, publish):
    require_valid("processors", ident)
set_state("processors", publish, "RUNNING")
set_state("processors", generate, "RUN_ONCE")
print(f"NiFi flow published marker {marker}")
