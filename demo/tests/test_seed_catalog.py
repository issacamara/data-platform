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


def test_creates_the_product_with_its_owner_and_no_approval():
    om = OM()
    seed(om, REQUEST)
    # One write: only the approval workflow may set a lifecycle stage, so none is asked for.
    ((post, collection, made),) = om.writes
    assert (post, collection) == ("POST", "dataProducts") and "entityStatus" not in made
    assert (made["name"], made["domains"]) == ("charged_base", ["marketing"])
    assert made["owners"] == [{"id": "id-of-marketing-owner", "type": "user"}]
    assert made["description"].startswith(LABEL) and "approv" not in LABEL
    # Not ready for review: neither the approval workflow nor request-sync acts on it.
    assert made["extension"]["readyForReview"] == ["No"]
    assert made["extension"]["accessGroup"] == "grp_marketing_consumers"
    assert made["extension"]["qualityMetrics"]["columns"] == ["Table", "Column", "Test type", "Parameters", "Description"]
    assert made["extension"]["qualityMetrics"]["rows"][4]["Column"] == "charged_ratio"
    tiers = {row["Column"]: row["Classification"] for row in made["extension"]["goldColumns"]["rows"]}
    assert (tiers["msisdn"], tiers["account_ref"], tiers["region"]) == ("PII", "Confidential", "Public")


def test_a_second_run_writes_nothing():
    om = OM({"id": "old", "description": LABEL + "Which regions"})
    seed(om, REQUEST)
    assert om.writes == []


def test_a_product_made_by_a_person_is_refused():
    om = OM({"id": "old", "description": "Our own figures"})
    with pytest.raises(SystemExit, match="charged_base"):
        seed(om, REQUEST)
    assert om.writes == []
