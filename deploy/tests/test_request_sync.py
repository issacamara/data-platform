"""request-sync.py against fake OpenMetadata and GitHub."""
import contextlib
import copy
import io
import json
import os
import re
import runpy
import subprocess
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "compose/openmetadata/request-sync.py"
SYNC = runpy.run_path(str(SCRIPT))
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
REPO = "https://github.com/issacamara/dp-telecom-churn"
ISSUE = "https://github.com/issacamara/dp-telecom-churn/issues/7"


def rows(*columns_and_cells):
    columns, *cells = columns_and_cells
    return {"columns": columns, "rows": [dict(zip(columns, row)) for row in cells]}


def product(status="Approved", ident="req-1", **values):
    """A data product as OpenMetadata answers it; a value of None removes that custom property."""
    extension = {
        "decisionSupported": "Where to spend the retention budget.",
        "consumers": "The retention team, every Monday.",
        "refreshFrequency": ["Monthly"],
        "goldTables": rows(["Table", "One row per"], ["churn_monthly", "region and month"]),
        "goldColumns": rows(["Table", "Column", "Meaning or calculation", "Classification"],
                            ["churn_monthly", "churn_rate", "Customers lost / customers at start", "Internal"]),
        "qualityMetrics": rows(["Table", "What is checked", "Dimension", "Target"],
                               ["churn_monthly", "Matches the report", "Accuracy", "Within 1%"]),
        "accessGroup": "grp_retention",
        "readyForReview": ["Yes"],
    }
    if status == "Archived":
        del extension["accessGroup"]
        extension["targetProduct"] = {"id": "target-1", "type": "dataProduct"}
    extension.update(values)
    return {"id": ident, "name": "churn_rate", "entityStatus": status, "updatedBy": "data-governor",
            "updatedAt": int(NOW.timestamp() * 1000),
            "domains": [{"type": "domain", "name": "customer"}],
            "owners": [{"type": "user", "name": "data-product-owner"}],
            "extension": {key: value for key, value in extension.items() if value is not None}}


class OM:
    """Each request has a current value and a history, newest first as the server lists it."""

    def __init__(self, *products, target_repository=REPO):
        self.current = {p["id"]: p for p in products}
        self.history = {p["id"]: [p, {**p, "entityStatus": "In Review", "updatedBy": "governance-bot"}]
                        for p in products}
        self.target = {"id": "target-1", "name": "churn", "extension": {"repository": target_repository}}
        self.teams = {"DataGovernanceOffice": {"data-governor"}}
        self.writes = []

    def products(self):
        return copy.deepcopy(list(self.current.values()))

    def product(self, ident):
        return copy.deepcopy(self.target if ident == "target-1" else self.current[ident])

    def versions(self, ident):
        return copy.deepcopy(self.history[ident])

    def members(self, team):
        return self.teams[team]

    def set(self, ident, field, value):
        self.writes.append((ident, field, value))


class GH:
    def __init__(self, *pages):
        self.pages, self.calls = list(pages) or [[]], []

    def __call__(self, args, stdin=None):
        self.calls.append((args, stdin))
        if args[0] == "api":
            return json.dumps(self.pages)
        return ISSUE + "\n" if args[:2] == ["issue", "create"] else ""

    def created(self):
        return [(args, stdin) for args, stdin in self.calls if args[:2] == ["issue", "create"]]


def no_repo(request):
    raise AssertionError("create_repo called")


def run(om, gh, create_repo=no_repo):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        failed = SYNC["sync"](om, gh, NOW, create_repo)
    return failed, output.getvalue()


def unfenced(body):
    """What GitHub reads as Markdown: everything outside the fenced blocks."""
    outside, fence = [], None
    for line in body.split("\n"):
        ticks = re.match(r" *(`{3,})", line)
        if fence is None and ticks:
            fence = ticks[1]
        elif fence and ticks and line.strip() == ticks[1] and len(ticks[1]) >= len(fence):
            fence = None
        elif fence is None:
            outside.append(line)
    assert fence is None, "unclosed fence"
    return "\n".join(outside)


