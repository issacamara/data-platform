"""Open a GitHub issue for each decided data request. Safe to re-run."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "http://127.0.0.1:8585/api/v1"
OWNER = "issacamara"
OFFICE = "DataGovernanceOffice"
LABEL = "data-request"
IDENTIFIER = r"[a-z][a-z0-9_]{0,39}"
GROUP = r"[A-Za-z][A-Za-z0-9_.-]*"


class OpenMetadata:
    def api(self, method, path, body=None, content="application/json"):
        request = urllib.request.Request(
            f"{API}/{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Authorization": f"Bearer {os.environ['OM_TOKEN']}", "Content-Type": content},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def products(self):
        found, after = [], ""
        while after is not None:
            page = self.api("GET", f"dataProducts?fields=extension&limit=100{after}")
            found += page["data"]
            cursor = page["paging"].get("after")
            after = f"&after={urllib.parse.quote(cursor, safe='')}" if cursor else None
        return found

    def product(self, ident):
        return self.api("GET", f"dataProducts/{urllib.parse.quote(ident, safe='')}?fields=extension")

    def versions(self, ident):
        """Newest first; the server sends each version as text."""
        return [json.loads(version) for version in self.api("GET", f"dataProducts/{ident}/versions")["versions"]]

    def members(self, team):
        found = self.api("GET", f"teams/name/{urllib.parse.quote(team, safe='')}?fields=users")
        return {user["name"] for user in found.get("users") or []}

    def set(self, ident, field, value):
        self.api("PATCH", f"dataProducts/{ident}", [{"op": "add", "path": f"/extension/{field}", "value": value}],
                 "application/json-patch+json")


def gh(args, stdin=None):
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, encoding="utf-8", timeout=60)
    if done.returncode:
        # Its output is not repeated: it could quote the request.
        raise RuntimeError(f"gh {args[0]} {args[1]} failed (exit {done.returncode})")
    return done.stdout


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: missing")
    return value


def matching(value, pattern, field):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{field}: not allowed")
    return value


def chosen(extension, field):
    """OpenMetadata stores a choice as a list."""
    value = extension.get(field)
    return value[0] if isinstance(value, list) and value else None


def rows(extension, field):
    found = (extension.get(field) or {}).get("rows")
    if not found:
        raise ValueError(f"{field}: missing")
    return found


def to_request(product):
    """The design's request.json, from a data product in the version the office decided on."""
    extension = product.get("extension") or {}
    status = product.get("entityStatus")
    if status not in ("Approved", "Archived"):
        raise ValueError("entityStatus: not decided")
    name = matching(product.get("name"), IDENTIFIER, "name")
    domain = matching(next((d.get("name") for d in product.get("domains") or []), None), IDENTIFIER, "domain")
    owners = [text(owner.get("name"), "owners") for owner in product.get("owners") or []]
    if not owners:
        raise ValueError("owners: missing")
    frequency = matching(chosen(extension, "refreshFrequency"), "Daily|Weekly|Monthly", "refreshFrequency")

    tables = {}
    for row in rows(extension, "goldTables"):
        table = matching(row.get("Table"), IDENTIFIER, "goldTables, Table")
        if table in tables:
            raise ValueError("goldTables: a table is listed twice")
        tables[table] = {"name": table, "oneRowPer": text(row.get("One row per"), "goldTables, One row per"),
                         "columns": []}
    columns = rows(extension, "goldColumns")
    metrics = rows(extension, "qualityMetrics")
    for field, listed in (("goldColumns", columns), ("qualityMetrics", metrics)):
        if {matching(row.get("Table"), IDENTIFIER, f"{field}, Table") for row in listed} != set(tables):
            raise ValueError(f"{field}: tables differ from goldTables")
    for row in columns:
        classification = matching(row.get("Classification"), "Public|Internal", "goldColumns, classification")
        tables[row["Table"]]["columns"].append({
            "name": matching(row.get("Column"), IDENTIFIER, "goldColumns, Column"),
            "meaning": text(row.get("Meaning or calculation"), "goldColumns, Meaning or calculation"),
            "classification": classification.lower()})

    request = {
        "formatVersion": 1,
        "requestId": product["id"],
        "decision": "new" if status == "Approved" else "existing",
        "name": name,
        "domain": domain,
        "owners": owners,
        "decisionSupported": text(extension.get("decisionSupported"), "decisionSupported"),
        "consumers": text(extension.get("consumers"), "consumers"),
        "refreshFrequency": frequency.lower(),
        "goldTables": list(tables.values()),
        "qualityMetrics": [
            {"number": number, "table": row["Table"],
             "check": text(row.get("What is checked"), "qualityMetrics, What is checked"),
             "dimension": text(row.get("Dimension"), "qualityMetrics, Dimension"),
             "target": text(row.get("Target"), "qualityMetrics, Target")}
            for number, row in enumerate(metrics, 1)],
    }
    if status == "Approved":
        request["accessGroup"] = matching(extension.get("accessGroup"), GROUP, "accessGroup")
    else:
        target = (extension.get("targetProduct") or {}).get("name")
        request["targetProduct"] = matching(target, IDENTIFIER, "targetProduct")
    return request


def fenced(content, indent="", language="text"):
    """A block GitHub shows as written: no formatting, no notification."""
    # A lone carriage return also ends a Markdown line, and would escape the indentation.
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    fence = "`" * max(3, 1 + max(map(len, re.findall("`+", content)), default=0))
    return "\n".join(indent + line for line in [fence + language, *content.split("\n"), fence])


def marker(request_id):
    return f"<!-- request:{request_id} -->"


