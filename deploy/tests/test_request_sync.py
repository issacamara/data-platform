"""request-sync.py against fake OpenMetadata and GitHub."""
import contextlib
import copy
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import tempfile
import time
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
KIT = "https://github.com/issacamara/data-product-kit.git"
NEW = "issacamara/dp-customer-churn_rate"
NASTY = "$(id) `x` @someone # title\r@someone\n````\n@someone <!-- -->"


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
        "qualityMetrics": rows(["Table", "Column", "Test type", "Parameters", "Description"],
                               ["churn_monthly", "churn_rate", "columnValuesToBeBetween", "maxValue=1", "Matches the report"]),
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
        self.writes, self.messages, self.patches = [], [], []

    def products(self):
        return copy.deepcopy(list(self.current.values()))

    def product(self, ident):
        return copy.deepcopy(self.target if ident == "target-1" else self.current[ident])

    def versions(self, ident):
        return copy.deepcopy(self.history[ident])

    def members(self, team):
        return self.teams[team]

    def set(self, ident, **values):
        """Messages are kept apart from the other writes, and read back by the next run."""
        self.patches.append(values)
        for field, value in values.items():
            if field == "workflowMessage":
                self.messages.append(value)
                self.current[ident].setdefault("extension", {})[field] = value
            else:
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
    def test_workflow_allows_the_same_test_types(self):
        workflow = json.loads(SCRIPT.with_name("request-workflow.json").read_text(encoding="utf-8"))
        rules, = [node["config"]["rules"] for node in workflow["nodes"] if node["name"] == "CheckContent"]
        metrics, = [rule["all"][1] for rule in rules["and"]
                    if rule.get("all", [{}])[0] == {"var": "extension.qualityMetrics.rows"}]
        allowed, = [check["in"][1] for check in metrics["and"] if check.get("in", [None])[0] == {"var": "Test type"}]
        self.assertEqual(allowed, [*SYNC["TEST_TYPES"], *SYNC["SHORT_NAMES"]])
        column_names, = [check["if"][0]["or"][1]["in"][1] for check in metrics["and"] if "if" in check]
        self.assertEqual(column_names, [s for s, t in SYNC["SHORT_NAMES"].items() if t.startswith("column")])

    def test_short_test_names_become_openmetadata_tests(self):
        for short, column, kind in (
                ("uniqueness", "churn_rate", "columnValuesToBeUnique"),
                ("not null", "churn_rate", "columnValuesToBeNotNull"),
                ("range", "churn_rate", "columnValuesToBeBetween"),
                ("allowed values", "churn_rate", "columnValuesToBeInSet"),
                ("row count", "", "tableRowCountToBeBetween"),
                ("custom", "", "tableCustomSQLQuery")):
            with self.subTest(short):
                metrics = rows(["Table", "Column", "Test type", "Description"], ["churn_monthly", column, short, "d"])
                metric = SYNC["to_request"](product(qualityMetrics=metrics))["qualityMetrics"][0]
                self.assertEqual((metric["testType"], metric["column"]), (kind, column))

    def test_request_json_matches_the_design(self):
        self.assertEqual(SYNC["to_request"](product()), {
            "formatVersion": 2, "requestId": "req-1", "decision": "new", "name": "churn_rate",
            "domain": "customer", "owners": ["data-product-owner"],
            "decisionSupported": "Where to spend the retention budget.",
            "consumers": "The retention team, every Monday.", "refreshFrequency": "monthly",
            "goldTables": [{"name": "churn_monthly", "oneRowPer": "region and month", "columns": [
                {"name": "churn_rate", "meaning": "Customers lost / customers at start",
                 "classification": "internal"}]}],
            "qualityMetrics": [{"number": 1, "table": "churn_monthly", "column": "churn_rate",
                                "testType": "columnValuesToBeBetween", "parameters": "maxValue=1",
                                "description": "Matches the report"}],
            "accessGroup": "grp_retention"})

    def test_bad_quality_metrics_are_refused(self):
        columns = ["Table", "Column", "Test type", "Parameters", "Description"]
        bad = {
            "Test type": ["churn_monthly", "", "freshness", "", "d"],
            "a column test without column": ["churn_monthly", "", "columnValuesToBeNotNull", "", "d"],
            "a column of no table": ["churn_monthly", "other", "columnValuesToBeNotNull", "", "d"],
            "a table test with a column": ["churn_monthly", "churn_rate", "tableCustomSQLQuery", "", "d"],
            "a short column test without column": ["churn_monthly", "", "uniqueness", "", "d"],
            "a short table test with a column": ["churn_monthly", "churn_rate", "custom", "", "d"],
            "Description": ["churn_monthly", "", "tableCustomSQLQuery", "", " "],
        }
        for what, row in bad.items():
            with self.subTest(what), self.assertRaisesRegex(ValueError, "qualityMetrics"):
                SYNC["to_request"](product(qualityMetrics=rows(columns, row)))

    def test_a_column_of_another_table_is_refused(self):
        value = product(
            goldTables=rows(["Table", "One row per"], ["churn_monthly", "month"], ["usage", "day"]),
            goldColumns=rows(["Table", "Column", "Meaning or calculation", "Classification"],
                             ["churn_monthly", "churn_rate", "m", "Public"], ["usage", "minutes", "m", "Public"]),
            qualityMetrics=rows(["Table", "Column", "Test type", "Description"],
                                ["churn_monthly", "minutes", "columnValuesToBeNotNull", "d"],
                                ["usage", "minutes", "columnValuesToBeNotNull", "d"]))
        with self.assertRaisesRegex(ValueError, "qualityMetrics, Column"):
            SYNC["to_request"](value)

    def test_blank_cells_are_empty(self):
        metrics = rows(["Table", "Column", "Test type", "Description"],
                       ["churn_monthly", " ", "tableCustomSQLQuery", "d"])
        metric = SYNC["to_request"](product(qualityMetrics=metrics))["qualityMetrics"][0]
        self.assertEqual((metric["column"], metric["parameters"]), ("", ""))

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
            "classification": product(goldColumns=rows(columns, ["churn_monthly", "a", "m", "Secret"])),
            "tables differ": product(goldColumns=rows(columns, ["churn_daily", "a", "m", "Public"])),
            "qualityMetrics": product(qualityMetrics=None),
            "refreshFrequency": product(refreshFrequency=["Hourly"]),
            "consumers": product(consumers=" "),
            "accessGroup": product(accessGroup="x;y"),
            "name: contains todo": {**product(), "name": "my_todo_list"},
            "goldTables, Table: contains todo": product(goldTables=rows(tables, ["my_todo", "x"])),
            "goldColumns, Column: contains todo": product(
                goldColumns=rows(columns, ["churn_monthly", "rate_todo", "m", "Public"])),
            "goldColumns: a column is listed twice": product(goldColumns=rows(
                columns, ["churn_monthly", "a", "m", "Public"], ["churn_monthly", "a", "other", "Public"])),
            "domain and name: longer than 59 characters": {
                **product(), "name": "n" * 40, "domains": [{"name": "d" * 20}]},
        }
        for field, value in bad.items():
            with self.subTest(field):
                with self.assertRaisesRegex(ValueError, field):
                    SYNC["to_request"](value)
                gh = GH()
                failed, output = run(OM(value), gh)
                self.assertEqual((failed, gh.calls), (1, []))
                self.assertIn(field, output)


    def test_every_tier_is_passed_on(self):
        columns = ["Table", "Column", "Meaning or calculation", "Classification"]
        tiers = ["Public", "Internal", "Confidential", "PII", "Restricted"]
        asked = product(goldColumns=rows(columns, *(["churn_monthly", f"c{i}", "m", t] for i, t in enumerate(tiers))),
                        qualityMetrics=rows(["Table", "Test type", "Description"],
                                            ["churn_monthly", "tableCustomSQLQuery", "d"]))
        table, = SYNC["to_request"](asked)["goldTables"]
        self.assertEqual([c["classification"] for c in table["columns"]],
                         ["public", "internal", "confidential", "pii", "restricted"])

    def test_longest_names(self):
        request = SYNC["to_request"]({**product(), "name": "n" * 40, "domains": [{"name": "d" * 19}]})
        self.assertEqual(len(request["domain"] + request["name"]), 59)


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
        for part in ("The retention team", "churn_monthly", "1. [ ]", "Left to engineers", '"formatVersion": 2'):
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
                self.assertEqual((failed, gh.calls), (1, []))
                self.assertIn("not decided by the Data Governance Office", output)
                # Reported once: the next run finds nothing ready.
                self.assertEqual(om.writes, [("req-1", "readyForReview", ["No"])])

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
                self.assertEqual((om.writes, om.messages), ([], []))

    def test_nothing_to_do(self):
        for value in (product("In Review"), product(readyForReview=["No"]),
                      {**product(), "extension": None}):
            om, gh = OM(value), GH()
            self.assertEqual(run(om, gh), (0, ""))
            self.assertEqual((om.writes, gh.calls), ([], []))

    def test_issue_filled_in_by_hand_is_logged(self):
        for status in ("In Review", "Approved"):
            om, gh = OM(product(status, requestIssue="https://example.org/mine")), GH()
            failed, output = run(om, gh)
            self.assertEqual((failed, om.writes, gh.calls), (0, [], []))
            self.assertIn("request req-1: skipped", output)
            self.assertNotIn("example.org", output)
        # An owner's later edit does not make the script's own link look filled in by hand.
        om = OM({**product(requestIssue=ISSUE), "updatedBy": "data-product-owner"})
        om.history["req-1"][1:1] = [{**product(requestIssue=ISSUE), "updatedBy": "request-sync"}]
        om.history["req-1"][2] = product()
        self.assertEqual(run(om, GH()), (0, ""))

    def test_text_is_inert(self):
        metrics = rows(["Table", "Column", "Test type", "Parameters", "Description"], ["churn_monthly", "churn_rate", "columnValuesToBeBetween", NASTY, NASTY])
        om, gh = OM(product("Archived", decisionSupported=NASTY, consumers=NASTY, qualityMetrics=metrics)), GH()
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