class RequestTest(unittest.TestCase):
    def test_request_json_matches_the_design(self):
        self.assertEqual(SYNC["to_request"](product()), {
            "formatVersion": 1, "requestId": "req-1", "decision": "new", "name": "churn_rate",
            "domain": "customer", "owners": ["data-product-owner"],
            "decisionSupported": "Where to spend the retention budget.",
            "consumers": "The retention team, every Monday.", "refreshFrequency": "monthly",
            "goldTables": [{"name": "churn_monthly", "oneRowPer": "region and month", "columns": [
                {"name": "churn_rate", "meaning": "Customers lost / customers at start",
                 "classification": "internal"}]}],
            "qualityMetrics": [{"number": 1, "table": "churn_monthly", "check": "Matches the report",
                                "dimension": "Accuracy", "target": "Within 1%"}],
            "accessGroup": "grp_retention"})

    def test_existing_has_target_and_no_group(self):
        request = SYNC["to_request"](product("Archived", targetProduct={"id": "target-1", "name": "churn"}))
        self.assertEqual((request["decision"], request["targetProduct"]), ("existing", "churn"))
        self.assertNotIn("accessGroup", request)

    def test_bad_values_are_refused(self):
        columns = ["Table", "Column", "Meaning or calculation", "Classification"]
        tables = ["Table", "One row per"]
        bad = {
            "name": {**product(), "name": "Churn-Rate"},
            "domain": {**product(), "domains": []},
            "owners": {**product(), "owners": []},
            "goldTables": product(goldTables=rows(tables, ["a b", "x"])),
            "goldColumns": product(goldColumns=rows(columns, ["churn_monthly", "A", "m", "Public"])),
            "classification": product(goldColumns=rows(columns, ["churn_monthly", "a", "m", "Confidential"])),
            "tables differ": product(goldColumns=rows(columns, ["churn_daily", "a", "m", "Public"])),
            "qualityMetrics": product(qualityMetrics=None),
            "refreshFrequency": product(refreshFrequency=["Hourly"]),
            "consumers": product(consumers=" "),
            "accessGroup": product(accessGroup="x;y"),
        }
        for field, value in bad.items():
            with self.subTest(field):
                with self.assertRaisesRegex(ValueError, field):
                    SYNC["to_request"](value)
                gh = GH()
                failed, output = run(OM(value), gh)
                self.assertEqual((failed, gh.calls), (1, []))
                self.assertIn(field, output)


