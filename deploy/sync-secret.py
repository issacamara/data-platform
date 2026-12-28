"""Keep keys of a Secret Manager JSON secret at the values the platform runs with; other keys stay.

Usage: sync-secret.py PROJECT SECRET, with a JSON object of the wanted keys on stdin. Adds a version only on a change.
"""
import json
import subprocess
import sys


def gcloud(project, *args, **options):
    return subprocess.run(["gcloud", "secrets", "versions", *args, f"--project={project}", "--quiet"],
                          capture_output=True, text=True, **options)


def main():
    project, secret = sys.argv[1:]
    wanted = json.load(sys.stdin)
    latest = gcloud(project, "access", "latest", f"--secret={secret}")
    # A secret without a version is NOT_FOUND. Any other failure must not end in overwriting the other keys.
    if latest.returncode and "NOT_FOUND" not in latest.stderr:
        sys.exit(f"cannot read {secret}: {latest.stderr.strip()}")
    current = {} if latest.returncode else json.loads(latest.stdout)
    if {**current, **wanted} == current:
        print(f"{secret} is up to date")
        return
    added = gcloud(project, "add", secret, "--data-file=-", input=json.dumps({**current, **wanted}))
    if added.returncode:
        sys.exit(f"cannot add a version to {secret}: {added.stderr.strip()}")
    print(f"Added a version of {secret}")


if __name__ == "__main__":
    main()
