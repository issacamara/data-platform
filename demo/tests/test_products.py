"""The demo products' data and contracts, checked without the kit."""
import json
import runpy
import sys
from pathlib import Path

import pytest
import yaml

DEMO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO))

from build_product import csv_text, keep_requested  # noqa: E402
from common import spoil  # noqa: E402

PRODUCTS = sorted(p.parent.name for p in (DEMO / "products").glob("*/data.py"))


def load(name):
    return runpy.run_path(str(DEMO / "products" / name / "data.py"))


def contract(name):
    return yaml.safe_load((DEMO / "products" / name / "contract.yaml").read_text(encoding="utf-8"))


def request(name):
    return json.loads((DEMO / "products" / name / "request.json").read_text(encoding="utf-8"))


def tables(name, layer):
    return {t["name"]: t for t in contract(name)["schema"] if t["physicalName"].split(".")[0].endswith("_" + layer)}


def test_there_are_products():
    assert PRODUCTS


@pytest.mark.parametrize("name", PRODUCTS)
def test_data(name):
    data = load(name)
    first, again = data["tables"](), load(name)["tables"]()
    assert first == again
    assert set(first) == set(data["KEYS"]) == set(tables(name, "bronze"))
    for table, rows in first.items():
        columns = [p["name"] for p in tables(name, "bronze")[table]["properties"] if not p["name"].startswith("_")]
        assert list(rows[0]) == columns, table
        text = csv_text(rows)
        assert len(text) < 200_000 and "#{" not in text and "$$" not in text  # NiFi holds it in one property
    for sql in ("silver", "gold"):
        assert {p.stem for p in (DEMO / "products" / name / sql).glob("*.sql")} == set(tables(name, sql))


@pytest.mark.parametrize("name", PRODUCTS)
def test_gold_is_what_was_requested(name):
    asked = {t["name"]: [(c["name"], c["classification"]) for c in t["columns"]] for t in request(name)["goldTables"]}
    made = {n: [(p["name"], p["classification"]) for p in t["properties"]] for n, t in tables(name, "gold").items()}
    assert made == asked
    domain, product = name.split("-")
    assert (request(name)["domain"], request(name)["name"]) == (domain, product)
    assert request(name)["requestId"] == "demo-" + name.replace("_", "-")


@pytest.mark.parametrize("name", PRODUCTS)
def test_every_metric_is_checked(name):
    described = [str(q.get("description", "")) for t in contract(name)["schema"]
                 for item in (t, *t["properties"]) for q in item.get("quality") or []]
    for metric in request(name)["qualityMetrics"]:
        assert any(d.startswith(f"#{metric['number']} ") for d in described), metric["check"]


def test_table_names_are_unique_in_an_area():
    seen = {}
    for name in PRODUCTS:
        for table in contract(name)["schema"]:
            key = (name.split("-")[0], table["name"])
            assert key not in seen, f"{table['name']}: in {seen[key]} and {name}"
            seen[key] = name


def test_the_requested_targets_and_column_meanings_are_kept():
    generated = [{"name": "t", "quality": [{"type": "text"}], "properties": [{"name": "a", "description": "Meaning of a"}]}]
    overlay = [{"name": "t", "physicalName": "d_gold.t", "properties": [{"name": "a"}], "quality": [{"type": "sql"}]},
               {"name": "s", "physicalName": "d_silver.s", "properties": [{"name": "a"}]}]
    gold, silver = keep_requested(overlay, generated)
    assert gold["quality"] == [{"type": "text"}, {"type": "sql"}]
    assert gold["properties"] == [{"name": "a", "description": "Meaning of a"}]
    assert "quality" not in silver and silver["properties"] == [{"name": "a"}]


def test_spoil_empties_five_keys():
    rows = [{"id": str(i)} for i in range(7)]
    assert [r["id"] for r in spoil(rows, "id")] == [""] * 5 + ["5", "6"]
    assert rows[0]["id"] == "0"


@pytest.mark.parametrize("name", PRODUCTS)
def test_allowed_values_of_a_metric_are_those_of_the_contract(name):
    """A metric that lists values asks for the same ones as the contract's rule."""
    checked = {int(q["description"].split()[0][1:]): q["validValues"] for t in contract(name)["schema"]
               for item in (t, *t["properties"]) for q in item.get("quality") or [] if "validValues" in q}
    for metric in request(name)["qualityMetrics"]:
        if metric["number"] in checked:
            assert metric["testType"] == "columnValuesToBeInSet", metric
            assert metric["parameters"] == "allowedValues=" + ",".join(checked[metric["number"]])


def test_an_amount_above_zero_does_not_allow_zero():
    amount, = [m for m in request("marketing-top_ups")["qualityMetrics"] if m["column"] == "amount"]
    assert amount["parameters"] == "minValue=0.01; maxValue=500"
