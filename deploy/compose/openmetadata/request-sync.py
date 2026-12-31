"""Create the GitHub project of each approved data request, and open its issue. Safe to re-run."""
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "http://127.0.0.1:8585/api/v1"
OWNER = "issacamara"
OFFICE = "DataGovernanceOffice"
BOT = "request-sync"
LABEL = "data-request"
KIT = f"{OWNER}/data-product-kit"
# The commit of the kit that generates projects. It must have the request_file question.
KIT_REF = "d44cdbdbf25944eeef9a0a4904fbbe03aa3da725"
COPIER = "copier@9.19.1"
# The test definitions of OpenMetadata 2.1.1; the same list is in request-workflow.json.
TEST_TYPES = tuple("""
    tableColumnCountToBeBetween tableColumnCountToEqual tableColumnNameToExist tableColumnToMatchSet tableCustomSQLQuery
    tableDiff tableRowCountToBeBetween tableRowCountToEqual tableRowInsertedCountToBeBetween
    columnValueMaxToBeBetween columnValueMeanToBeBetween columnValueMedianToBeBetween columnValueMinToBeBetween
    columnValueStdDevToBeBetween columnValueLengthsToBeBetween columnValuesMissingCount columnValuesSumToBeBetween
    columnValuesToBeAtExpectedLocation columnValuesToBeBetween columnValuesToBeInSet columnValuesToBeNotInSet
    columnValuesToBeNotNull columnValuesToBeUnique columnValuesToMatchRegex columnValuesToNotMatchRegex
""".split())
# What people may type instead; request-workflow.json lists these too.
SHORT_NAMES = {
    "uniqueness": "columnValuesToBeUnique", "not null": "columnValuesToBeNotNull",
    "range": "columnValuesToBeBetween", "allowed values": "columnValuesToBeInSet",
    "row count": "tableRowCountToBeBetween", "custom": "tableCustomSQLQuery",
}
# Copier and the kit's own tools run next to the GitHub key: no package published after this date.
PACKAGES_BEFORE = "2026-12-13T00:00:00Z"
IDENTIFIER = r"[a-z][a-z0-9_]{0,39}"
GROUP = r"[A-Za-z][A-Za-z0-9_.-]*"


class NotDecided(ValueError):
    """The request's final status was not set by the office."""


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


class CommandFailed(RuntimeError):
    def __init__(self, message, status=None, errors=""):
        super().__init__(message)
        self.status = status
        self.errors = errors  # may quote the request: never print it


def run(args, stdin=None, cwd=None, timeout=60, **variables):
    """Run a command that sees none of our keys, only PATH, HOME and the given variables."""
    name = " ".join(args[:3])
    process = subprocess.Popen(args, cwd=cwd, stdin=None if stdin is None else subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", start_new_session=True,
                               env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **variables})
    try:
        output, errors = process.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        # Its own children too: they may hold the key.
        os.killpg(process.pid, signal.SIGKILL)
        _, errors = process.communicate()
        raise CommandFailed(f"{name} timed out", errors=errors) from None
    if process.returncode:
        # Its output is not repeated: it could quote the request.
        found = re.search(r"\(HTTP (\d{3})\)\s*$", errors)
        status = f", HTTP {found[1]}" if found else ""
        raise CommandFailed(f"{name} failed (exit {process.returncode}{status})", found and int(found[1]), errors)
    return output


def gh(args, stdin=None):
    return run(["gh", *args], stdin, GH_TOKEN=os.environ["GH_TOKEN"])


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: missing")
    return value


def matching(value, pattern, field):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{field}: not allowed")
    return value


def identifier(value, field):
    if "todo" in matching(value, IDENTIFIER, field):
        raise ValueError(f"{field}: contains todo, which marks unfinished work in a project")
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


def optional(value):
    """A cell that may be left empty; blank counts as empty."""
    return value if isinstance(value, str) and value.strip() else ""


def quality_metric(number, row, tables):
    typed = row.get("Test type")
    kind = matching(SHORT_NAMES.get(typed, typed), "|".join(TEST_TYPES), "qualityMetrics, Test type")
    column = optional(row.get("Column"))
    allowed = [c["name"] for c in tables[row["Table"]]["columns"]] if kind.startswith("column") else [""]
    if column not in allowed:
        raise ValueError("qualityMetrics, Column: a column test needs a column of its table, a table test none")
    return {"number": number, "table": row["Table"], "column": column, "testType": kind,
            "parameters": optional(row.get("Parameters")),
            "description": text(row.get("Description"), "qualityMetrics, Description")}


