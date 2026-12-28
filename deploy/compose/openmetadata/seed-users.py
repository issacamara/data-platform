"""Give the demo accounts their roles and team. Safe to re-run."""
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

assign("data-citizen", builtin("DataConsumer"), read_only)
assign("data-product-owner", builtin("DataConsumer"), product_owner)
governor = assign("data-governor", builtin("DataSteward"), governance)
# Not joinable: its members decide on data requests, so only an admin adds one.
api("PUT", "teams", {"name": "DataGovernanceOffice", "displayName": "Data Governance Office",
                     "teamType": "Group", "isJoinable": False, "users": [governor]})
