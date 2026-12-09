"""Exercise the real lifecycle entry point with simulated GCE and Ansible."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GCLOUD = """#!/bin/bash
set -eu
if [[ $2 = firewall-rules ]]; then
  [[ $3 = create || $3 = delete ]]
  exit
fi
case "$3" in
  list) [[ ${LEGACY:-no} = yes ]] || echo dp-catalog ;;
  describe)
    if [[ $* = *accessConfigs* ]]; then
      echo 192.0.2.10
    elif [[ $RUNNING = all || " $RUNNING " = *" ${4#dp-} "* ]]; then
      echo RUNNING
    else
      echo TERMINATED
    fi ;;
  start|stop)
    operation=$3
    shift 3
    vms=()
    while [[ ${1:-} = dp-* ]]; do
      vms+=("$1")
      shift
    done
    echo "$operation ${vms[*]}" >> "$TRACE" ;;
  *) exit 9 ;;
esac
"""
ANSIBLE_PLAYBOOK = """#!/bin/bash
set -eu
hosts=${2#--limit=}
case "$1" in
  deploy/ansible/start-services.yml)
    echo "start-services ${hosts//:/ }" >> "$TRACE"
    [[ ${hosts//:/ } != "$FAIL_STAGE" ]] ;;
  deploy/ansible/stop-services.yml) echo "stop-services $hosts" >> "$TRACE" ;;
  *) exit 9 ;;
esac
"""


class TestLifecycle(unittest.TestCase):
    def run_action(self, action, running="", fail="", legacy=False):
        with tempfile.TemporaryDirectory() as tmp:
            stubs = {
                "gcloud": GCLOUD,
                "ansible-playbook": ANSIBLE_PLAYBOOK,
                "ansible": '#!/bin/bash\necho "wait-for-ssh $1" >> "$TRACE"\n',
                "terraform": '#!/bin/bash\n[[ $2 = init || $2 = output ]]\n',
                "jq": "#!/bin/bash\nprintf '[platform]\\nairflow\\n'\n",
                "ssh-keygen": "#!/bin/bash\nexit 0\n",
                "curl": "#!/bin/bash\necho 192.0.2.20\n",
            }
            for name, body in stubs.items():
                path = Path(tmp, name)
                path.write_text(body)
                path.chmod(0o755)
            trace = Path(tmp, "trace")
            trace.touch()
            env = dict.fromkeys(
                "TF_STATE_BUCKET TF_VAR_project TF_VAR_zone SSH_PRIVATE_KEY "
                "LIFECYCLE_CREDENTIALS BOOTSTRAP_CREDENTIALS GITHUB_RUN_ID GITHUB_RUN_ATTEMPT".split(),
                "test",
            )
            env.update(PATH=tmp + ":" + os.environ["PATH"], RUNNER_TEMP=tmp, TRACE=str(trace),
                       RUNNING=running, FAIL_STAGE=fail, LEGACY="yes" if legacy else "no")
            result = subprocess.run(["/bin/bash", "deploy/lifecycle.sh", action], cwd=ROOT, env=env)
            self.assertEqual(result.returncode == 0, not fail)
            return trace.read_text().splitlines()

    def test_cold_start(self):
        steps = self.run_action("start")
        self.assertEqual(steps[:2], ["start dp-airflow", "wait-for-ssh airflow"])
        self.assertEqual([s for s in steps if s.startswith("start-services ")], [
            "start-services postgres kafka", "start-services ozone", "start-services hive",
            "start-services spark", "start-services ranger", "start-services trino",
            "start-services nifi", "start-services atlas", "start-services catalog",
            "start-services airflow",
        ])
        self.assertLess(steps.index("start-services postgres kafka"), steps.index("start dp-atlas"))
        self.assertLess(steps.index("start-services trino"), steps.index("start dp-catalog"))
        self.assertEqual(steps[-1], "start-services airflow")
        self.assertEqual(steps.count("start dp-airflow"), 1)
        self.assertIn("start dp-postgres dp-kafka", steps)

    def test_failed_foundation(self):
        steps = self.run_action("start", fail="postgres kafka")
        self.assertEqual(steps[-1], "start-services postgres kafka")
        self.assertNotIn("start dp-atlas", steps)

    def test_partial_retry(self):
        steps = self.run_action("start", running="airflow postgres kafka ozone")
        self.assertEqual(next(s for s in steps if s.startswith("start ")), "start dp-hive")
        self.assertIn("start-services postgres kafka", steps)

    def test_repeat_start_on_running_vms(self):
        steps = self.run_action("start", running="all")
        self.assertEqual(steps, [
            step for step in self.run_action("start") if not step.startswith("start dp-")
        ])

    def test_legacy_start_without_catalog(self):
        steps = self.run_action("start", legacy=True)
        self.assertNotIn("start dp-catalog", steps)
        self.assertNotIn("start-services catalog", steps)
        self.assertEqual(steps[-1], "start-services airflow")

    def test_stop_order(self):
        steps = self.run_action("stop", running="all")
        self.assertEqual([s for s in steps if s.startswith("stop-services ")], [
            f"stop-services {role}" for role in "airflow catalog atlas nifi trino ranger spark hive ozone kafka postgres".split()
        ])
        self.assertLess(steps.index("stop dp-atlas"), steps.index("stop dp-kafka"))
        self.assertEqual(steps[-1], "stop dp-airflow")

    def test_partial_legacy_stop(self):
        self.assertEqual(self.run_action("stop", running="kafka", legacy=True), [
            "start dp-airflow", "stop-services airflow", "stop-services kafka", "stop dp-kafka", "stop dp-airflow",
        ])


if __name__ == "__main__":
    unittest.main()