LIVE = runpy.run_path(str(Path(__file__).with_name("request-flow.py")))


class MessageTest(unittest.TestCase):
    def draft(self, status="Draft", **values):
        return {**product(status, **values), "updatedAt": int((NOW - timedelta(minutes=3)).timestamp() * 1000)}

    def message(self, om, gh=None, create_repo=no_repo):
        run(om, gh or GH(), create_repo)
        message, = om.messages
        return message

    def test_the_form_has_the_field_and_the_workflow_its_name(self):
        seed = SCRIPT.with_name("seed-requests.py").read_text(encoding="utf-8")
        self.assertIn('("workflowMessage", "Workflow message", "markdown", None,', seed)
        workflow = json.loads(SCRIPT.with_name("request-workflow.json").read_text(encoding="utf-8"))
        # The internal name is the workflow's identity: another one would leave two workflows running.
        self.assertEqual((workflow["name"], workflow["displayName"]), ("DataRequestWorkflow", "OMEA DP Workflow"))

    def test_a_valid_request_has_no_problem(self):
        self.assertEqual(SYNC["problems"](product()), [])

    def test_everything_the_workflow_refuses_is_explained(self):
        for what, fields in LIVE["INCOMPLETE"].items():
            with self.subTest(what):
                found = SYNC["problems"]({**product("Draft"), "extension": fields})
                self.assertEqual(bool(found), what != "ready is No", found)
        for change in ({"name": "todo_x"}, {"name": "Churn Rate"}, {"name": "a" * 41}, {"owners": []}, {"domains": []},
                       {"domains": [{"name": "Demo Area"}]}, {"name": "a" * 40, "domains": [{"name": "a" * 20}]}):
            with self.subTest(change):
                self.assertTrue(SYNC["problems"]({**product("Draft"), **change}))
        for field in ("decisionSupported", "consumers", "refreshFrequency", "goldTables", "goldColumns", "qualityMetrics"):
            with self.subTest(field):
                self.assertTrue(SYNC["problems"](product("Draft", **{field: None})))

    def test_a_mistyped_test_is_explained_with_the_reset(self):
        metrics = rows(["Table", "Column", "Test type", "Description"],
                       ["churn_monthly", "churn_rate", "range", "d"], ["churn_monthly", "churn_rate", "uniquness", "d"])
        om = OM(self.draft(qualityMetrics=metrics))
        message = self.message(om)
        self.assertIn("Not submitted", message)
        self.assertIn("Quality metrics, row 2: unknown Test type", message)
        self.assertIn("uniqueness, not null, range, allowed values, row count, custom", message)
        # One save: a message saved while ready is still Yes would start the workflow again.
        self.assertEqual(om.patches, [{"readyForReview": ["No"], "workflowMessage": message}])

    def test_every_problem_is_listed(self):
        message = self.message(OM({**self.draft(consumers=" ", refreshFrequency=None), "owners": []}))
        for field in ("Users", "Refresh frequency", "Owners"):
            self.assertIn(f"- {field}", message)

    def test_sent_back(self):
        self.assertIn("Sent back by the Data Governance Office", self.message(OM(self.draft("Rejected"))))

    def test_the_governor_is_told_what_to_set(self):
        for group, asked in ((None, True), ("Retention team", True), ("g" * 65, True), ("grp_retention", False)):
            with self.subTest(group):
                message = self.message(OM(product("In Review", accessGroup=group)))
                self.assertIn("In review", message)
                self.assertEqual("Access group" in message, asked)
        message = self.message(OM(product("In Review", accessGroup=None, targetProduct={"id": "target-1"})))
        self.assertNotIn("Target product", message)

    def test_an_edit_that_breaks_a_request_in_review_is_reported(self):
        message = self.message(OM(product("In Review", consumers=" ")))
        self.assertIn("Do not approve", message)
        self.assertIn("- Users", message)

    def test_an_approved_request_with_a_bad_value(self):
        message = self.message(OM(product(consumers=" ")))
        self.assertIn("- Users", message)
        self.assertIn("administrator", message)

    def test_an_invalid_access_group_that_was_approved(self):
        self.assertIn("accessGroup", self.message(OM(product(accessGroup="x;y"))))

    def test_target_without_repository(self):
        message = self.message(OM(product("Archived"), target_repository=None))
        self.assertIn("repository of the target product", message)
        self.assertIn("administrator", message)

    def test_not_decided_by_the_office(self):
        om = OM({**product(), "updatedBy": "data-citizen"})
        message = self.message(om)
        self.assertIn("not decided by the Data Governance Office", message)
        self.assertEqual(om.patches, [{"readyForReview": ["No"], "workflowMessage": message}])

    def test_technical_problem_hides_its_details_and_is_said_once(self):
        def down(args, stdin=None):
            raise SYNC["CommandFailed"](f"gh failed {NASTY}", errors=NASTY)

        om = OM(product("Archived"))
        run(om, down)
        message = self.message(om, down)  # a second run adds nothing
        self.assertIn("Technical problem", message)
        self.assertIn("req-1", message)
        self.assertNotIn("someone", message)
        self.assertNotIn("gh", message.split())

    def test_success_replaces_the_problem_in_the_save_of_the_link(self):
        om = OM(product("Archived", workflowMessage="Technical problem"))
        message = self.message(om)
        self.assertIn(ISSUE, message)
        self.assertEqual(om.patches, [{"requestIssue": ISSUE, "workflowMessage": message}])

    def test_issue_filled_in_by_hand(self):
        self.assertIn("Request issue", self.message(OM(product(requestIssue="https://example.org/mine"))))

    def test_messages_never_quote_the_request(self):
        bad = self.draft(decisionSupported=NASTY, goldTables=rows(["Table", "One row per"], [NASTY, NASTY]))
        self.assertNotIn("someone", self.message(OM({**bad, "name": NASTY})))

    def test_a_message_that_cannot_be_saved_does_not_block_the_others(self):
        om = OM(product("Archived", consumers=" "), product("Archived", ident="req-2"))
        save = om.set

        def refuse(ident, **values):
            if ident == "req-1":
                raise urllib.error.HTTPError("url", 400, "bad", {}, None)
            save(ident, **values)

        om.set = refuse
        self.assertEqual(run(om, GH())[0], 1)
        self.assertEqual(om.writes, [("req-2", "requestIssue", ISSUE)])


