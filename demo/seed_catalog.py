#!/usr/bin/env python3
"""Record a demo product's owner and approval in OpenMetadata: seed_catalog.py PRODUCT_ID (OM_URL and OM_TOKEN)

The entry says it is demo data. Run it before the product is published, or the publisher creates the entry first.
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

LABEL = "Demo data: this request and its approval were recorded by the platform installation, not by people. "
TIERS = {"public": "Public", "internal": "Internal", "confidential": "Confidential", "pii": "PII", "restricted": "Restricted"}


def table(columns: list[str], rows: list[list[str]]) -> dict:
    return {"columns": columns, "rows": [dict(zip(columns, row)) for row in rows]}


def fields(request: dict) -> dict:
    """The data request form of seed-requests.py, filled from request.json."""
    tables = request["goldTables"]
    return {
        "decisionSupported": request["decisionSupported"],
        "consumers": request["consumers"],
        "refreshFrequency": [request["refreshFrequency"].title()],
        "goldTables": table(["Table", "One row per"], [[t["name"], t["oneRowPer"]] for t in tables]),
        "goldColumns": table(["Table", "Column", "Meaning or calculation", "Classification"],
                             [[t["name"], c["name"], c["meaning"], TIERS[c["classification"]]]
                              for t in tables for c in t["columns"]]),
        "qualityMetrics": table(["Table", "What is checked", "Dimension", "Target"],
                                [[m["table"], m["check"], m["dimension"], m["target"]] for m in request["qualityMetrics"]]),
        "accessGroup": request["accessGroup"],
        "readyForReview": ["No"],  # so that neither the approval workflow nor request-sync acts on it
    }


def seed(api, request: dict) -> None:
    name = request["name"]
    product = api("GET", f"dataProducts/name/{name}")
    if product is None:
        owner = api("GET", f"users/name/{request['owners'][0]}")["id"]
        product = api("POST", "dataProducts", {
            "name": name, "description": LABEL + request["decisionSupported"], "domains": [request["domain"]],
            "owners": [{"id": owner, "type": "user"}], "extension": fields(request)})
    elif not str(product.get("description", "")).startswith(LABEL):
        raise SystemExit(f"data product {name}: someone made it by hand, so the demo leaves it alone. Rename or delete it.")
    if product.get("entityStatus") != "Approved":
        api("PATCH", f"dataProducts/{product['id']}", [{"op": "add", "path": "/entityStatus", "value": "Approved"}])


def openmetadata(method, path, body=None):
    """The answer as JSON, or None when there is no such thing."""
    content = "application/json-patch+json" if method == "PATCH" else "application/json"
    request = urllib.request.Request(
        f"{os.environ['OM_URL']}/api/v1/{path}", data=None if body is None else json.dumps(body).encode(), method=method,
        headers={"Authorization": f"Bearer {os.environ['OM_TOKEN']}", "Content-Type": content})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404 and method == "GET":
            return None
        raise SystemExit(f"{method} {path}: {error.code} {error.read().decode(errors='replace')[:500]}") from None


if __name__ == "__main__":
    request_file = Path(__file__).resolve().parent / "products" / sys.argv[1] / "request.json"
    seed(openmetadata, json.loads(request_file.read_text(encoding="utf-8")))
