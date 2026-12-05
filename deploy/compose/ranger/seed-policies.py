#!/usr/bin/env python3
import base64
import json
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    admin_password = sys.stdin.readline().rstrip("\n")
    if not admin_password:
        raise ValueError("Missing Ranger Admin password")

    origin, trino_hostname = sys.argv[1:]
    service = "telecom-trino"
    token = base64.b64encode(f"admin:{admin_password}".encode()).decode()

    def api(path, *, method="GET", payload=None, allow_missing=False):
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            origin + path,
            data=body,
            method=method,
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=10) as response:
                return json.load(response)
        except HTTPError as error:
            if allow_missing and error.code == 404:
                return None
            raise RuntimeError(f"Ranger {method} {path} returned HTTP {error.code}") from None

    public = "/service/public/v2/api"
    api(f"{public}/servicedef/name/trino")
    if api("/service/xusers/users/userName/analyst", allow_missing=True) is None:
        api(
            "/service/xusers/secure/users",
            method="POST",
            payload={
                "name": "analyst",
                "description": "Demo Trino analyst",
                "userRoleList": ["ROLE_USER"],
                "userSource": 1,
                "isVisible": 1,
                "status": 1,
            },
        )

    if api(f"{public}/service/name/{service}", allow_missing=True) is None:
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

    existing = {
        policy["name"]
        for policy in api(f"{public}/policy?{urlencode({'serviceName': service})}")
        if policy["service"] == service
    }
    policies = (
        ("demo-analyst-execute", {"queryid": "*"}, "execute", False),
        ("demo-analyst-identity", {"trinouser": "analyst"}, "impersonate", False),
        ("demo-analyst-catalog", {"catalog": "telecom"}, "use", False),
        ("demo-analyst-allowed", {
            "catalog": "telecom", "schema": "install", "table": "allowed", "column": "*",
        }, "select", False),
        ("demo-analyst-restricted", {
            "catalog": "telecom", "schema": "install", "table": "restricted", "column": "*",
        }, "select", True),
    )
    for name, resources, access, deny in policies:
        if name in existing:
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
                    key: {"values": [value], "isExcludes": False, "isRecursive": False}
                    for key, value in resources.items()
                },
                "denyPolicyItems" if deny else "policyItems": [
                    {"users": ["analyst"], "accesses": [{"type": access, "isAllowed": True}]}
                ],
            },
        )
        print(f"Created {name}")


if __name__ == "__main__":
    main()
