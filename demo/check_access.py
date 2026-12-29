#!/usr/bin/env python3
"""Check what each demo user sees in the gold tables of the demo products: check_access.py

analyst reads the values, the area's citizen reads them masked by tier, the other area's citizen is refused.
Trino is at TRINO_URL (https://127.0.0.1:8443 through a tunnel).
"""
import base64
import json
import os
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

PRODUCTS = Path(__file__).resolve().parent / "products"
PASSWORD = "Admin1234567"  # the demo password of DEPLOYMENT.md "Demo logins"
BY_HAND = "network-outages"  # created during the demo, so it may not exist yet


class QueryError(Exception):
    """A Trino error, by its name."""


def problems(tier: str, clear: list, seen: list) -> list[str]:
    """What is wrong with what a consumer reads (`seen`) in a column, row for row against the analyst (`clear`)."""
    pairs = [(c, s) for c, s in zip(clear, seen) if c is not None]
    if not pairs or len(clear) != len(seen):
        return ["nothing to compare"]
    if tier in ("public", "internal"):
        return [] if clear == seen else ["differs from the value"]
    if tier == "restricted":
        return [] if all(s is None for s in seen) else ["is not empty"]
    if any(s is None or str(c) == str(s) for c, s in pairs):
        return ["is not masked"]
    if tier == "confidential" and any(str(c)[-4:] != str(s)[-4:] for c, s in pairs):
        return ["does not end with the last 4 characters"]
    return []


def check(products: dict[str, dict], query) -> tuple[str, list[str]]:
    """A Markdown summary and the failures. query(user, sql) returns (column names, rows) or raises QueryError."""
    lines = ["| Product | Table | Column | Tier | analyst | consumer | other area |", "|---|---|---|---|---|---|---|"]
    notes, failures = [], []
    for product, request in products.items():
        area = request["domain"]
        consumer, other = f"{area}-citizen", ("network" if area == "marketing" else "marketing") + "-citizen"
        for table in request["goldTables"]:
            name, where = table["name"], f"{product}.{table['name']}"
            tiers = {c["name"]: c["classification"] for c in table["columns"]}
            listed = ", ".join(f'"{c}"' for c in tiers)
            sql = f"SELECT {listed} FROM lakehouse.{area}_gold.{name}"
            # Masked values sort differently, so rows are matched by the columns nobody masks.
            clear_columns = [c for c, t in tiers.items() if t in ("public", "internal")]
            if clear_columns:
                sql += " ORDER BY " + ", ".join(f'"{c}"' for c in clear_columns)
            sql += " LIMIT 20"
            try:
                _, rows = query("analyst", sql)
                _, seen = query(consumer, sql)
            except QueryError as error:
                if product == BY_HAND and str(error) in ("TABLE_NOT_FOUND", "SCHEMA_NOT_FOUND"):
                    notes.append(f"- {where}: not created yet")
                else:
                    failures.append(f"{where}: {error}")
                continue
            try:
                query(other, sql)
                failures.append(f"{where}: {other} can read it")
                refused = "read it"
            except QueryError as error:
                refused = "refused"
                if str(error) != "PERMISSION_DENIED":
                    failures.append(f"{where}: {other}: {error}, not PERMISSION_DENIED")
                    refused = str(error)
            for i, (column, tier) in enumerate(tiers.items()):
                clear, masked = [row[i] for row in rows], [row[i] for row in seen]
                failures += [f"{where}.{column} ({tier}): for {consumer} it {p}" for p in problems(tier, clear, masked)]
                sample = [str(values[0]) if values else "" for values in (clear, masked)]
                lines.append(f"| {product} | {name} | {column} | {tier} | {sample[0]} | {sample[1]} | {refused} |")
    return "\n".join([*lines, "", *notes, *(f"- FAILED {f}" for f in failures)]) + "\n", failures


def trino(user: str, sql: str) -> tuple[list[str], list[list]]:
    base = urllib.parse.urlsplit(os.environ.get("TRINO_URL", "https://127.0.0.1:8443"))
    # Self-signed certificate, reached through a tunnel to this machine.
    context = ssl._create_unverified_context()  # noqa: S323
    basic = base64.b64encode(f"{user}:{PASSWORD}".encode()).decode()
    headers = {"Authorization": f"Basic {basic}", "X-Trino-User": user}
    request = urllib.request.Request(f"{base.geturl()}/v1/statement", data=sql.encode(), headers=headers, method="POST")
    columns, rows, end = [], [], time.monotonic() + 300
    while True:
        with urllib.request.urlopen(request, timeout=60, context=context) as response:
            answer = json.load(response)
        if "error" in answer:
            raise QueryError(answer["error"]["errorName"])
        columns = [c["name"] for c in answer.get("columns", [])] or columns
        rows += answer.get("data", [])
        if "nextUri" not in answer:
            return columns, rows
        if time.monotonic() > end:
            raise QueryError("TIMEOUT")
        following = urllib.parse.urlsplit(answer["nextUri"])._replace(scheme=base.scheme, netloc=base.netloc)
        request = urllib.request.Request(following.geturl(), headers=headers)


def main() -> int:
    products = {p.parent.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted(PRODUCTS.glob("*/request.json"))}
    summary, failures = check(products, trino)
    print(summary)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(summary)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
