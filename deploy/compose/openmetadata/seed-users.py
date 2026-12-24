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


def role(name, rule_effect, operations, resources):
    """Create or update a role backed by one policy of its own."""
    api("PUT", "policies", {"name": f"{name}Policy", "rules": [
        {"name": f"{name}Rule", "effect": rule_effect, "operations": operations, "resources": resources}]})
    return api("PUT", "roles", {"name": name, "policies": [f"{name}Policy"]})["id"]


def assign(user, *role_ids):
    user_id = api("GET", f"users/name/{user}")["id"]
    api("PATCH", f"users/{user_id}",
        [{"op": "add", "path": "/roles", "value": [{"id": i, "type": "role"} for i in role_ids]}],
        "application/json-patch+json")
    return user_id


def builtin(name):
    return api("GET", f"roles/name/{name}")["id"]


# Data Consumer may edit descriptions and tags, so read-only needs an explicit deny.
read_only = role("DataCitizen", "deny", [
    "EditDescription", "EditTags", "EditGlossaryTerms", "EditTier", "EditCertification"], ["all"])
# Owners already get every operation on what they own; this adds creating data products.
product_owner = role("DataProductOwner", "allow", ["Create"], ["dataProduct"])
governance = role("DataGovernance", "allow", ["All"], [
    "glossary", "glossaryTerm", "classification", "tag", "policy"])

assign("data-citizen", builtin("DataConsumer"), read_only)
assign("data-product-owner", builtin("DataConsumer"), product_owner)
governor = assign("data-governor", builtin("DataSteward"), governance)
api("PUT", "teams", {"name": "DataGovernanceOffice", "displayName": "Data Governance Office",
                     "teamType": "Group", "users": [governor]})