class AlertTest(unittest.TestCase):
    def test_messages_are_mailed_by_openmetadata_to_owner_and_governor(self):
        sent = []

        def urlopen(request, timeout):
            if request.full_url.endswith("/events/subscriptions"):
                sent.append(json.loads(request.data))
            return Answer({"id": "some-id", "extension": {"repository": "set"}})

        seed = SCRIPT.with_name("seed-requests.py")
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch.dict(os.environ, {"OM_TOKEN": "t"}), \
                contextlib.ExitStack() as stack:
            stack.callback(os.chdir, os.getcwd())
            os.chdir(seed.parent)
            runpy.run_path(str(seed))
        alert, published = sent
        # Only what the script writes: an owner saves a draft many times.
        self.assertEqual(alert["input"]["filters"][0]["arguments"][0]["input"],
                         [SYNC["BOT"], SYNC["ANNOUNCER"]])
        self.assertEqual(alert["resources"], ["dataProduct"])
        self.assertEqual([(to["type"], to["category"]) for to in alert["destinations"]],
                         [("Email", "Owners"), ("Email", "Users")])
        self.assertEqual(alert["destinations"][1]["config"]["receivers"], ["data-governor"])
        # Followers hear about publications only, not about the review.
        self.assertEqual(published["input"]["filters"][0]["arguments"][0]["input"], [SYNC["ANNOUNCER"]])
        self.assertEqual([(to["type"], to["category"]) for to in published["destinations"]], [("Email", "Followers")])


