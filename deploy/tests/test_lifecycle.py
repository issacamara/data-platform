"""Exercise the real lifecycle entry point with simulated GCE and Ansible."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GCLOUD = """#!/bin/bash
set -eu
case "$3" in
  list) [[ ${LEGACY:-no} = yes ]] || echo dp-catalog ;;
  describe)
    if [[ $RUNNING = all || " $RUNNING " = *" ${4#dp-} "* ]]; then
      echo RUNNING
    else
      echo TERMINATED
    fi ;;
  start|stop) echo "$3 $4" >> "$TRACE" ;;
  *) exit 9 ;;
esac
"""
BOOTSTRAP = """#!/bin/bash
set -eu
[[ $1 = deploy/bootstrap.sh ]]
if [[ ${2:-} = stop ]]; then
  shift 2
  echo "stop-services $*" >> "$TRACE"
else
  echo "check $BOOTSTRAP_HOSTS $INSTALL_HOSTS" >> "$TRACE"
  [[ $BOOTSTRAP_HOSTS != "${FAIL_STAGE:-}" ]]
fi
"""


class TestLifecycle(unittest.TestCase):
    def run_action(self, action, running="", fail="", legacy=False):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("gcloud", GCLOUD), ("bash", BOOTSTRAP)):
                path = Path(tmp, name)
                path.write_text(body)
                path.chmod(0o755)
            trace = Path(tmp, "trace")
            trace.touch()
            env = dict.fromkeys(
                "TF_STATE_BUCKET TF_VAR_project TF_VAR_zone SSH_PRIVATE_KEY "
                "LIFECYCLE_CREDENTIALS BOOTSTRAP_CREDENTIALS KAFKA_CLUSTER_ID "
                "DEMO_DATABASE_PASSWORDS DEMO_ACCESS_PASSWORDS DEMO_NIFI_SECRETS DEMO_ATLAS_SECRETS".split(),
                "test",
            )
            env.update(PATH=tmp + ":" + os.environ["PATH"], RUNNER_TEMP=tmp, TRACE=str(trace),
                       RUNNING=running, FAIL_STAGE=fail, LEGACY="yes" if legacy else "no")
            result = subprocess.run(["/bin/bash", "deploy/lifecycle.sh", action], cwd=ROOT, env=env)
            self.assertEqual(result.returncode == 0, not fail)
            return trace.read_text().splitlines()

    def test_cold_start(self):
        steps = self.run_action("start")
        self.assertEqual(steps[:2], ["start dp-airflow", "check airflow airflow"])
        self.assertLess(steps.index("check kafka kafka"), steps.index("start dp-atlas"))
        self.assertLess(steps.index("check trino trino"), steps.index("start dp-catalog"))
        self.assertEqual(steps[-1], "check airflow airflow:spark")
        self.assertEqual(steps.count("start dp-airflow"), 1)
        self.assertEqual(steps.count("start dp-kafka"), 0)  # batched with PostgreSQL

    def test_failed_foundation(self):
        steps = self.run_action("start", fail="postgres:kafka")
        self.assertEqual(steps[-1], "check postgres:kafka postgres:kafka")
        self.assertNotIn("start dp-atlas", steps)

    def test_partial_retry(self):
        steps = self.run_action("start", running="airflow postgres kafka ozone")
        self.assertEqual(next(s for s in steps if s.startswith("start ")), "start dp-hive")
        self.assertIn("check postgres:kafka postgres:kafka", steps)

    def test_stop_order(self):
        steps = self.run_action("stop", running="all")
        self.assertEqual(steps[0], "stop-services airflow catalog atlas nifi trino ranger spark hive ozone kafka postgres")
        self.assertLess(steps.index("stop dp-atlas"), steps.index("stop dp-kafka"))
        self.assertEqual(steps[-1], "stop dp-airflow")

    def test_partial_legacy_stop(self):
        self.assertEqual(self.run_action("stop", running="kafka", legacy=True), [
            "start dp-airflow", "stop-services airflow kafka", "stop dp-kafka", "stop dp-airflow",
        ])


if __name__ == "__main__":
    unittest.main()
