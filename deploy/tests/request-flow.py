"""Data request checks against a running OpenMetadata with the demo accounts."""
import base64
import json
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8585/api/v1"
OWNER_FIELDS = {
    "decisionSupported": "Where to spend the retention budget next quarter.",
    "consumers": "The retention team, every Monday.",
    "refreshFrequency": ["Monthly"],
    "goldTables": {"columns": ["Table", "One row per"],
                   "rows": [{"Table": "churn_monthly", "One row per": "region and month"}]},
    "goldColumns": {"columns": ["Table", "Column", "Meaning or calculation", "Classification"],
                    "rows": [{"Table": "churn_monthly", "Column": "churn_rate",
                              "Meaning or calculation": "Customers lost / customers at start",
                              "Classification": "Internal"}]},
    "qualityMetrics": {"columns": ["Table", "What is checked", "Dimension", "Target"],
                       "rows": [{"Table": "churn_monthly", "What is checked": "One row per region and month",
                                 "Dimension": "Uniqueness", "Target": "0 duplicates"}]},
    "readyForReview": ["No"],
}
PROPERTIES = {*OWNER_FIELDS, "accessGroup", "targetProduct", "requestIssue", "repository"}


def call(token, method, path, body=None):
    """Return the HTTP status and the JSON answer."""
    content = "application/json-patch+json" if method == "PATCH" else "application/json"
    headers = {"Content-Type": content, **({"Authorization": f"Bearer {token}"} if token else {})}
    request = urllib.request.Request(
        f"{API}/{path}", data=None if body is None else json.dumps(body).encode(), method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def ok(token, method, path, body=None):
    status, answer = call(token, method, path, body)
    assert status in (200, 201), f"{method} {path}: {status} {answer}"
    return answer


def login(user):
    password = base64.b64encode(b"Admin1234567").decode()
    return ok(None, "POST", "users/login",
              {"email": f"{user}@open-metadata.org", "password": password})["accessToken"]


def add(field, value):
    return {"op": "add", "path": f"/extension/{field}", "value": value}


def form():
    admin, owner, governor, citizen = map(
        login, ["om-admin", "data-product-owner", "data-governor", "data-citizen"])

    defined = ok(admin, "GET", "metadata/types/name/dataProduct?fields=customProperties")["customProperties"]
    described = {p["name"] for p in defined if p.get("description")}
    assert PROPERTIES <= described, f"missing or undescribed: {PROPERTIES - described}"

    ok(admin, "PUT", "domains", {"name": "demo", "description": "demo", "domainType": "Aggregate"})
    owner_id = ok(admin, "GET", "users/name/data-product-owner")["id"]
    product = ok(owner, "POST", "dataProducts", {
        "name": f"request_{int(time.time())}", "description": "A data request", "domains": ["demo"],
        "owners": [{"id": owner_id, "type": "user"}]})
    path = f"dataProducts/{product['id']}"
    ok(owner, "PATCH", path, [{"op": "add", "path": "/extension", "value": OWNER_FIELDS}])

    group = [add("accessGroup", "grp_retention")]
    status, _ = call(citizen, "PATCH", path, group)
    assert status == 403, f"data-citizen set accessGroup: {status}"
    ok(governor, "PATCH", path, group)
    ok(governor, "PATCH", path, [add("targetProduct", {"id": product["id"], "type": "dataProduct"})])

    # Fetched as Task 4's playbook will: an admin reads the bot's token.
    bot_id = ok(admin, "GET", "users/name/request-sync")["id"]
    bot = ok(admin, "GET", f"users/token/{bot_id}")["JWTToken"]
    ok(bot, "PATCH", path, [add("requestIssue", "https://github.com/example/demo/issues/1")])
    status, _ = call(bot, "PATCH", path, [{"op": "replace", "path": "/description", "value": "changed"}])
    assert status == 403, f"request-sync changed the description: {status}"
    print("form: ok")


if __name__ == "__main__":
    {"form": form}[sys.argv[1]]()
