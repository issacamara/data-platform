"""deploy.sh with a stub in place of the per-product deployment."""
import os
import subprocess
from pathlib import Path

DEMO = Path(__file__).resolve().parents[1]
ALL = sorted(p.parent.name for p in (DEMO / "products").glob("*/data.py"))


def deploy(tmp_path, failing, *ids):
    log, stub = tmp_path / "calls", tmp_path / "stub.sh"
    stub.write_text(f'echo "$1 $2" >> "{log}"\n[ "$1" != "{failing}" ]\n')
    done = subprocess.run(["bash", str(DEMO / "deploy.sh"), "good", *ids], env={**os.environ, "DEPLOY_PRODUCT": str(stub)},
                          capture_output=True, text=True)
    return done, log.read_text().splitlines()


def test_one_failing_product_does_not_stop_the_others(tmp_path):
    done, calls = deploy(tmp_path, "marketing-top_ups")
    assert calls == [f"{name} good" for name in ALL] and len(ALL) == 5
    assert done.returncode == 1 and "failed: marketing-top_ups" in done.stdout


def test_all_pass(tmp_path):
    done, calls = deploy(tmp_path, "none")
    assert done.returncode == 0 and "failed" not in done.stdout and len(calls) == 5


def test_only_the_products_named(tmp_path):
    done, calls = deploy(tmp_path, "none", "network-cell_traffic")
    assert calls == ["network-cell_traffic good"]
