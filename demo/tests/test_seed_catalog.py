"""seed_catalog.py against a fake OpenMetadata."""
import json
import sys
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEMO))

from seed_catalog import LABEL, seed  # noqa: E402

REQUEST = json.loads((DEMO / "products/marketing-charged_base/request.json").read_text(encoding="utf-8"))


class OM:
    def __init__(self, existing=None):
        self.existing, self.writes = existing, []

    def __call__(self, method, path, body=None):
        if method != "GET":
            self.writes.append((method, path, body))
            return {"id": "new-id"}
        if path.startswith("users/name/"):
            return {"id": "id-of-" + path.rsplit("/", 1)[1]}
        return self.existing


def test_creates_an_approved_product_with_its_owner():
    om = OM()
    seed(om, REQUEST)
    (post, collection, made), (patch, path, ops) = om.writes
    assert (post, collection) == ("POST", "dataProducts")
    assert (made["name"], made["domains"]) == ("charged_base", ["marketing"])
    assert made["owners"] == [{"id": "id-of-marketing-owner", "type": "user"}]
    assert made["description"].startswith(LABEL)
    # Not ready for review: neither the approval workflow nor request-sync acts on it.
    assert made["extension"]["readyForReview"] == ["No"]
    assert made["extension"]["accessGroup"] == "grp_marketing_consumers"
    tiers = {row["Column"]: row["Classification"] for row in made["extension"]["goldColumns"]["rows"]}
    assert (tiers["msisdn"], tiers["account_ref"], tiers["region"]) == ("PII", "Confidential", "Public")
    assert (patch, path) == ("PATCH", "dataProducts/new-id")
    assert ops == [{"op": "add", "path": "/entityStatus", "value": "Approved"}]


def test_a_second_run_writes_nothing():
    om = OM({"id": "old", "description": LABEL + "Which regions", "entityStatus": "Approved"})
    seed(om, REQUEST)
    assert om.writes == []


def test_a_run_cut_before_the_approval_is_finished():
    om = OM({"id": "old", "description": LABEL + "Which regions", "entityStatus": "Unprocessed"})
    seed(om, REQUEST)
    assert [(m, p) for m, p, _ in om.writes] == [("PATCH", "dataProducts/old")]


def test_a_product_made_by_a_person_is_refused():
    om = OM({"id": "old", "description": "Our own figures", "entityStatus": "Unprocessed"})
    with pytest.raises(SystemExit, match="charged_base"):
        seed(om, REQUEST)
    assert om.writes == []
