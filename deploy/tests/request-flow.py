"""Data request checks against a running OpenMetadata with the demo accounts."""
import base64
import copy
import json
import os
import runpy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:8585/api/v1"
OWNER_FIELDS = {
    "decisionSupported": "Where to spend the retention budget next quarter.",
    "consumers": "The retention team, every Monday.",
    "refreshFrequency": ["Monthly"],
    "goldTables": {"columns": ["Table", "One row per"],
                   "rows": [{"Table": "churn_monthly", "One row per": "region and month"}]},
    "goldColumns": {"columns": ["Table", "Column", "Meaning or calculation", "Classification"],
                    "rows": [{"Table": "churn_monthly", "Column": "churn_rate",
                              "Meaning or calculation": "Customers lost / customers at start",
                              "Classification": "Internal"}]},
    "qualityMetrics": {"columns": ["Table", "Column", "Test type", "Parameters", "Description"],
                       "rows": [{"Table": "churn_monthly", "Test type": "custom",
                                 "Description": "One row per region and month"}]},
    "readyForReview": ["No"],
}
PROPERTIES = {*OWNER_FIELDS, "accessGroup", "targetProduct", "requestIssue", "repository", "workflowMessage"}


def call(token, method, path, body=None):
    """Return the HTTP status and the JSON answer."""
    content = "application/json-patch+json" if method == "PATCH" else "application/json"
    headers = {"Content-Type": content, **({"Authorization": f"Bearer {token}"} if token else {})}
    request = urllib.request.Request(
        f"{API}/{path}", data=None if body is None else json.dumps(body).encode(), method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def ok(token, method, path, body=None):
    status, answer = call(token, method, path, body)
    assert status in (200, 201), f"{method} {path}: {status} {answer}"
    return answer


def login(user):
    password = base64.b64encode(b"Admin1234567").decode()
    return ok(None, "POST", "users/login",
              {"email": f"{user}@open-metadata.org", "password": password})["accessToken"]


def add(field, value):
    return {"op": "add", "path": f"/extension/{field}", "value": value}


def bot_token(admin, name="request-sync"):
    # Fetched as Task 4's playbook will: an admin reads the bot's token.
    bot_id = ok(admin, "GET", f"users/name/{name}")["id"]
    return ok(admin, "GET", f"users/token/{bot_id}")["JWTToken"]


def new_request(admin, owner, fields, prefix="request", area="demo"):
    """Create a data request as its owner, then fill in its form."""
    ok(admin, "PUT", "domains", {"name": area, "description": "demo", "domainType": "Aggregate"})
    owner_id = ok(admin, "GET", "users/name/marketing-owner")["id"]
    product = ok(owner, "POST", "dataProducts", {
        "name": f"{prefix}_{time.time_ns()}", "description": "A data request", "domains": [area],
        "owners": [{"id": owner_id, "type": "user"}]})
    ok(owner, "PATCH", f"dataProducts/{product['id']}", [{"op": "add", "path": "/extension", "value": fields}])
    return product


def form():
    admin, owner, governor, citizen = map(
        login, ["om-admin", "marketing-owner", "data-governor", "marketing-citizen"])

    defined = ok(admin, "GET", "metadata/types/name/dataProduct?fields=customProperties")["customProperties"]
    described = {p["name"] for p in defined if p.get("description")}
    assert PROPERTIES <= described, f"missing or undescribed: {PROPERTIES - described}"

    path = f"dataProducts/{new_request(admin, owner, OWNER_FIELDS)['id']}"

    group = [add("accessGroup", "grp_retention")]
    status, _ = call(citizen, "PATCH", path, group)
    assert status == 403, f"marketing-citizen set accessGroup: {status}"
    ok(governor, "PATCH", path, group)
    ok(governor, "PATCH", path, [add("targetProduct", {"id": path.split("/")[1], "type": "dataProduct"})])

    bot = bot_token(admin)
    ok(bot, "PATCH", path, [add("requestIssue", "https://github.com/example/demo/issues/1")])
    status, _ = call(bot, "PATCH", path, [{"op": "replace", "path": "/description", "value": "changed"}])
    assert status == 403, f"request-sync changed the description: {status}"

    announcer = bot_token(admin, "publish-announcer")
    ok(announcer, "PATCH", path, [add("workflowMessage", "**Published.**")])
    status, _ = call(announcer, "PATCH", path, [{"op": "replace", "path": "/description", "value": "changed"}])
    assert status == 403, f"publish-announcer changed the description: {status}"
    followers = ok(admin, "GET", "events/subscriptions/name/DataProductPublished")
    assert followers["enabled"] and [to["category"] for to in followers["destinations"]] == ["Followers"], followers

    # One alert after two installs, and no mail server: OpenMetadata then skips the emails.
    alert = ok(admin, "GET", "events/subscriptions/name/DataRequestMessages")
    assert alert["enabled"] and len(alert["destinations"]) == 2, alert
    assert "request-sync" in json.dumps(alert["filteringRules"]), alert["filteringRules"]
    print("form: ok")


def ready_fields(**changes):
    """The complete form, ready for review; a change replaces a field, None removes it."""
    fields = {**copy.deepcopy(OWNER_FIELDS), "readyForReview": ["Yes"], **changes}
    return {name: value for name, value in fields.items() if value is not None}


def with_row(field, **cells):
    """A table of the complete form whose only row has other cells."""
    table = copy.deepcopy(OWNER_FIELDS[field])
    table["rows"][0].update(cells)
    return table


def two_rows(field, name="usage_monthly"):
    """A table of the complete form with a second row, for another table unless named."""
    table = copy.deepcopy(OWNER_FIELDS[field])
    table["rows"].append({**table["rows"][0], "Table": name})
    return table


COLUMN_TEST = {"Test type": "columnValuesToBeNotNull", "Column": "churn_rate"}
INCOMPLETE = {
    "no gold table": ready_fields(goldTables=None),
    "an unknown test type": ready_fields(qualityMetrics=with_row("qualityMetrics", **{"Test type": "freshness"})),
    "a column test without column": ready_fields(
        qualityMetrics=with_row("qualityMetrics", **{**COLUMN_TEST, "Column": ""})),
    "a table test with a column": ready_fields(qualityMetrics=with_row("qualityMetrics", Column="churn_rate")),
    "a short column test without column": ready_fields(
        qualityMetrics=with_row("qualityMetrics", **{"Test type": "uniqueness"})),
    "a column that is not listed": ready_fields(
        qualityMetrics=with_row("qualityMetrics", **{**COLUMN_TEST, "Column": "other"})),
    "a column of another gold table": ready_fields(
        goldTables=two_rows("goldTables"),
        goldColumns={**OWNER_FIELDS["goldColumns"], "rows": OWNER_FIELDS["goldColumns"]["rows"] + [
            {**OWNER_FIELDS["goldColumns"]["rows"][0], "Table": "usage_monthly", "Column": "minutes"}]},
        qualityMetrics={**OWNER_FIELDS["qualityMetrics"], "rows": [
            {**OWNER_FIELDS["qualityMetrics"]["rows"][0], **COLUMN_TEST, "Column": "minutes"},
            {**OWNER_FIELDS["qualityMetrics"]["rows"][0], "Table": "usage_monthly"}]}),
    "a table test with a column of spaces": ready_fields(qualityMetrics=with_row("qualityMetrics", Column=" ")),
    "a metric without description": ready_fields(qualityMetrics=with_row("qualityMetrics", Description="")),
    "a gold table without columns": ready_fields(
        goldTables=two_rows("goldTables"), qualityMetrics=two_rows("qualityMetrics")),
    "a gold table without quality metric": ready_fields(
        goldTables=two_rows("goldTables"), goldColumns=two_rows("goldColumns")),
    "an empty cell": ready_fields(goldColumns=with_row("goldColumns", **{"Meaning or calculation": ""})),
    "a blank cell": ready_fields(goldTables=with_row("goldTables", **{"One row per": " "})),
    "classification Secret": ready_fields(goldColumns=with_row("goldColumns", Classification="Secret")),
    "a space after one table name": ready_fields(goldColumns=with_row("goldColumns", Table="churn_monthly ")),
    "a table named todo": ready_fields(**{
        field: with_row(field, Table="todo_monthly") for field in ("goldTables", "goldColumns", "qualityMetrics")}),
    "a column named todo": ready_fields(goldColumns=with_row("goldColumns", Column="todo_rate")),
    "a table named Churn Monthly": ready_fields(**{
        field: with_row(field, Table="Churn Monthly") for field in ("goldTables", "goldColumns", "qualityMetrics")}),
    "a column named Churn Rate": ready_fields(goldColumns=with_row("goldColumns", Column="Churn Rate")),
    "a column with an accent": ready_fields(goldColumns=with_row("goldColumns", Column="qualit\u00e9")),
    "a column that starts with a digit": ready_fields(goldColumns=with_row("goldColumns", Column="1_rate")),
    "a column of 41 characters": ready_fields(goldColumns=with_row("goldColumns", Column="c" * 41)),
    "a table listed twice": ready_fields(goldTables=two_rows("goldTables", "churn_monthly")),
    "a column listed twice": ready_fields(goldColumns=two_rows("goldColumns", "churn_monthly")),
    "ready is No": ready_fields(readyForReview=["No"]),
}
# `_` and 19 digits follow the prefix: a name of 40 characters.
LONGEST = {"prefix": "a" * 20, "area": "a" * 19}
BAD_NAMES = {
    "a product named todo": {"prefix": "todo"},
    "a product named Churn Rate": {"prefix": "Churn Rate"},
    "a product name of 41 characters": {"prefix": "a" * 21},
    "an area named Demo Area": {"area": "Demo Area"},
    "area and name of 60 characters": {**LONGEST, "area": "a" * 20},
}


def workflow():
    admin, owner, governor = map(login, ["om-admin", "marketing-owner", "data-governor"])
    office = {user["id"] for user in ok(admin, "GET", "teams/name/DataGovernanceOffice?fields=users")["users"]}
    owner_id = ok(admin, "GET", "users/name/marketing-owner")["id"]
    approve = [{"op": "add", "path": "/entityStatus", "value": "Approved"}]

    def status(product):
        return ok(admin, "GET", f"dataProducts/{product['id']}")["entityStatus"]

    def tasks(product):
        query = f"tasks?aboutEntity={urllib.parse.quote(product['fullyQualifiedName'])}&statusGroup=open"
        return ok(admin, "GET", query)["data"]

    def wait_status(product, expected):
        for _ in range(60):
            if (current := status(product)) == expected:
                return
            time.sleep(1)
        raise AssertionError(f"{product['name']} is {current}, not {expected}")

    def wait_task(product, *decided):
        """The one open task of a request, other than those already decided."""
        for _ in range(60):
            found = [task for task in tasks(product) if task["id"] not in decided]
            if found:
                break
            time.sleep(1)
        assert len(found) == 1, f"{product['name']}: {len(found)} open tasks, not 1"
        assignees = {user["id"] for user in found[0]["assignees"]}
        # OpenMetadata replaces a team by its members when it assigns a task.
        assert assignees == office, f"assigned to {found[0]['assignees']}, not the DataGovernanceOffice"
        return found[0]

    def refused(token, method, path, body, what):
        code, answer = call(token, method, path, body)
        assert code == 403, f"{what}: {code} {answer}"

    def decide(task, choice, **comment):
        ok(governor, "POST", f"tasks/{task['id']}/resolve", {"transitionId": choice, **comment})

    def fill(product, field, value):
        ok(governor, "PATCH", f"dataProducts/{product['id']}", [add(field, value)])

    def assert_decided_by_governor(product, final):
        """request-sync trusts a decision by who wrote the version that made the status final."""
        versions = ok(admin, "GET", f"dataProducts/{product['id']}/versions")["versions"]
        # Newest first, each one as text.
        decided = next(v for v in map(json.loads, reversed(versions)) if v["entityStatus"] == final)
        writer = decided["updatedBy"], decided.get("impersonatedBy")
        assert writer == ("data-governor", "governance-bot"), f"{final} was written by {writer}"

    def submit(fields=None, **names):
        product = new_request(admin, owner, fields or ready_fields(), **names)
        wait_status(product, "In Review")
        return product, wait_task(product)

    incomplete = {what: new_request(admin, owner, fields) for what, fields in INCOMPLETE.items()}
    incomplete.update({what: new_request(admin, owner, ready_fields(), **names)
                       for what, names in BAD_NAMES.items()})
    draft = incomplete["ready is No"]
    refused(owner, "PATCH", f"dataProducts/{draft['id']}", approve, "the owner approved a draft")

    # Two tables may have a column of the same name.
    tables = {field: two_rows(field) for field in ("goldTables", "goldColumns", "qualityMetrics")}
    # One column for each of the five tiers: the form must let every one of them into review.
    first = tables["goldColumns"]["rows"][0]
    tables["goldColumns"]["rows"] += [{**first, "Column": f"tier_{n}", "Classification": tier}
                                      for n, tier in enumerate(["Public", "Confidential", "PII", "Restricted"])]
    # A column test next to the table tests, on the other table.
    tables["qualityMetrics"]["rows"].append({**tables["qualityMetrics"]["rows"][1], **COLUMN_TEST,
                                             "Parameters": "none"})
    found = ok(admin, "GET", "governance/workflowDefinitions?limit=100")["data"]
    shown = [item.get("displayName") for item in found if item["name"] == "DataRequestWorkflow"]
    assert shown == ["OMEA DP Workflow"], shown

    product, task = submit(ready_fields(**tables), **LONGEST)
    assert len(product["name"]) == 40, product["name"]
    path = f"dataProducts/{product['id']}"
    refused(owner, "PATCH", path, approve, "the owner approved a request in review")
    # The later complete request is in review, so these were looked at too; leave slow ones some time.
    time.sleep(10)
    for what, request in incomplete.items():
        assert status(request) == request["entityStatus"], f"{what}: {status(request)}"
        assert not tasks(request), f"{what}: the office has a task"

    # The known ways an owner could decide in place of the office.
    to_owner = {"op": "add", "path": "/assignees", "value": [{"id": owner_id, "type": "user"}]}
    refused(owner, "POST", f"tasks/{task['id']}/resolve", {"transitionId": "new"}, "the owner decided")
    refused(owner, "PATCH", f"tasks/{task['id']}", [to_owner], "the owner took the task")
    to_owner_and_more = [to_owner, {"op": "add", "path": "/description", "value": "mine"}]
    refused(owner, "PATCH", f"tasks/{task['id']}", to_owner_and_more, "the owner took the task")
    refused(owner, "POST", f"tasks/{task['id']}/close", {}, "the owner closed the task")
    refused(owner, "DELETE", f"tasks/{task['id']}", None, "the owner deleted the task")
    refused(owner, "POST", "tasks", {
        "type": "RequestApproval", "category": "Approval", "assignees": ["marketing-citizen"],
        "about": f"<#E::dataProduct::{product['fullyQualifiedName']}>"}, "the owner asked someone else")
    team = ok(admin, "GET", "teams/name/DataGovernanceOffice")["id"]
    refused(owner, "PATCH", f"users/{owner_id}",
            [{"op": "add", "path": "/teams", "value": [{"id": team, "type": "team"}]}], "the owner joined the office")

    # Still refused once the requester has given the request, access group filled in, to a colleague.
    given, given_task = submit()
    citizen_id = ok(admin, "GET", "users/name/marketing-citizen")["id"]
    ok(owner, "PATCH", f"dataProducts/{given['id']}", [
        add("accessGroup", "grp_retention"),
        {"op": "replace", "path": "/owners", "value": [{"id": citizen_id, "type": "user"}]}])
    to_colleague = {"op": "add", "path": "/assignees", "value": [{"id": citizen_id, "type": "user"}]}
    refused(owner, "PATCH", f"tasks/{given_task['id']}", [to_colleague, to_owner_and_more[1]],
            "the requester gave the task to a colleague")
    refused(owner, "POST", f"tasks/{given_task['id']}/close", {}, "the requester closed the task")

    # The script's own checks, on what the server really answers to its bot.
    script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "compose/openmetadata/request-sync.py"))
    os.environ["OM_TOKEN"] = bot_token(admin)
    om = script["OpenMetadata"]()
    assert script["problems"](om.product(product["id"])) == [], script["problems"](om.product(product["id"]))
    for what, request in incomplete.items():
        assert bool(script["problems"](om.product(request["id"]))) == (what != "ready is No"), f"{what}: wrong message"

    # A message, as request-sync writes it: with the reset on a draft, alone on a request in review.
    bot = bot_token(admin)
    told = incomplete["an unknown test type"]
    ok(bot, "PATCH", f"dataProducts/{told['id']}", [add("readyForReview", ["No"]), add("workflowMessage", "- row 1")])
    ok(bot, "PATCH", path, [add("workflowMessage", "In review")])
    time.sleep(10)
    assert [open_task["id"] for open_task in tasks(product)] == [task["id"]], "a message changed the office's task"
    assert status(told) == told["entityStatus"] and not tasks(told), "a message started a review"

    # New product: only with a valid access group.
    decided = []
    for group in (None, "Retention team"):
        if group:
            fill(product, "accessGroup", group)
        decide(task, "new")
        decided.append(task["id"])
        task = wait_task(product, *decided)
        assert status(product) == "In Review", f"approved with access group {group}"
    fill(product, "accessGroup", "grp_retention")
    decide(task, "new")
    wait_status(product, "Approved")
    assert_decided_by_governor(product, "Approved")
    # What request-sync reads to check the decision, with its own rights.
    team = ok(bot, "GET", "teams/name/DataGovernanceOffice?fields=users")
    assert {user["name"] for user in team["users"]} >= {"data-governor"}, team
    ok(bot, "GET", f"{path}/versions")
    refused(bot, "PATCH", f"teams/{team['id']}", [{"op": "add", "path": "/description", "value": "changed"}],
            "request-sync edited a team")
    ok(bot, "PATCH", path, [add("requestIssue", "https://github.com/example/demo/issues/1"),
                            add("workflowMessage", "Approved")])
    time.sleep(10)
    assert status(product) == "Approved" and not tasks(product), "saving requestIssue restarted the review"

    product, task = submit()
    fill(product, "accessGroup", "grp_retention")
    decide(task, "new")
    wait_status(product, "Approved")

    # Existing product: only with a target product.
    target = {"id": draft["id"], "type": "dataProduct"}
    product, task = submit()
    decide(task, "existing")
    task = wait_task(product, task["id"])
    fill(product, "targetProduct", target)
    decide(task, "existing")
    wait_status(product, "Archived")
    assert_decided_by_governor(product, "Archived")

    # The server does not refuse a missing comment for this task type: its web page does, from this flag.
    product, task = submit()
    asks_comment = {choice["id"] for choice in task["availableTransitions"] if choice.get("requiresComment")}
    assert asks_comment == {"send_back"}, asks_comment
    decide(task, "send_back", comment="Please name the decision.")
    wait_status(product, "Rejected")
    # The edit matters: OpenMetadata merges an owner's successive saves, so No then Yes alone changes nothing.
    for field, value in (("decisionSupported", "Which customers to call first."),
                         ("readyForReview", ["No"]), ("readyForReview", ["Yes"])):
        ok(owner, "PATCH", f"dataProducts/{product['id']}", [add(field, value)])
    wait_status(product, "In Review")
    wait_task(product, task["id"])
    print("workflow: ok")


if __name__ == "__main__":
    {"form": form, "workflow": workflow}[sys.argv[1]]()
