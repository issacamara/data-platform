"""Identify pinned Ranger installer errors without copying their arguments to logs."""

import ast
import re
import sys
from pathlib import Path


def error_messages(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if not isinstance(node.func, ast.Name) or node.func.id != "log":
            continue
        fragments = [
            item.value.strip()
            for item in ast.walk(node.args[0])
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        ]
        if not any("[E]" in fragment for fragment in fragments):
            continue
        # The longest literal identifies the message even when it includes a
        # runtime value such as a database name, account, or patch identifier.
        fragment = max(fragments, key=len)
        if len(fragment) >= 8:
            yield fragment, f"{path.name}:{node.lineno}"


errors = [
    entry
    for filename in ("db_setup.py", "dba_script.py")
    for entry in error_messages(Path(filename))
]
reported = set()
for line in sys.stdin:
    for fragment, location in errors:
        if fragment in line and location not in reported:
            print(f"Ranger database diagnostic {location}", flush=True)
            reported.add(location)
    # Installer [E] lines name properties and paths; skip any that mention a password.
    if "[E]" in line and "password" not in line.lower():
        print("Ranger installer error: " + line.split("[E]", 1)[1].strip()[:160], flush=True)
    # Forward fixed diagnostic tokens only.
    for match in re.finditer(
        r"Ranger installer exit=[0-9]+ line=[0-9]+|"
        r"validatePassword\(\)\. (?:admin|rangertagsync|rangerusersync|keyadmin) password change failed|"
        r"UnknownHostException|Connection refused|password authentication failed|"
        r"no pg_hba.conf entry|No space left on device|permission denied|"
        r"being executed by host|schema setup failed|OutOfMemoryError",
        line, re.IGNORECASE,
    ):
        print(match.group(), flush=True)