def to_request(product):
    """The design's request.json, from a data product in the version the office decided on."""
    extension = product.get("extension") or {}
    status = product.get("entityStatus")
    if status not in ("Approved", "Archived"):
        raise ValueError("entityStatus: not decided")
    name = identifier(product.get("name"), "name")
    domain = matching(next((d.get("name") for d in product.get("domains") or []), None), IDENTIFIER, "domain")
    if len(domain) + len(name) > 59:  # the kit's bucket, dp-<domain>-<name>, allows 63
        raise ValueError("domain and name: longer than 59 characters together")
    owners = [text(owner.get("name"), "owners") for owner in product.get("owners") or []]
    if not owners:
        raise ValueError("owners: missing")
    frequency = matching(chosen(extension, "refreshFrequency"), "Daily|Weekly|Monthly", "refreshFrequency")

    tables = {}
    for row in rows(extension, "goldTables"):
        table = identifier(row.get("Table"), "goldTables, Table")
        if table in tables:
            raise ValueError("goldTables: a table is listed twice")
        tables[table] = {"name": table, "oneRowPer": text(row.get("One row per"), "goldTables, One row per"),
                         "columns": []}
    columns = rows(extension, "goldColumns")
    metrics = rows(extension, "qualityMetrics")
    for field, listed in (("goldColumns", columns), ("qualityMetrics", metrics)):
        if {matching(row.get("Table"), IDENTIFIER, f"{field}, Table") for row in listed} != set(tables):
            raise ValueError(f"{field}: tables differ from goldTables")
    if len({(row["Table"], row.get("Column")) for row in columns}) != len(columns):
        raise ValueError("goldColumns: a column is listed twice in one table")
    for row in columns:
        classification = matching(row.get("Classification"), "Public|Internal|Confidential|PII|Restricted", "goldColumns, classification")
        tables[row["Table"]]["columns"].append({
            "name": identifier(row.get("Column"), "goldColumns, Column"),
            "meaning": text(row.get("Meaning or calculation"), "goldColumns, Meaning or calculation"),
            "classification": classification.lower()})

    request = {
        "formatVersion": 2,
        "requestId": product["id"],
        "decision": "new" if status == "Approved" else "existing",
        "name": name,
        "domain": domain,
        "owners": owners,
        "decisionSupported": text(extension.get("decisionSupported"), "decisionSupported"),
        "consumers": text(extension.get("consumers"), "consumers"),
        "refreshFrequency": frequency.lower(),
        "goldTables": list(tables.values()),
        "qualityMetrics": [quality_metric(number, row, tables) for number, row in enumerate(metrics, 1)],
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
            f"{'.'.join(filter(None, (metric['table'], metric['column'])))}: {metric['description']}\n"
            f"Test type: {metric['testType']}\nParameters: {metric['parameters']}",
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
        raise NotDecided("not decided by the Data Governance Office")
    return decided


def repository(url, field):
    """owner/name of a product's repo. Owners can edit the field and the key reaches every repo."""
    found = re.fullmatch(rf"https://github\.com/({re.escape(OWNER)}/dp-[A-Za-z0-9_-]+)", url or "")
    if not found:
        raise ValueError(f"{field}: not a https://github.com/{OWNER}/dp- repository")
    return found[1]


def kit_error(request_id):
    """The file that holds why the kit refused a request."""
    return Path(os.environ["HOME"], f"kit-error-{request_id}.txt")


def handle(om, gh, product, create_repo):
    """Open the issue of a decided request and return its link."""
    try:
        version = decided_version(om, product["id"], product["entityStatus"])
    except NotDecided:
        # Reported once: an owner can set ready on a decided product, and must not make every run fail.
        om.set(product["id"], "readyForReview", ["No"])
        raise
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
    kit_error(product["id"]).unlink(missing_ok=True)  # of an earlier run; it can quote the request
    om.set(product["id"], "requestIssue", link)
    return link


def ready(product):
    return chosen(product.get("extension") or {}, "readyForReview") == "Yes"


def issue(product):
    return (product.get("extension") or {}).get("requestIssue")


def issue_writer(om, product):
    """Who set the request's current issue link."""
    writer = None
    for version in om.versions(product["id"]):
        if issue(version) != issue(product):
            break
        writer = version.get("updatedBy")
    return writer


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
            if issue(product):
                # OpenMetadata has no right for one custom field, so an owner can fill in this one.
                if issue_writer(om, product) != BOT:
                    print(f"request {ident}: skipped: its Request issue was not set by this script, empty it to go on")
            elif status in ("Approved", "Archived"):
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


def first_commit(gh, repo):
    """Message of the repo's oldest commit, or None if the repo is missing or empty."""
    # Any other error stops here: an unreachable repo must not pass for a missing one.
    for path, absent in ((f"repos/{repo}", 404), (f"repos/{repo}/commits?per_page=100", 409)):
        try:
            answer = gh(["api", "--paginate", "--slurp", path])
        except CommandFailed as error:
            if error.status != absent:
                raise
            return None
    return json.loads(answer)[-1][-1]["commit"]["message"]


def git_setting(name, value):
    """A git setting for one command, so that nothing is written to a file."""
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": name, "GIT_CONFIG_VALUE_0": value}


def create_repo(gh, run, request, workdir):
    """The new product's repo, generated and pushed unless an earlier run did it. Returns its link."""
    repo = f"{OWNER}/dp-{request['domain']}-{request['name']}"
    link = f"https://github.com/{repo}"
    first = first_commit(gh, repo)
    if first is not None:
        if request["requestId"] not in first.split():
            raise ValueError("repository: name conflict, it exists and was not created for this request")
        return link

    kit, project, data = workdir / "kit.git", workdir / "project", workdir / "request.json"
    copier_home, cache = workdir / "home", os.environ["HOME"]
    copier_home.mkdir()
    data.write_text(json.dumps(request, indent=2, ensure_ascii=False), encoding="utf-8")
    # Bare, so that every branch comes along: KIT_REF may be on any of them.
    gh(["repo", "clone", KIT, str(kit), "--", "--bare"])
    answers = {"domain": request["domain"], "product": request["name"], "consumer_group": request["accessGroup"],
               "github_owner": OWNER, "request_file": data, "create_github_repo": "false"}
    kit_url = f"https://github.com/{KIT}.git"
    # Copier runs without the GitHub key. It gets the kit's real address, which the project records for
    # `copier update`, and git reads the local copy instead. Its HOME is thrown away, so that no setting it leaves
    # there reaches the commands with the key; only uv's downloads are kept.
    try:
        run(["uvx", "--python", "3.12", COPIER, "copy", "--quiet", "--defaults", "--trust", "--vcs-ref", KIT_REF,
             *(part for name, value in answers.items() for part in ("--data", f"{name}={value}")),
             kit_url, str(project)],
            timeout=300, HOME=str(copier_home), UV_CACHE_DIR=f"{cache}/.cache/uv",
            UV_PYTHON_INSTALL_DIR=f"{cache}/.local/share/uv/python", UV_EXCLUDE_NEWER=PACKAGES_BEFORE,
            **git_setting(f"url.{kit}.insteadOf", kit_url))
    except CommandFailed as error:
        # Its message can quote the request, so it goes to a file that only root and this service can read, not to the log.
        details = kit_error(request["requestId"])
        details.write_text(error.errors, encoding="utf-8")
        raise CommandFailed(f"the kit refused the request or could not run ({error}); root can read why in {details}"
                            ) from None
    # A kit without the request_file question ignores the request and generates its sample.
    if not (project / f"requests/{request['requestId']}.json").is_file():
        raise RuntimeError("the kit did not use the request: KIT_REF must be a version with the request_file question")

    key = {"GH_TOKEN": os.environ["GH_TOKEN"]}
    person = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
              for field, value in (("NAME", "data-requests"), ("EMAIL", "data-requests@example.org"))}
    run(["bash", "deploy/scripts/create_github_repo.sh"], cwd=project, **key, **person)
    # Without [skip ci], the push would deploy an unfinished project.
    run(["git", "commit", "--amend", "--quiet", "--message",
         f"chore: create the project of data request {request['requestId']} [skip ci]"], cwd=project, **person)
    # Never forced: GitHub refuses the push if the repo got other commits meanwhile.
    run(["git", "push", "--quiet", f"{link}.git", "main"], cwd=project,
        **key, **git_setting("credential.https://github.com.helper", "!gh auth git-credential"))
    return link


def new_repo(request):
    with tempfile.TemporaryDirectory() as workdir:
        return create_repo(gh, run, request, Path(workdir))


def main():
    try:
        return 1 if sync(OpenMetadata(), gh, datetime.now(timezone.utc), new_repo) else 0
    except OSError as error:
        print(f"OpenMetadata is unavailable: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