class SyncTest(unittest.TestCase):
    def test_archived_opens_one_issue(self):
        om, gh = OM(product("Archived")), GH()
        failed, output = run(om, gh)
        self.assertEqual(failed, 0)
        self.assertIn(ISSUE, output)
        (args, body), = gh.created()
        self.assertEqual(args[args.index("--repo") + 1], "issacamara/dp-telecom-churn")
        self.assertEqual(args[args.index("--label") + 1], "data-request")
        self.assertEqual(args[args.index("--body-file") + 1], "-")
        self.assertIn((["label", "create", "data-request", "--force", "--repo",
                        "issacamara/dp-telecom-churn"], None), gh.calls)
        self.assertTrue(body.startswith("<!-- request:req-1 -->\n"))
        for part in ("The retention team", "churn_monthly", "1. [ ]", "Left to engineers", '"formatVersion": 1'):
            self.assertIn(part, body)
        self.assertEqual(om.writes, [("req-1", "requestIssue", ISSUE)])

    def test_new_product_gets_a_repo_first(self):
        om, gh, asked = OM(product()), GH(), []
        failed, _ = run(om, gh, lambda request: asked.append(request) or REPO)
        self.assertEqual((failed, asked[0]["accessGroup"]), (0, "grp_retention"))
        self.assertEqual(om.writes, [("req-1", "repository", REPO), ("req-1", "requestIssue", ISSUE)])

    def test_issue_already_there(self):
        mine = {"html_url": ISSUE, "body": "<!-- request:req-1 -->\r\nsent", "state": "closed", "labels": []}
        others = [{"html_url": "other", "body": None}] * 100
        om, gh = OM(product("Archived")), GH(others, [mine])
        self.assertEqual(run(om, gh)[0], 0)
        self.assertEqual((gh.created(), om.writes), ([], [("req-1", "requestIssue", ISSUE)]))
        self.assertEqual(gh.calls[0][0], ["api", "--paginate", "--slurp",
                                          "repos/issacamara/dp-telecom-churn/issues?state=all&per_page=100"])

    def test_pull_request_is_not_the_issue(self):
        gh = GH([{"html_url": "pull", "body": "<!-- request:req-1 -->", "pull_request": {}}])
        run(OM(product("Archived")), gh)
        self.assertEqual(len(gh.created()), 1)

    def test_another_request_quoting_the_marker_is_not_mine(self):
        gh = GH([{"html_url": "other", "body": "<!-- request:other -->\n```\n<!-- request:req-1 -->\n```"}])
        run(OM(product("Archived")), gh)
        self.assertEqual(len(gh.created()), 1)

    def test_target_without_repository(self):
        om, gh = OM(product("Archived"), product(ident="req-2"), target_repository=None), GH()
        failed, output = run(om, gh, lambda request: REPO)
        self.assertEqual(failed, 1)
        self.assertIn("repository", output)
        self.assertEqual(om.writes[-1], ("req-2", "requestIssue", ISSUE))

    def test_repository_of_someone_else_is_refused(self):
        for url in ("https://github.com/attacker/dp-telecom-churn",
                    "https://github.com/issacamara/data-platform",
                    "https://github.com/issacamara/dp-x/../data-platform",
                    "https://github.com/issacamara/dp-x\n"):
            with self.subTest(url):
                om, gh = OM(product("Archived"), target_repository=url), GH()
                failed, output = run(om, gh)
                self.assertEqual((failed, gh.calls, om.writes), (1, [], []))
                self.assertIn("repository", output)

    def test_values_come_from_the_approved_version(self):
        approved = product(updatedAt=1)
        edited = product(accessGroup="grp_everyone", requestIssue=None)
        edited["updatedBy"] = "data-product-owner"
        om, asked = OM(edited), []
        om.history["req-1"] = [edited, approved, {**approved, "entityStatus": "In Review"}]
        failed, _ = run(om, GH(), lambda request: asked.append(request) or REPO)
        self.assertEqual((failed, asked[0]["accessGroup"]), (0, "grp_retention"))

    def test_approved_version_not_found(self):
        om, gh = OM(product()), GH()
        om.history["req-1"] = [product("In Review")]
        failed, _ = run(om, gh)
        self.assertEqual((failed, gh.calls), (1, []))

    def test_only_the_office_decides(self):
        outsider = {**product(), "updatedBy": "data-citizen"}
        own = {**product(), "owners": [{"type": "user", "name": "data-governor"}]}
        team = {**product(), "owners": [{"type": "team", "name": "Retention"}]}
        for what, value in (("not a member", outsider), ("owner", own), ("owning team", team)):
            with self.subTest(what):
                om, gh = OM(value), GH()
                om.teams["Retention"] = {"data-governor"}
                failed, output = run(om, gh)
                self.assertEqual((failed, gh.calls, om.writes), (1, [], []))
                self.assertIn("not decided by the Data Governance Office", output)

    def test_ready_is_reset(self):
        def at(status, minutes):
            changed = int((NOW - timedelta(minutes=minutes)).timestamp() * 1000)
            return {**product(status), "updatedAt": changed}

        for status, minutes, reset in (("Rejected", 3, True), ("Rejected", 1, False),
                                       ("Draft", 3, True), ("Draft", 1, False),
                                       ("Unprocessed", 3, True), ("Unprocessed", 1, False)):
            with self.subTest(status=status, minutes=minutes):
                om, gh = OM(at(status, minutes)), GH()
                self.assertEqual(run(om, gh)[0], 0)
                self.assertEqual(om.writes, [("req-1", "readyForReview", ["No"])] if reset else [])
                self.assertEqual(gh.calls, [])

    def test_ready_is_read_again_before_the_reset(self):
        old = int((NOW - timedelta(minutes=3)).timestamp() * 1000)
        listed = {**product("Draft"), "updatedAt": old}
        for what, fresh in (("sent to review", {**listed, "entityStatus": "In Review"}),
                            ("just edited", product("Draft")),
                            ("ready withdrawn", {**product("Draft", readyForReview=["No"]), "updatedAt": old})):
            with self.subTest(what):
                om = OM(listed)
                om.product = lambda ident, fresh=fresh: fresh
                self.assertEqual(run(om, GH()), (0, ""))
                self.assertEqual(om.writes, [])

    def test_nothing_to_do(self):
        for value in (product("In Review"), product(requestIssue=ISSUE), product(readyForReview=["No"]),
                      {**product(), "extension": None}):
            om, gh = OM(value), GH()
            self.assertEqual(run(om, gh), (0, ""))
            self.assertEqual((om.writes, gh.calls), ([], []))

    def test_text_is_inert(self):
        nasty = "$(id) `x` @someone # title\r@someone\n````\n@someone <!-- -->"
        metrics = rows(["Table", "What is checked", "Dimension", "Target"], ["churn_monthly", nasty, nasty, nasty])
        om, gh = OM(product("Archived", decisionSupported=nasty, consumers=nasty, qualityMetrics=metrics)), GH()
        failed, output = run(om, gh)
        self.assertEqual(failed, 0)
        for args, _ in gh.calls:
            self.assertNotRegex(" ".join(args), r"\$\(|@|# title")
        (_, body), = gh.created()
        self.assertIn("$(id) `x` @someone # title", body)
        self.assertNotIn("\r", body)
        self.assertNotRegex(unfenced(body), r"@|\$\(|# title")
        self.assertNotIn("someone", output)

    def test_github_down(self):
        om = OM(product("Archived"))

        def down(args, stdin=None):
            raise RuntimeError("gh issue list failed (exit 1)")

        self.assertEqual(run(om, down)[0], 1)
        self.assertEqual(om.writes, [])


