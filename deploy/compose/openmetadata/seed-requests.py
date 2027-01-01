"""Create the data request form, its approval workflow, and the bots and alerts of request-sync.py. Safe to re-run."""
import json
import os
import urllib.error
import urllib.request

API = "http://127.0.0.1:8585/api/v1"
BOT = "request-sync"
ANNOUNCER = "publish-announcer"
NO_PERSONAL = " Do not include personal or confidential data."


def table(*columns):
    return {"columns": list(columns)}


def choice(*values):
    return {"values": list(values), "multiSelect": False}


# name, label, type, type settings, what to write
FIELDS = [
    ("decisionSupported", "Decision it supports", "markdown", None,
     "The decision these figures will help you take. Example: where to spend the retention budget next quarter."
     + NO_PERSONAL),
    ("consumers", "Users", "markdown", None,
     "Who will use it, and how often. Example: the retention team, every Monday." + NO_PERSONAL),
    ("refreshFrequency", "Refresh frequency", "enum", choice("Daily", "Weekly", "Monthly"),
     "How often the figures must be updated. Example: Monthly."),
    ("goldTables", "Gold tables", "table-cp", table("Table", "One row per"),
     "The tables you want, at least one. Example: churn_monthly, one row per region and month."),
    ("goldColumns", "Gold columns", "table-cp",
     table("Table", "Column", "Meaning or calculation", "Classification"),
     "At least one column per table, classified Public, Internal, Confidential, PII or Restricted. Consumers see "
     "Confidential as its last 4 characters, PII as a hash and Restricted as empty. Example: churn_monthly, "
     "churn_rate, customers lost in the month / customers at its start, Internal."),
    ("qualityMetrics", "Quality metrics", "table-cp", table("Table", "Column", "Test type", "Parameters", "Description"),
     "At least one check per table. Test type: uniqueness, not null, range, allowed values, row count, or custom for "
     "any other check, described in words. The name of an OpenMetadata test also works. Column: for uniqueness, "
     "not null, range and allowed values only. Example: churn_monthly, churn_rate, range, minValue=0; maxValue=1, "
     "Churn rate is a share."),
    ("accessGroup", "Access group", "string", None,
     "Data Governance Office, for a new product: the exact directory group that may read it. Example: grp_marketing_consumers."),
    ("targetProduct", "Target product", "entityReference", ["dataProduct"],
     "Data Governance Office, to add to an existing product instead: that product. Example: churn."),
    ("readyForReview", "Ready for review", "enum", choice("No", "Yes"),
     "Set to Yes when the request is complete, to send it for review. Example: Yes."),
    ("workflowMessage", "Workflow message", "markdown", None,
     "Filled by the platform, leave empty: what happened to this request and what to do next, a few minutes after each "
     "step. Example: Not submitted. Quality metrics, row 2: unknown Test type."),
    ("requestIssue", "Request issue", "string", None,
     "Filled by the platform, leave empty: the GitHub issue of this request. "
     "Example: https://github.com/example/dp-telecom-churn/issues/1."),
    ("repository", "Repository", "string", None,
     "Filled by the platform, leave empty: the GitHub project of this product. "
     "Example: https://github.com/example/dp-telecom-churn."),
]


def api(method, path, body=None, content="application/json"):
    request = urllib.request.Request(
        f"{API}/{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Bearer {os.environ['OM_TOKEN']}", "Content-Type": content},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def patch(path, operation, field, value):
    api("PATCH", path, [{"op": operation, "path": field, "value": value}], "application/json-patch+json")


product_type = api("GET", "metadata/types/name/dataProduct")["id"]
for name, label, kind, config, description in FIELDS:
    field = {"name": name, "displayName": label, "description": description,
             "propertyType": {"id": api("GET", f"metadata/types/name/{kind}")["id"], "type": "type"}}
    if config:
        field["customPropertyConfig"] = {"config": config}
    api("PUT", f"metadata/types/{product_type}", field)

api("PUT", "policies", {"name": "RequestSyncPolicy", "rules": [
    {"name": "RequestSyncRule", "effect": "allow", "operations": ["ViewAll", "EditCustomFields"],
     "resources": ["dataProduct"]},
    # To check that a member of the office decided; a team's users need ViewAll, and bots get no team policy.
    {"name": "RequestSyncTeamRule", "effect": "allow", "operations": ["ViewAll"], "resources": ["team"]}]})
role = api("PUT", "roles", {"name": "RequestSync", "policies": ["RequestSyncPolicy"]})["id"]
# The server keeps the existing token on a re-run; botName is what lets the second PUT through.
for bot in (BOT, ANNOUNCER):
    api("PUT", "users", {"name": bot, "email": f"{bot}@open-metadata.org", "isBot": True, "botName": bot,
                         "authenticationMechanism": {"authType": "JWT", "config": {"JWTTokenExpiry": "Unlimited"}}})
    api("PUT", "bots", {"name": bot, "botUser": bot})
    # New bots also get DefaultBotRole, which can edit descriptions and tags: keep only our role.
    patch(f"users/{api('GET', f'users/name/{bot}')['id']}", "add", "/roles", [{"id": role, "type": "role"}])

# Two workflows on data products would both act on a request.
try:
    api("DELETE", "governance/workflowDefinitions/name/DataProductApprovalWorkflow?hardDelete=true")
except urllib.error.HTTPError as error:
    if error.code != 404:
        raise
with open("request-workflow.json") as file:
    workflow = json.load(file)
for node in workflow["nodes"]:
    if node["subType"] == "checkEntityAttributesTask":
        # OpenMetadata wants each rule as text; the file keeps it readable.
        node["config"]["rules"] = json.dumps(node["config"]["rules"])
api("PUT", "governance/workflowDefinitions", workflow)


def alert(name, label, description, writers, *destinations):
    """Email what these accounts write on a data product. OpenMetadata skips it while its settings have no mail server."""
    api("PUT", "events/subscriptions", {
        "name": name, "displayName": label, "description": description, "alertType": "Notification",
        "resources": ["dataProduct"], "trigger": {"triggerType": "RealTime"}, "enabled": True,
        "input": {"filters": [{"name": "filterByUpdaterName", "effect": "include", "prefixCondition": "AND",
                               "arguments": [{"name": "updateByUserList", "input": writers}]}]},
        "destinations": [{"category": category, "type": "Email", "config": config} for category, config in destinations]})


# The governor is named, because a team is only mailed at an address of its own.
alert("DataRequestMessages", "Data request messages",
      "Emails the owners of a data request and the data governor when its Workflow message changes.",
      [BOT, ANNOUNCER], ("Owners", {"sendToOwners": True}), ("Users", {"receivers": ["data-governor"]}))
alert("DataProductPublished", "Data product published",
      "Emails the followers of a data product when a new version passed every quality gate and is published.",
      [ANNOUNCER], ("Followers", {"sendToFollowers": True}))

for name in ("network", "churn", "usage", "customers"):
    try:
        product = api("GET", f"dataProducts/name/{name}?fields=extension")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            continue
        raise
    values = product.get("extension")
    if values and values.get("repository"):
        continue
    url = f"https://github.com/issacamara/dp-telecom-{name}"
    path = f"dataProducts/{product['id']}"
    if values:
        patch(path, "add", "/extension/repository", url)
    else:
        patch(path, "add", "/extension", {"repository": url})
