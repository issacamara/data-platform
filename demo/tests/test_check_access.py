"""check_access.py against a fake Trino."""
import json
import sys
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO))

from check_access import QueryError, check, problems  # noqa: E402


@pytest.mark.parametrize("tier,clear,seen,ok", [
    ("public", ["NORTH"], ["NORTH"], True),
    ("internal", ["a"], ["b"], False),
    ("pii", ["+9990000001"], ["9f86d081884c7d65"], True),
    ("pii", ["+9990000001"], ["+9990000001"], False),
    ("pii", ["+9990000001"], [None], False),  # a hash was promised
    ("confidential", ["ACC-00001234"], ["xxxxxxxx1234"], True),
    ("confidential", ["ACC-00001234"], ["ACC-00001234"], False),
    ("restricted", ["48.85"], [None], True),
    ("restricted", ["48.85"], ["48.85"], False),
    ("public", [], [], False),  # nothing compared is not a success
    ("restricted", [None], [None], False),
])
def test_problems(tier, clear, seen, ok):
    assert (problems(tier, clear, seen) == []) is ok


def product(name):
    return {name: json.loads((DEMO / "products" / name / "request.json").read_text(encoding="utf-8"))}


def test_a_product_that_does_not_exist_is_reported_and_does_not_fail():
    def query(user, sql):
        raise QueryError("TABLE_NOT_FOUND")

    summary, failures = check(product("network-outages"), query)
    assert "not created yet" in summary and failures == []


def test_a_missing_generated_product_fails():
    def query(user, sql):
        raise QueryError("TABLE_NOT_FOUND")

    assert check(product("marketing-charged_base"), query)[1]


def test_masked_columns_pass_and_a_readable_table_of_the_other_area_fails():
    clear = {"day": "2026-01-01", "customer_id": "C0001", "msisdn": "+9990000001", "account_ref": "ACC-00001234", "region": "NORTH",
             "plan_code": "PREPAID_S", "charges_30d": 1, "amount_30d": "5.00", "charged_subscribers": 1, "total_subscribers": 2,
             "charged_ratio": "0.5000"}

    def query(user, sql, leak=False):
        columns = [c.strip('"') for c in sql.split(" FROM ")[0].removeprefix("SELECT ").split(", ")]
        if user == "network-citizen" and not leak:
            raise QueryError("PERMISSION_DENIED")
        values = dict(clear, msisdn="9f86", account_ref="xxxxxxxx1234") if user == "marketing-citizen" else clear
        return columns, [[values[c] for c in columns]]

    assert check(product("marketing-charged_base"), query)[1] == []
    failures = check(product("marketing-charged_base"), lambda user, sql: query(user, sql, leak=True))[1]
    assert any("network-citizen" in f and "charged_subscribers" in f for f in failures)