class PublishedTest(unittest.TestCase):
    run_url = "https://github.com/issacamara/dp-telecom-churn/actions/runs/42"

    def runs(self, *events, error=None):
        """GitHub with these successful runs, newest first; the first is run 42."""
        def gh(args, stdin=None):
            self.asked.append(args[-1])
            if error:
                raise error
            return json.dumps({"workflow_runs": [
                {"event": event, "updated_at": "2027-01-01T09:30:00Z",
                 "html_url": self.run_url if number == 0 else f"{self.run_url}{number}"}
                for number, event in enumerate(events)]})
        self.asked = []
        return gh

    def published(self, gh, om=None, status="Approved", **values):
        value = {**product(status, requestIssue=ISSUE, **values), "updatedBy": "request-sync"}
        if not om:
            om = OM(value)
            om.history["req-1"][1] = product()  # the script set the issue after the decision
        announcer, output = OM(), io.StringIO()
        announcer.current = om.current
        with contextlib.redirect_stdout(output):
            failed = SYNC["sync"](om, gh, NOW, no_repo, announcer)
        self.assertEqual((om.patches, announcer.writes), ([], []))
        return failed, output.getvalue(), announcer.messages, om

    def test_a_successful_deployment_is_announced_once(self):
        gh = self.runs("push")
        failed, _, messages, om = self.published(gh)
        self.assertEqual(failed, 0)
        message, = messages
        for part in ("Published", "2027-01-01", "quality gates", self.run_url):
            self.assertIn(part, message)
        self.assertIn("repos/issacamara/dp-telecom-churn/actions/workflows/ci.yml/runs?branch=main&status=success", self.asked[0])
        self.assertEqual(self.published(gh, om)[2], [])

    def test_a_new_version_is_announced(self):
        self.assertEqual(len(self.published(self.runs("push"), workflowMessage=f"**Published.** {self.run_url}0)")[2]), 1)

    def test_a_deployment_started_by_hand_counts(self):
        self.assertEqual(len(self.published(self.runs("workflow_dispatch"))[2]), 1)

    def test_a_pull_request_deploys_nothing(self):
        self.assertEqual(self.published(self.runs("pull_request"))[2], [])
        message, = self.published(self.runs("pull_request", "push"))[2]
        self.assertIn(f"{self.run_url}1)", message)

    def test_nothing_deployed_yet(self):
        self.assertEqual(self.published(self.runs())[:3], (0, "", []))

    def test_a_request_added_to_another_product_is_not_announced(self):
        self.published(self.runs("push"), status="Archived")
        self.assertEqual(self.asked, [])

    def test_an_issue_filled_in_by_hand_is_not_trusted(self):
        om = OM({**product(requestIssue=ISSUE), "updatedBy": "data-product-owner"})
        om.history["req-1"][1] = product()
        announcer = OM()
        with contextlib.redirect_stdout(io.StringIO()):
            SYNC["sync"](om, self.runs("push"), NOW, no_repo, announcer)
        self.assertEqual((self.asked, announcer.messages), ([], []))

    def test_the_key_may_not_read_actions(self):
        failed, output, messages, _ = self.published(self.runs(error=SYNC["CommandFailed"]("gh api failed", 403)))
        self.assertEqual((failed, messages), (0, []))
        self.assertIn("Actions", output)

    def test_a_deleted_repository_publishes_nothing(self):
        self.assertEqual(self.published(self.runs(error=SYNC["CommandFailed"]("gh api failed", 404)))[:3], (0, "", []))

    def test_github_down_keeps_the_last_message(self):
        failed, output, messages, _ = self.published(self.runs(error=SYNC["CommandFailed"]("gh api failed", 500)))
        self.assertEqual((failed, messages), (1, []))
        self.assertIn("req-1", output)


