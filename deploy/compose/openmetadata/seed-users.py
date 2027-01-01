"""Give the demo accounts their business areas, roles and team, and create the publisher bot. Safe to re-run."""
import json
import os
import urllib.request

API = "http://127.0.0.1:8585/api/v1"


def api(method, path, body=None, content="application/json"):
    request = urllib.request.Request(
        f"{API}/{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Bearer {os.environ['OM_TOKEN']}", "Content-Type": content},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def role(name, *rules):
    """Create or update a role backed by one policy of its own.

    A rule is (effect, operations, resources), and optionally a condition."""
    api("PUT", "policies", {"name": f"{name}Policy", "rules": [
        {"name": f"{name}Rule{number}", "effect": effect, "operations": operations, "resources": resources,
         **({"condition": condition[0]} if condition else {})}
        for number, (effect, operations, resources, *condition) in enumerate(rules, 1)]})
    return api("PUT", "roles", {"name": name, "policies": [f"{name}Policy"]})["id"]


def assign(user, *role_ids):
    user_id = api("GET", f"users/name/{user}")["id"]
    api("PATCH", f"users/{user_id}",
        [{"op": "add", "path": "/roles", "value": [{"id": i, "type": "role"} for i in role_ids]}],
        "application/json-patch+json")
    return user_id


def builtin(name):
    return api("GET", f"roles/name/{name}")["id"]


# Owners get every operation on tasks about what they own, and filers may edit, close and delete theirs.
# Without these, the requester could hand the office's task, or an approval task of their own making, to a
# colleague who approves it, or close it and leave the request in review for good.
# isTaskFiler() still holds once the requester has given the request to another owner.
# EditAll is there because a patch of several fields at once is only checked against EditAll.
NO_SELF_APPROVAL = (("deny", ["EditAll", "ReassignTask", "CloseTask", "Delete"], ["task"],
                     "isOwner() || isTaskFiler()"),
                    ("deny", ["CreateTask"], ["dataProduct"], "isOwner()"))

# Data Consumer may edit descriptions and tags, so read-only needs an explicit deny.
read_only = role("DataCitizen", ("deny", [
    "EditDescription", "EditTags", "EditGlossaryTerms", "EditTier", "EditCertification"], ["all"]),
    *NO_SELF_APPROVAL)
# Owners already get every operation on what they own; this adds creating data products.
product_owner = role("DataProductOwner", ("allow", ["Create"], ["dataProduct"]), *NO_SELF_APPROVAL)
# The second rule lets the office fill in its fields of a data request it does not own.
governance = role("DataGovernance",
                  ("allow", ["All"], ["glossary", "glossaryTerm", "classification", "tag", "policy"]),
                  ("allow", ["EditCustomFields"], ["dataProduct"]))

for area in ("marketing", "network"):
    domain = api("PUT", "domains", {"name": area, "displayName": area.title(), "domainType": "Source-aligned",
                                    "description": f"{area.title()} business area"})["id"]
    for user, own in ((f"{area}-owner", product_owner), (f"{area}-citizen", read_only)):
        user_id = assign(user, builtin("DataConsumer"), own)
        api("PATCH", f"users/{user_id}", [{"op": "add", "path": "/domains", "value": [{"id": domain, "type": "domain"}]}],
            "application/json-patch+json")
governor = assign("data-governor", builtin("DataSteward"), governance)
# Not joinable: its members decide on data requests, so only an admin adds one.
api("PUT", "teams", {"name": "DataGovernanceOffice", "displayName": "Data Governance Office",
                     "teamType": "Group", "isJoinable": False, "users": [governor]})

# Every night OpenMetadata would check the data contracts again. It has no test runner here, so it would replace the result
# that each pipeline run sends (publish_run.py) with Aborted. Not deleted: a restart would schedule it again.
app = api("GET", "apps/name/DataContractValidationApplication")
api("PATCH", f"apps/{app['id']}", [{"op": "add", "path": "/appSchedule", "value": {"scheduleTimeline": "None"}}],
    "application/json-patch+json")

# The bot the data product repos publish with. It may write all metadata, but no account: every product repo reads
# its token, which must not be a way to make or change users and bots.
BOT = "dp-publisher-bot"
publisher = role("DataPublisher", ("allow", ["All"], ["All"]), ("deny", ["Create", "EditAll", "Delete"], ["user", "bot"]))
# The server keeps the existing token on a re-run; botName is what lets the second PUT through.
api("PUT", "users", {"name": BOT, "email": f"{BOT}@open-metadata.org", "isBot": True, "botName": BOT,
                     "authenticationMechanism": {"authType": "JWT", "config": {"JWTTokenExpiry": "Unlimited"}}})
api("PUT", "bots", {"name": BOT, "botUser": BOT})
bot_id = assign(BOT, publisher)
# The only output: the playbook stores it in Secret Manager without showing it.
print(api("GET", f"users/token/{bot_id}")["JWTToken"])