class Answer(io.BytesIO):
    def __init__(self, value):
        super().__init__(json.dumps(value).encode())


class ClientTest(unittest.TestCase):
    def test_openmetadata_answers(self):
        sent = []

        def urlopen(request, timeout):
            path = request.full_url.split("/api/v1/")[1]
            sent.append((request.get_method(), path, request.data))
            if path.endswith("/versions"):
                return Answer({"entityType": "dataProduct", "versions": [json.dumps({"version": 0.2})]})
            if path.startswith("teams/"):
                return Answer({"users": [{"type": "user", "name": "data-governor"}]})
            if "after=" in path:
                return Answer({"data": [{"id": "b"}], "paging": {"total": 2}})
            return Answer({"data": [{"id": "a"}], "paging": {"after": "x=", "total": 2}})

        with mock.patch("urllib.request.urlopen", urlopen), mock.patch.dict(os.environ, {"OM_TOKEN": "t"}):
            om = SYNC["OpenMetadata"]()
            self.assertEqual([p["id"] for p in om.products()], ["a", "b"])
            self.assertEqual(om.versions("a"), [{"version": 0.2}])
            self.assertEqual(om.members("DataGovernanceOffice"), {"data-governor"})
            om.set("a", "readyForReview", ["No"])
        self.assertIn("after=x%3D", sent[1][1])
        method, path, body = sent[-1]
        self.assertEqual((method, path, json.loads(body)), (
            "PATCH", "dataProducts/a", [{"op": "add", "path": "/extension/readyForReview", "value": ["No"]}]))

    def test_openmetadata_down(self):
        output = io.StringIO()
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")), \
                mock.patch("subprocess.run") as gh, mock.patch.dict(os.environ, {"OM_TOKEN": "secret"}), \
                contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(stopped.exception.code, 1)
        gh.assert_not_called()
        self.assertNotIn("secret", output.getvalue())

    def test_gh_gets_text_on_standard_input(self):
        done = subprocess.CompletedProcess([], 1, "", "secret text")
        with mock.patch("subprocess.run", return_value=done) as process:
            with self.assertRaisesRegex(RuntimeError, r"^gh issue create failed \(exit 1\)$"):
                SYNC["gh"](["issue", "create"], "body")
        self.assertEqual(process.call_args.args[0], ["gh", "issue", "create"])
        self.assertEqual(process.call_args.kwargs["input"], "body")


if __name__ == "__main__":
    unittest.main()