class Hub:
    """GitHub, and the commands that create a project. `crash` stops the script after that command."""

    def __init__(self, commits=None, crash=None):
        # Commit messages newest first; None when the repo does not exist.
        self.commits, self.crash = commits, crash
        self.commands, self.issues, self.sent, self.local = [], [], None, None
        self.kit_knows_requests = True

    def gh(self, args, stdin=None):
        self.commands.append((["gh", *args], {}))
        failed = SYNC["CommandFailed"]
        if args[0] == "api" and "/issues?" in args[-1]:
            return json.dumps([self.issues])
        if args[0] == "api":
            if self.commits is None:
                raise failed("gh api failed", 404)
            if "/commits?" not in args[-1]:
                return "[{}]"
            if not self.commits:
                raise failed("gh api failed", 409)
            return json.dumps([[{"commit": {"message": message}} for message in self.commits]])
        if args[:2] == ["issue", "create"]:
            self.issues.append({"html_url": ISSUE, "body": stdin})
            return ISSUE + "\n"
        return ""

    def run(self, args, stdin=None, cwd=None, timeout=60, **variables):
        self.commands.append((args, variables))
        if args[0] == "uvx":
            data = next(arg for arg in args if arg.startswith("request_file=")).split("=", 1)[1]
            self.sent = json.loads(Path(data).read_text(encoding="utf-8"))
            assert not data.startswith(args[-1]), "request.json is inside the project"
            saved = Path(args[-1], "requests", f"{self.sent['requestId'] if self.kit_knows_requests else 'orders-sample'}.json")
            saved.parent.mkdir(parents=True)
            saved.touch()
        elif args[0] == "bash":
            self.commits = self.commits or []
        elif args[:2] == ["git", "commit"]:
            self.local = args[args.index("--message") + 1]
        elif args[:2] == ["git", "push"]:
            assert self.commits == [], "pushed over existing commits"
            self.commits = [self.local]
        if self.crash == args[0] or self.crash == args[1]:
            self.crash = None
            raise SystemExit("stopped")
        return ""

    def create(self, request):
        with tempfile.TemporaryDirectory() as workdir:
            return SYNC["create_repo"](self.gh, self.run, request, Path(workdir))

    def named(self, *start):
        return [args for args, _ in self.commands if args[:len(start)] == list(start)]


