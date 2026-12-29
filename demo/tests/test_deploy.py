"""deploy.sh with a stub in place of the per-product deployment."""
import os
import subprocess
from pathlib import Path

import pytest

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


def product(tmp_path, refused, data="good"):
    """deploy_product.sh with stand-ins for uv, python3 and the project's python. Returns the exit code and the steps run."""
    log, tools = tmp_path / "steps", tmp_path / "bin"
    tools.mkdir()
    python = f'#!/bin/sh\nif [ "$1" = -c ]; then echo "http://om token"; else echo "$(basename "$1")" >> "{log}"; fi\n'
    (tmp_path / "python").write_text(python)
    (tools / "uv").write_text(f'#!/bin/sh\nfor out; do :; done\nmkdir -p "$out/.venv/bin"\n'
                              f'cp "{tmp_path}/python" "$out/.venv/bin/python"\nchmod +x "$out/.venv/bin/python"\n')
    (tools / "python3").write_text(f'#!/bin/sh\necho "$(basename "$1")" >> "{log}"\nexit {int(refused)}\n')
    for tool in tools.iterdir():
        tool.chmod(0o755)
    done = subprocess.run(["bash", str(DEMO / "deploy_product.sh"), "marketing-top_ups", data], capture_output=True, text=True,
                          env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "KIT_DIR": str(tmp_path)})
    return done.returncode, log.read_text().splitlines()


@pytest.mark.parametrize("data", ["good", "bad"])
def test_a_hand_made_product_is_refused_before_anything_is_published(tmp_path, data):
    code, steps = product(tmp_path, refused=True, data=data)
    assert code != 0 and steps == ["check_secrets_exist.py", "seed_catalog.py"]


def test_a_demo_product_is_published(tmp_path):
    code, steps = product(tmp_path, refused=False)
    assert code == 0 and steps.index("seed_catalog.py") < steps.index("publish_bundle.py") < steps.index("publish_openmetadata.py")