def issue_body(request):
    asked = (f"Owners: {', '.join(request['owners'])}\nBusiness area: {request['domain']}\n"
             f"Refresh frequency: {request['refreshFrequency']}\n\nUsers:\n{request['consumers']}\n\n"
             f"Decision it supports:\n{request['decisionSupported']}")
    tables = "\n\n".join(
        f"{table['name']}: one row per {table['oneRowPer']}\n" + "\n".join(
            f"- {column['name']} ({column['classification']}): {column['meaning']}" for column in table["columns"])
        for table in request["goldTables"])
    checklist = "\n".join(
        f"{metric['number']}. [ ] Metric {metric['number']}\n\n" + fenced(
            f"{metric['table']}: {metric['check']}\nDimension: {metric['dimension']}\nTarget: {metric['target']}",
            " " * (len(str(metric["number"])) + 2))
        for metric in request["qualityMetrics"])
    return "\n\n".join([
        marker(request["requestId"]),
        "## Who asked and why", fenced(asked),
        "## Gold tables", fenced(tables),
        "## Quality metrics", checklist,
        "## Left to engineers",
        "- Data types\n- Bronze tables and their quality rules\n- Silver tables\n- SQL\n- Executable gold rules",
        "## request.json", fenced(json.dumps(request, indent=2, ensure_ascii=False), language="json"),
    ]) + "\n"


def ensure_issue(gh, repo, request):
    """The request's issue in owner/name, opened unless it is already there."""
    # Not `gh issue list --label`: its search index lags behind, and a label can be removed.
    pages = json.loads(gh(["api", "--paginate", "--slurp", f"repos/{repo}/issues?state=all&per_page=100"]))
    for issue in (issue for page in pages for issue in page):
        # Only the first line: request text further down could quote another request's marker.
        if "pull_request" not in issue and (issue["body"] or "").startswith(marker(request["requestId"])):
            return issue["html_url"]
    gh(["label", "create", LABEL, "--force", "--repo", repo])
    return gh(["issue", "create", "--repo", repo, "--title", f"Data request: {request['name']}",
               "--label", LABEL, "--body-file", "-"], issue_body(request)).strip()


def decided_version(om, ident, status):
    """The version that made the status final: an owner can still edit the request afterwards."""
    decided = None
    for version in om.versions(ident):
        if version.get("entityStatus") != status:
            break
        decided = version
    if decided is None:
        raise ValueError("approved version: not found")
    # Permission rules leave other ways to get a request approved, so check who did it.
    who = decided.get("updatedBy")
    owners = decided.get("owners") or []
    if (who not in om.members(OFFICE)
            or any(who == owner.get("name") for owner in owners if owner.get("type") == "user")
            or any(who in om.members(owner["name"]) for owner in owners if owner.get("type") == "team")):
        raise ValueError("not decided by the Data Governance Office")
    return decided


def repository(url, field):
    """owner/name of a product's repo. Owners can edit the field and the key reaches every repo."""
    found = re.fullmatch(rf"https://github\.com/({re.escape(OWNER)}/dp-[A-Za-z0-9_-]+)", url or "")
    if not found:
        raise ValueError(f"{field}: not a https://github.com/{OWNER}/dp- repository")
    return found[1]


def handle(om, gh, product, create_repo):
    """Open the issue of a decided request and return its link."""
    version = decided_version(om, product["id"], product["entityStatus"])
    extension = version.get("extension") or {}
    target = None
    if product["entityStatus"] == "Archived":
        reference = extension.get("targetProduct") or {}
        if not reference.get("id"):
            raise ValueError("targetProduct: missing")
        target = om.product(reference["id"])
        version = {**version, "extension": {**extension, "targetProduct": target}}
    request = to_request(version)
    if target:
        url = (target.get("extension") or {}).get("repository")
        repo = repository(url, "repository of the target product")
    else:
        url = create_repo(request)
        repo = repository(url, "repository")
        om.set(product["id"], "repository", url)
    link = ensure_issue(gh, repo, request)
    om.set(product["id"], "requestIssue", link)
    return link


def ready(product):
    extension = product.get("extension") or {}
    return chosen(extension, "readyForReview") == "Yes" and not extension.get("requestIssue")


def stale(product, now):
    """Not decided, and unchanged long enough for the workflow to have looked at it."""
    # A new product starts Unprocessed.
    return (product.get("entityStatus") in ("Rejected", "Draft", "Unprocessed")
            and now - product["updatedAt"] / 1000 >= 120)


def sync(om, gh, now, create_repo):
    """Handle every request that is ready and has no issue; return how many failed."""
    failed = 0
    started = time.monotonic()
    for product in om.products():
        if not ready(product):
            continue
        ident, status = product["id"], product.get("entityStatus")
        try:
            if status in ("Approved", "Archived"):
                print(f"request {ident}: issue {handle(om, gh, product, create_repo)}")
            elif stale(product, now.timestamp()):
                # The list may be old by now: resetting a request sent to review would lose its approval.
                fresh = om.product(ident)
                if ready(fresh) and stale(fresh, now.timestamp() + time.monotonic() - started):
                    om.set(ident, "readyForReview", ["No"])
                    print(f"request {ident}: ready reset to No")
        except Exception as error:  # one bad request must not block the others
            failed += 1
            # Other messages could quote the request: only ours and the HTTP status are shown.
            safe = isinstance(error, (ValueError, RuntimeError, urllib.error.HTTPError))
            print(f"request {ident}: failed: {error if safe else type(error).__name__}")
    return failed


def create_repo(request):
    raise ValueError("new product: creating its repository is not supported yet")


def main():
    try:
        return 1 if sync(OpenMetadata(), gh, datetime.now(timezone.utc), create_repo) else 0
    except OSError as error:
        print(f"OpenMetadata is unavailable: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
