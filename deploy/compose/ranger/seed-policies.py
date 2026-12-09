#!/usr/bin/env python3
import base64
import json
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


def main():
    admin_password = sys.stdin.readline().rstrip("\n")
    if not admin_password:
        raise ValueError("Missing Ranger Admin password")

    origin, trino_hostname = sys.argv[1:]
    service = "lakehouse-trino"
    token = base64.b64encode(f"admin:{admin_password}".encode()).decode()
    opener = build_opener(ProxyHandler({}))

    def api(path, *, method="GET", payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            origin + path,
            data=body,
            method=method,
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
        )
        try:
            with opener.open(request, timeout=10) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except HTTPError as error:
            if method in {"POST", "PUT"} and "/policy" in path:
                details = error.read(2048).decode(errors="replace")
                raise RuntimeError(
                    f"Ranger rejected {payload['name']} (HTTP {error.code}): {details}"
                ) from None
            raise RuntimeError(f"Ranger {method} {path} returned HTTP {error.code}") from None

    public = "/service/public/v2/api"
    api(f"{public}/servicedef/name/trino")
    users = api("/service/xusers/users?name=analyst")["vXUsers"]
    if not any(user["name"] == "analyst" for user in users):
        api(
            "/service/xusers/users/external",
            method="POST",
            payload={"name": "analyst"},
        )

    services = api(f"{public}/service?{urlencode({'serviceName': service})}")
    if not any(entry["name"] == service for entry in services):
        api(
            f"{public}/service",
            method="POST",
            payload={
                "name": service,
                "type": "trino",
                "isEnabled": True,
                "configs": {
                    "username": "trino",
                    "jdbc.driverClassName": "io.trino.jdbc.TrinoDriver",
                    "jdbc.url": f"jdbc:trino://{trino_hostname}:8443?SSL=true",
                },
            },
        )

    existing = [
        policy
        for policy in api(f"{public}/policy?{urlencode({'serviceName': service})}")
        if policy["service"] == service
    ]
    policies = (
        ("demo-analyst-execute", {"queryid": "*"}, "execute", False),
        ("demo-analyst-identity", {"trinouser": "analyst"}, "impersonate", False),
        ("demo-analyst-catalog", {"catalog": "lakehouse"}, "use", False),
        ("demo-analyst-catalog-metadata", {
            "catalog": "lakehouse", "schema": "information_schema",
            "table": ["schemata", "tables", "columns", "views"], "column": "*",
        }, "select", False),
        ("demo-analyst-allowed", {
            "catalog": "lakehouse", "schema": "install", "table": "allowed", "column": "*",
        }, "select", False),
        ("demo-analyst-restricted", {
            "catalog": "lakehouse", "schema": "install", "table": "restricted", "column": "*",
        }, "select", True),
    )
    for name, resources, access, deny in policies:
        resources = {
            key: value if isinstance(value, list) else [value]
            for key, value in resources.items()
        }
        items_key = "denyPolicyItems" if deny else "policyItems"
        item = {"users": ["analyst"], "accesses": [{"type": access, "isAllowed": True}]}
        deployed = next(
            (
                policy for policy in existing
                if policy["name"] == name or (
                    policy.get("policyType") in (None, 0)
                    and set(policy["resources"]) == set(resources)
                    and all(
                        set(policy["resources"][key]["values"]) == set(values)
                        and not policy["resources"][key].get("isExcludes")
                        and not policy["resources"][key].get("isRecursive")
                        for key, values in resources.items()
                    )
                )
            ),
            None,
        )
        if deployed:
            items = deployed.get(items_key) or []
            if not any(
                "analyst" in (entry.get("users") or [])
                and any(
                    grant["type"] == access and grant.get("isAllowed")
                    for grant in entry.get("accesses", [])
                )
                for entry in items
            ):
                items.append(item)
                deployed[items_key] = items
                api(f"{public}/policy/{deployed['id']}", method="PUT", payload=deployed)
                print(f"Updated {deployed['name']}")
            continue
        api(
            f"{public}/policy",
            method="POST",
            payload={
                "service": service,
                "name": name,
                "isEnabled": True,
                "isAuditEnabled": False,
                "resources": {
                    key: {"values": values, "isExcludes": False, "isRecursive": False}
                    for key, values in resources.items()
                },
                items_key: [item],
            },
        )
        print(f"Created {name}")


if __name__ == "__main__":
    main()
