import contextlib
import io
import json
import runpy
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

SCRIPT = str(Path(__file__).parents[1] / "compose/ranger/seed-policies.py")


class Ranger:
    """Keeps what is posted, the way the script reads it back."""

    def __init__(self):
        self.users, self.groups, self.services, self.policies, self.writes = [], [], [], [], 0

    def open(self, request, timeout):
        url, method = urlsplit(request.full_url), request.get_method()
        body = json.loads(request.data) if request.data else None
        self.writes += method != "GET"
        if "xusers" in url.path:
            kept = self.groups if "groups" in url.path else self.users
            if method == "POST":
                kept.append(body)
            name = parse_qs(url.query).get("name")
            answer = {"vXUsers": self.users, "vXGroups": [g for g in self.groups if [g["name"]] == name]}
        elif url.path.endswith("/service"):
            if method == "POST":
                self.services.append(body)
            answer = self.services
        elif "/policy" in url.path:
            if method == "POST":
                self.policies.append({**body, "id": len(self.policies)})
            elif method == "PUT":
                self.policies[body["id"]] = body
            answer = self.policies
        else:
            answer = {}
        response = io.BytesIO(json.dumps(answer).encode())
        response.status = 200
        return contextlib.closing(response)


class SeedPoliciesTest(unittest.TestCase):
    def seed(self, ranger):
        with mock.patch("urllib.request.build_opener", return_value=ranger), \
                mock.patch("sys.argv", ["seed", "http://ranger", "dp-trino"]), \
                mock.patch("sys.stdin", io.StringIO("password\n")), contextlib.redirect_stdout(io.StringIO()):
            runpy.run_path(SCRIPT, run_name="__main__")

    def test_groups_may_browse_but_read_no_table_and_a_rerun_changes_nothing(self):
        ranger = Ranger()
        self.seed(ranger)
        with_groups = {p["name"] for p in ranger.policies for item in p.get("policyItems", []) if item.get("groups")}
        self.assertEqual(with_groups, {"demo-analyst-execute", "demo-analyst-catalog", "demo-analyst-catalog-metadata"})
        writes = ranger.writes
        self.seed(ranger)
        self.assertEqual(ranger.writes, writes)

    def test_policies_of_an_earlier_install_gain_the_groups(self):
        ranger = Ranger()
        self.seed(ranger)
        for policy in ranger.policies:
            for key in ("policyItems", "denyPolicyItems"):
                if key in policy:
                    policy[key] = [item for item in policy[key] if "users" in item]
        self.seed(ranger)
        catalog = next(p for p in ranger.policies if p["name"] == "demo-analyst-catalog")
        self.assertEqual([sorted(item) for item in catalog["policyItems"]], [["accesses", "users"], ["accesses", "groups"]])


if __name__ == "__main__":
    unittest.main()
