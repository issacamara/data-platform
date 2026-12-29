#!/usr/bin/env python3
"""Generate a demo product with the pinned kit, then lay its own files over it: build_product.py ID --kit DIR --out DIR"""
import argparse
import csv
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parent
sys.path.insert(0, str(DEMO))

from common import spoil  # noqa: E402

PIN = DEMO.parent / "deploy/compose/openmetadata/request-sync.py"  # the one place that names the kit and tool versions


def csv_text(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def keep_requested(overlay: list[dict], generated: list[dict]) -> list[dict]:
    """The overlay's tables, with what the kit wrote from the request: approved targets and column meanings of gold."""
    kit = {t["name"]: t for t in generated}
    for table in overlay:
        if not table["physicalName"].split(".")[0].endswith("_gold"):
            continue
        meanings = {p["name"]: p["description"] for p in kit[table["name"]]["properties"] if "description" in p}
        table["quality"] = (kit[table["name"]].get("quality") or []) + (table.get("quality") or [])
        for column in table["properties"]:
            if column["name"] in meanings:
                column["description"] = meanings[column["name"]]
    return overlay


def build(product_id: str, kit: Path, out: Path) -> None:
    """A complete project in `out`, with its virtual environment in `out`/.venv."""
    import yaml  # not needed by the tests of csv_text

    source, pin = DEMO / "products" / product_id, runpy.run_path(str(PIN))
    request = json.loads((source / "request.json").read_text(encoding="utf-8"))
    answers = {"domain": request["domain"], "product": request["name"], "consumer_group": request["accessGroup"],
               "github_owner": pin["OWNER"], "request_file": source / "request.json", "create_github_repo": "false"}
    subprocess.run(["uvx", "--python", "3.12", pin["COPIER"], "copy", "--quiet", "--defaults", "--trust",
                    "--vcs-ref", pin["KIT_REF"], *(p for k, v in answers.items() for p in ("--data", f"{k}={v}")),
                    str(kit.resolve()), str(out)], check=True,
                   env={**os.environ, "UV_EXCLUDE_NEWER": pin["PACKAGES_BEFORE"]})

    def read(path):
        return yaml.safe_load((out / path).read_text(encoding="utf-8"))

    def write(path, text):
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def dump(path, doc):
        write(path, yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=160))

    overlay = yaml.safe_load((source / "contract.yaml").read_text(encoding="utf-8"))
    contract, product = read("contracts/odcs/contract.yaml"), read("contracts/odps/product.yaml")
    contract["schema"] = keep_requested(overlay["schema"], contract["schema"])
    contract["status"] = product["status"] = "active"
    for sla in contract["slaProperties"]:
        if sla["property"] == "latency":
            sla["value"] = overlay["latency"]

    data = runpy.run_path(str(source / "data.py"))
    made, keys = data["tables"](), data["KEYS"]
    port = {k: v for k, v in product["inputPorts"][0].items() if k not in ("name", "customProperties")}
    product["inputPorts"] = [{"name": t, **port, "customProperties": [
        {"property": "sourceSystem", "value": "demo"}, {"property": "transport", "value": "nifi"},
        {"property": "table", "value": t}]} for t in made]
    dump("contracts/odcs/contract.yaml", contract)
    dump("contracts/odps/product.yaml", product)
    dump("orchestration/nifi/flow.yaml", {"flows": [{"table": t, "source": "demo", "demo": True} for t in made]})
    for table, rows in made.items():
        write(f"tests/data/{table}/good.csv", csv_text(rows))
        write(f"tests/data/{table}/bad.csv", csv_text(spoil(rows, keys[table])))

    package = next(out.glob("src/*/silver")).parent
    (package / "silver/todo_clean.sql").unlink()
    for layer in ("silver", "gold"):
        for sql in (source / layer).glob("*.sql"):
            shutil.copy(sql, package / layer / sql.name)

    env = {**os.environ, "VIRTUAL_ENV": str(out.resolve() / ".venv"), "DP_OFFLINE": "1", "DP_ENV": "demo", "UV_EXCLUDE_NEWER": pin["PACKAGES_BEFORE"],
           "PATH": f"{out.resolve() / '.venv/bin'}{os.pathsep}{os.environ['PATH']}"}
    for command in (["uv", "venv", "--python", "3.12"], ["uv", "pip", "install", "-e", ".[dev,runtime]"], ["make", "generate"]):
        subprocess.run(command, cwd=out, env=env, check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("product_id")
    ap.add_argument("--kit", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    build(a.product_id, a.kit, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