@mock.patch.dict(os.environ, {"GH_TOKEN": "github-key", "OM_TOKEN": "catalog-key"})
class RepoTest(unittest.TestCase):
    link = f"https://github.com/{NEW}"
    saved = [("req-1", "repository", link), ("req-1", "requestIssue", ISSUE)]

    def test_new_repo(self):
        om, hub = OM(product()), Hub()
        self.assertEqual(run(om, hub.gh, hub.create)[0], 0)
        copier, = hub.named("uvx")
        answers = [copier[i + 1] for i, arg in enumerate(copier) if arg == "--data"]
        self.assertEqual({answer.split("=")[0]: answer.split("=")[1] for answer in answers
                          if not answer.startswith("request_file=")},
                         {"domain": "customer", "product": "churn_rate", "consumer_group": "grp_retention",
                          "github_owner": "issacamara", "create_github_repo": "false"})
        self.assertEqual(len(answers), 6)
        self.assertEqual(copier[copier.index("--vcs-ref") + 1], SYNC["KIT_REF"])
        self.assertRegex(SYNC["KIT_REF"], "^[0-9a-f]{40}$")
        self.assertEqual(hub.sent, SYNC["to_request"](product()))
        message, = hub.commits
        self.assertIn("req-1", message)
        self.assertIn("[skip ci]", message)
        push, = hub.named("git", "push")
        self.assertEqual(push[-2:], [f"https://github.com/{NEW}.git", "main"])
        self.assertFalse([arg for arg in push if "force" in arg or arg.startswith("+")])
        self.assertEqual((om.writes, len(hub.issues)), (self.saved, 1))

    def test_repo_without_commits(self):
        om, hub = OM(product()), Hub(commits=[])
        self.assertEqual(run(om, hub.gh, hub.create)[0], 0)
        self.assertEqual((len(hub.commits), om.writes), (1, self.saved))

    def test_repo_of_this_request(self):
        om, hub = OM(product()), Hub(["feat: silver", "chore: create data request req-1 [skip ci]"])
        self.assertEqual(run(om, hub.gh, hub.create)[0], 0)
        self.assertEqual((hub.named("uvx"), hub.named("bash"), hub.named("git")), ([], [], []))
        self.assertEqual(om.writes, self.saved)

    def test_repo_of_someone_else(self):
        for commits in (["Initial commit"], ["mentions req-1", "Initial commit"],
                        ["chore: create data request req-10 [skip ci]"]):
            with self.subTest(commits):
                om, hub = OM(product()), Hub(list(commits))
                failed, output = run(om, hub.gh, hub.create)
                self.assertEqual((failed, om.writes, hub.issues, hub.commits), (1, [], [], commits))
                self.assertIn("name conflict", output)
                self.assertEqual({args[:2][1] for args, _ in hub.commands}, {"api"})

    def test_github_down_is_not_a_missing_repo(self):
        for status in (None, 403, 500, 409):
            om, hub = OM(product()), Hub()
            hub.gh = mock.Mock(side_effect=SYNC["CommandFailed"]("gh api failed", status))
            self.assertEqual(run(om, hub.gh, hub.create)[0], 1)
            self.assertEqual((hub.commands, om.writes), ([], []))

    def test_crash_then_next_run(self):
        # "push" is a crash after the push, before the link is saved.
        for step in ("uvx", "bash", "commit", "push"):
            with self.subTest(step):
                om, hub = OM(product()), Hub(crash=step)
                with self.assertRaises(SystemExit):
                    run(om, hub.gh, hub.create)
                self.assertEqual(om.writes, [])
                self.assertEqual(run(om, hub.gh, hub.create)[0], 0)
                self.assertEqual((len(hub.commits), len(hub.issues), om.writes), (1, 1, self.saved))
                self.assertEqual(len(hub.named("git", "push")), 1)

    def test_no_request_text_reaches_a_command(self):
        columns = rows(["Table", "Column", "Meaning or calculation", "Classification"],
                       ["churn_monthly", "churn_rate", NASTY, "Internal"])
        metrics = rows(["Table", "Column", "Test type", "Parameters", "Description"], ["churn_monthly", "churn_rate", "columnValuesToBeBetween", NASTY, NASTY])
        value = product(decisionSupported=NASTY, consumers=NASTY, goldColumns=columns, qualityMetrics=metrics,
                        goldTables=rows(["Table", "One row per"], ["churn_monthly", NASTY]))
        value["owners"] = [{"type": "user", "name": NASTY}]
        hub = Hub()
        failed, output = run(OM(value), hub.gh, hub.create)
        self.assertEqual((failed, hub.sent["consumers"]), (0, NASTY))
        self.assertNotIn("someone", output)
        for args, variables in hub.commands:
            for given in [*args, *variables.values()]:
                self.assertNotIn("someone", given)

    def test_kit_refusal(self):
        hub = Hub()

        def refused(args, **options):
            raise SYNC["CommandFailed"]("uvx --python 3.12 failed (exit 1)", errors=f"ValueError: {NASTY}")

        hub.run = refused
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            failed, output = run(OM(product()), hub.gh, hub.create)
            details = Path(home, "kit-error-req-1.txt")
            self.assertEqual(failed, 1)
            self.assertIn("the kit refused the request or could not run", output)
            self.assertIn(str(details), output)
            self.assertNotIn("someone", output)
            self.assertIn(NASTY.replace("\r", "\n"), details.read_text(encoding="utf-8"))

    def test_kit_error_is_deleted_once_the_request_succeeds(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            mine, other = Path(home, "kit-error-req-1.txt"), Path(home, "kit-error-req-2.txt")
            mine.touch()
            other.touch()
            hub = Hub()
            self.assertEqual(run(OM(product()), hub.gh, hub.create)[0], 0)
            self.assertEqual((mine.exists(), other.exists()), (False, True))

    def test_kit_that_ignores_the_request(self):
        om, hub = OM(product()), Hub()
        hub.kit_knows_requests = False
        failed, output = run(om, hub.gh, hub.create)
        self.assertEqual((failed, om.writes, hub.commits, hub.named("bash"), hub.named("git")), (1, [], None, [], []))
        self.assertIn("KIT_REF", output)

    def test_real_git_and_what_each_command_receives(self):
        """Real git against a local folder in place of GitHub; gh and uvx are small stand-ins."""
        with tempfile.TemporaryDirectory() as folder:
            home, tools, work = (Path(folder, name) for name in ("home", "tools", "work"))
            for path in (home, tools, work, home / "issacamara"):
                path.mkdir()
            remote = home / "issacamara/dp-customer-churn_rate.git"
            (home / ".gitconfig").write_text(f'[url "{home}/issacamara/"]\n\tinsteadOf = https://github.com/issacamara/\n')
            (tools / "gh").write_text("#!/bin/sh\nexit 0\n")
            (tools / "uvx").write_text(
                "#!/bin/bash\nset -e\nproject=${!#}\nmkdir -p $project/deploy/scripts $project/requests\ncd $project\n"
                "touch requests/req-1.json requests/req-2.json\ngit init -q\n"
                "cat > deploy/scripts/create_github_repo.sh <<'END'\n"
                f"[ -d {remote} ] || git init -q --bare {remote}\n"
                "git checkout -q -B main\ngit add -A\ngit commit -q -m 'chore: generated'\nEND\n")
            for tool in tools.iterdir():
                tool.chmod(0o755)
            popen, calls = subprocess.Popen, []

            def recorded(args, **options):
                if "env" in options:  # not this test's own commands
                    calls.append((args, options["env"]))
                return popen(args, **options)

            def log():
                return subprocess.run(["git", "-C", str(remote), "log", "--format=%s", "main"], check=True,
                               stdout=subprocess.PIPE, encoding="utf-8").stdout.splitlines()

            request, hub = SYNC["to_request"](product()), Hub()
            variables = {"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(home)}
            with mock.patch.dict(os.environ, variables), mock.patch("subprocess.Popen", recorded):
                self.assertEqual(SYNC["create_repo"](hub.gh, SYNC["run"], request, work), self.link)
                message, = log()
                self.assertIn("req-1", message)

                # A repo that got other commits after the check: the push must not replace them.
                shutil.rmtree(work)
                work.mkdir()
                with self.assertRaisesRegex(RuntimeError, r"^git push --quiet failed \(exit 1\)$"):
                    SYNC["create_repo"](hub.gh, SYNC["run"], {**request, "requestId": "req-2"}, work)
                self.assertEqual(log(), [message])

            keys = {}
            for args, environment in calls[:4]:
                self.assertNotIn("catalog-key", environment.values())
                self.assertFalse([arg for arg in args if "github-key" in arg])
                self.assertLessEqual({"PATH", "HOME"}, set(environment))
                keys[" ".join(args[:2])] = "github-key" in environment.values()
            self.assertEqual(keys, {"uvx --python": False, "bash deploy/scripts/create_github_repo.sh": True,
                                    "git commit": False, "git push": True})
            self.assertNotIn("github-key", (work / "project/.git/config").read_text())
            # What copier leaves in its HOME is gone before the next run, and out of sight of the commands with the key.
            homes = [environment["HOME"] for _, environment in calls[:4]]
            self.assertEqual(homes, [str(work / "home"), str(home), str(home), str(home)])
            self.assertEqual(calls[0][1]["UV_CACHE_DIR"], f"{home}/.cache/uv")
            self.assertEqual(calls[0][1]["UV_PYTHON_INSTALL_DIR"], f"{home}/.local/share/uv/python")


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
            om.set("a", readyForReview=["No"], workflowMessage="Why")
            om.product("a")
        self.assertIn("after=x%3D", sent[1][1])
        # OpenMetadata leaves these out unless asked, and the messages would call them missing.
        self.assertIn("fields=extension,owners,domains", sent[0][1])
        self.assertIn("fields=extension,owners,domains", sent.pop()[1])
        method, path, body = sent[-1]
        self.assertEqual((method, path, json.loads(body)), (
            "PATCH", "dataProducts/a", [{"op": "add", "path": "/extension/readyForReview", "value": ["No"]},
                                        {"op": "add", "path": "/extension/workflowMessage", "value": "Why"}]))

    def test_openmetadata_down(self):
        output = io.StringIO()
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")), \
                mock.patch("subprocess.Popen") as gh, mock.patch.dict(os.environ, {"OM_TOKEN": "secret"}), \
                contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(stopped.exception.code, 1)
        gh.assert_not_called()
        self.assertNotIn("secret", output.getvalue())

    def test_gh_gets_text_on_standard_input(self):
        done = mock.Mock(returncode=1, **{"communicate.return_value": ("", "secret text")})
        with mock.patch("subprocess.Popen", return_value=done) as process, \
                mock.patch.dict(os.environ, {"GH_TOKEN": "key", "OM_TOKEN": "secret"}):
            with self.assertRaisesRegex(RuntimeError, r"^gh issue create failed \(exit 1\)$"):
                SYNC["gh"](["issue", "create"], "body")
        self.assertEqual(process.call_args.args[0], ["gh", "issue", "create"])
        self.assertEqual(done.communicate.call_args.args, ("body",))
        self.assertEqual(set(process.call_args.kwargs["env"]), {"PATH", "HOME", "GH_TOKEN"})

    def test_timeout_stops_the_whole_family(self):
        with tempfile.TemporaryDirectory() as folder:
            pid = Path(folder, "pid")
            script = Path(folder, "script")
            script.write_text(f"sleep 60 &\necho $! > {pid}\nwait\n")
            started = time.monotonic()
            with self.assertRaises(SYNC["CommandFailed"]) as failure:
                SYNC["run"](["bash", str(script), "--", "request text"], timeout=2)
            self.assertEqual(str(failure.exception), f"bash {script} -- timed out")
            self.assertLess(time.monotonic() - started, 30)
            grandchild = int(pid.read_text())
            for _ in range(50):
                try:
                    os.kill(grandchild, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.1)
            os.kill(grandchild, 9)
            self.fail("the grandchild is still running")


if __name__ == "__main__":
    unittest.main()
