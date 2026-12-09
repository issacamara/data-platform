"""Run inside the scheduler. Preserve operator-paused DAGs across VM stops."""
import json
import sys
import time
from pathlib import Path

from airflow.utils.session import create_session
from sqlalchemy import text

saved = Path("/opt/airflow/logs/.platform-paused-dags.json")


def set_paused(session, dag_ids, paused):
    if dag_ids:
        session.execute(
            text("UPDATE dag SET is_paused = :paused WHERE dag_id = ANY(:ids)"),
            {"paused": paused, "ids": sorted(dag_ids)},
        )


def pause():
    # Record intent before commit so an interrupted stop can be retried.
    ids = set(json.loads(saved.read_text())) if saved.exists() else set()
    with create_session() as session:
        ids.update(session.execute(text("SELECT dag_id FROM dag WHERE NOT is_paused FOR UPDATE")).scalars())
        pending = saved.with_suffix(".tmp")
        pending.write_text(json.dumps(sorted(ids)))
        pending.replace(saved)
        set_paused(session, ids, True)

    deadline = time.monotonic() + 3900
    while True:
        with create_session() as session:
            count = session.execute(text(
                "SELECT count(*) FROM task_instance WHERE state IN ('queued','running','restarting')"
            )).scalar_one()
        if not count:
            return
        if time.monotonic() >= deadline:
            raise SystemExit(f"Drain timed out with {count} tasks. Dependencies still running.")
        time.sleep(5)


if sys.argv[1] == "pause":
    pause()
elif sys.argv[1] == "resume" and saved.exists():
    with create_session() as session:
        set_paused(session, json.loads(saved.read_text()), False)
    saved.unlink()
    print("Resumed DAGs paused by platform shutdown")
