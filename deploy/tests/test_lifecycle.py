"""Exercise the real lifecycle entry point with simulated GCE, Terraform and Ansible."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUEST_KEY = "owner-wide-key"
STORAGE_KEY = "made-up-storage-key"
# Every simulated command first reports whether the request script's GitHub key or the storage key reached it.
SPY = f"""if [[ "$(env) $*" == *{REQUEST_KEY}* ]]; then echo "${{0##*/}} $*" >> "$SEEN"; fi
if [[ "$(env) $*" == *{STORAGE_KEY}* ]]; then echo "${{0##*/}} $*" >> "$SEEN_STORAGE"; fi
echo "${{0##*/}}" >> "$CALLED"
"""
ROLES = "postgres ozone hive spark ranger trino nifi openmetadata airflow".split()
GCLOUD = f"""#!/bin/bash
set -eu
if [[ $1 = auth ]]; then echo token; exit; fi
if [[ $1 = secrets ]]; then
  if [[ $* = *--secret=DEMO_OZONE_SECRETS* ]]; then echo {STORAGE_KEY}; exit; fi
  # sync-secret.py: the demo logins the deploy keeps in Secret Manager.
  if [[ $* = *DEMO_ACCESS_PASSWORDS* || $* = *DEMO_NIFI_SECRETS* ]]; then
    if [[ $3 = add ]]; then cat >/dev/null; else echo '{{}}'; fi
    exit
  fi
  [[ $* = *--secret=DEMO_REQUEST_GITHUB_TOKEN* ]]
  if grep -q ERROR "$REQUEST_KEY_FILE"; then cat "$REQUEST_KEY_FILE" >&2; exit 1; fi
  cat "$REQUEST_KEY_FILE"
  exit
fi
if [[ $2 = firewall-rules ]]; then
  [[ $3 = create || $3 = delete ]]
  exit
fi
if [[ $2 = snapshots ]]; then
  case "$3" in
    create)
      [[ " $* " = *" --storage-location=$TF_VAR_region "* ]] || exit 9
      echo "snapshot $4" >> "$TRACE"
      echo "$4 ${{SNAP_STATUS}} ${{4##*-}}" >> "$SNAPSHOTS" ;;
    list) cat "$SNAPSHOTS" ;;
    delete)
      shift 3
      while [[ ${{1:-}} = dp-* ]]; do
        echo "snapshot-delete $1" >> "$TRACE"
        grep -v "^$1 " "$SNAPSHOTS" > "$SNAPSHOTS.new" || true
        mv "$SNAPSHOTS.new" "$SNAPSHOTS"
        shift
      done ;;
    *) exit 9 ;;
  esac
  exit
fi
case "$3" in
  list) [[ ${{LEGACY:-no}} = yes ]] || echo dp-openmetadata ;;
  describe)
    if [[ $* = *accessConfigs* ]]; then
      echo 192.0.2.10
    elif grep -qx "${{4#dp-}}" "$ABSENT"; then
      echo "ERROR: The resource 'projects/test/zones/test/instances/$4' was not found" >&2
      exit 1
    elif [[ $RUNNING = all || " $RUNNING " = *" ${{4#dp-}} "* ]]; then
      echo RUNNING
    else
      echo TERMINATED
    fi ;;
  start|stop)
    operation=$3
    shift 3
    vms=()
    while [[ ${{1:-}} = dp-* ]]; do
      vms+=("$1")
      shift
    done
    echo "$operation ${{vms[*]}}" >> "$TRACE" ;;
  *) exit 9 ;;
esac
"""
# Applying vms_present=false deletes every VM, true recreates them.
TERRAFORM = """#!/bin/bash
set -eu
case "$2" in
  init|output|validate) ;;
  plan)
    out=
    vars=
    for arg in "$@"; do
      case "$arg" in
        -out=*) out=${arg#-out=} ;;
        -var=*) vars="$vars ${arg#-var=}" ;;
      esac
    done
    echo "$vars" > "$out" ;;
  apply)
    vars=$(cat "${@: -1}")
    echo "terraform apply$vars" >> "$TRACE"
    case "$vars" in
      *vms_present=false*) printf '%s\\n' postgres ozone hive spark ranger trino nifi openmetadata airflow > "$ABSENT" ;;
      *) : > "$ABSENT" ;;
    esac ;;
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
  deploy/ansible/bootstrap.yml) ;;
  *) exit 9 ;;
esac
"""


class TestLifecycle(unittest.TestCase):
    def run_action(self, action, running="", fail="", legacy=False, absent=False, seed=(),
                   partial=(), snap_status="READY", ok=None, fresh=False, om_only=False, request_key=REQUEST_KEY):
        roles = [r for r in ROLES if not (legacy and r == "openmetadata")]
        with tempfile.TemporaryDirectory() as tmp:
            stubs = {
                "gcloud": GCLOUD,
                "ansible-playbook": ANSIBLE_PLAYBOOK,
                "ansible": '#!/bin/bash\necho "wait-for-ssh $1" >> "$TRACE"\n',
                "terraform": TERRAFORM,
                "jq": "#!/bin/bash\nprintf '[platform]\\nairflow\\n'\n",
                "ssh-keygen": "#!/bin/bash\nexit 0\n",
                "curl": "#!/bin/bash\necho 192.0.2.20\n",
                "sleep": "#!/bin/bash\nexit 0\n",
                "docker": "#!/bin/bash\nexit 0\n",
                "timeout": '#!/bin/bash\necho "${4##*/}" >> "$TRACE"\n',
            }
            for name, body in stubs.items():
                path = Path(tmp, name)
                shebang, rest = body.split("\n", 1)
                path.write_text(f"{shebang}\n{SPY}{rest}")
                path.chmod(0o755)
            trace = Path(tmp, "trace")
            trace.touch()
            seen, called = Path(tmp, "seen"), Path(tmp, "called")
            seen.touch()
            seen_storage = Path(tmp, "seen-storage")
            seen_storage.touch()
            called.touch()
            Path(tmp, "request-key").write_text(request_key + "\n")
            gone = roles if absent is True else absent or ()
            Path(tmp, "absent").write_text("".join(f"{r}\n" for r in gone))
            # A seeded set holds a boot and data snapshot per role; a partial one only the boot snapshots.
            lines = [f"dp-{r}-{k}-{s} READY {s}" for s in seed for r in roles for k in ("boot", "data")]
            lines += [f"dp-{r}-boot-{s} READY {s}" for s in partial for r in roles]
            Path(tmp, "snapshots").write_text("".join(f"{line}\n" for line in lines))
            env = dict.fromkeys(
                "TF_STATE_BUCKET TF_VAR_project TF_VAR_zone TF_VAR_region TF_VAR_image SSH_PRIVATE_KEY "
                "LIFECYCLE_CREDENTIALS BOOTSTRAP_CREDENTIALS PROVISION_CREDENTIALS "
                "DEMO_DATABASE_PASSWORDS DEMO_ACCESS_PASSWORDS DEMO_NIFI_SECRETS DEMO_CATALOG_SECRETS "
                "GITHUB_RUN_ID GITHUB_RUN_ATTEMPT".split(),
                "test",
            )
            env.update(PATH=tmp + ":" + os.environ["PATH"], RUNNER_TEMP=tmp, TRACE=str(trace),
                       SEEN=str(seen), SEEN_STORAGE=str(seen_storage), CALLED=str(called), REQUEST_KEY_FILE=str(Path(tmp, "request-key")),
                       RUNNING=running, FAIL_STAGE=fail, LEGACY="yes" if legacy else "no",
                       ABSENT=str(Path(tmp, "absent")), SNAPSHOTS=str(Path(tmp, "snapshots")),
                       SNAP_STATUS=snap_status, FRESH=str(fresh).lower(),
                       OPENMETADATA_ONLY=str(om_only).lower())
            result = subprocess.run(["/bin/bash", "deploy/lifecycle.sh", action], cwd=ROOT, env=env)
            self.assertEqual(result.returncode == 0, ok if ok is not None else not fail)
            self.saw_key, self.called = seen.read_text().splitlines(), set(called.read_text().split())
            self.saw_storage_key = seen_storage.read_text().splitlines()
            return trace.read_text().splitlines()

    def test_cold_start(self):
        steps = self.run_action("start")
        self.assertEqual(steps[:2], ["start dp-airflow", "wait-for-ssh airflow"])
        self.assertEqual([s for s in steps if s.startswith("start-services ")], [
            "start-services postgres", "start-services ozone", "start-services hive",
            "start-services spark", "start-services ranger", "start-services trino",
            "start-services nifi", "start-services openmetadata",
            "start-services airflow",
        ])
        self.assertLess(steps.index("start-services trino"), steps.index("start dp-openmetadata"))
        self.assertEqual(steps[-1], "start-services airflow")
        self.assertEqual(steps.count("start dp-airflow"), 1)
        self.assertIn("start dp-postgres", steps)
        self.assertFalse([s for s in steps if s.startswith("terraform")])

    def test_failed_foundation(self):
        steps = self.run_action("start", fail="postgres")
        self.assertEqual(steps[-1], "start-services postgres")
        self.assertNotIn("start dp-ozone", steps)

    def test_partial_retry(self):
        steps = self.run_action("start", running="airflow postgres ozone")
        self.assertEqual(next(s for s in steps if s.startswith("start ")), "start dp-hive")
        self.assertIn("start-services postgres", steps)

    def test_repeat_start_on_running_vms(self):
        steps = self.run_action("start", running="all")
        self.assertEqual(steps, [
            step for step in self.run_action("start") if not step.startswith("start dp-")
        ])

    def test_legacy_start_without_openmetadata(self):
        steps = self.run_action("start", legacy=True)
        self.assertNotIn("start dp-openmetadata", steps)
        self.assertNotIn("start-services openmetadata", steps)
        self.assertEqual(steps[-1], "start-services airflow")

    def test_start_restores_deleted_vms_from_the_newest_complete_set(self):
        steps = self.run_action("start", absent=True, seed=("20260101t000000", "20260102t000000"),
                                partial=("20260103t000000",))
        restore = "terraform apply vms_present=true snapshot_stamp=20260102t000000"
        self.assertIn(restore, steps)
        self.assertLess(steps.index(restore), steps.index("wait-for-ssh airflow"))
        self.assertFalse([s for s in steps if s.startswith("start dp-")])
        self.assertEqual(len([s for s in steps if s.startswith("start-services ")]), 9)
        self.assertEqual(steps[-1], "start-services airflow")

    def test_start_without_a_snapshot_set(self):
        steps = self.run_action("start", absent=True, partial=("20260103t000000",), ok=False)
        self.assertEqual(steps, [])

    def test_legacy_restore_uses_the_eight_role_set(self):
        steps = self.run_action("start", legacy=True, absent=True, seed=("20260101t000000",))
        self.assertIn("terraform apply vms_present=true snapshot_stamp=20260101t000000", steps)
        self.assertNotIn("start-services openmetadata", steps)

    def test_stop_order(self):
        steps = self.run_action("stop", running="all")
        self.assertEqual([s for s in steps if s.startswith("stop-services ")], [
            f"stop-services {role}" for role in "airflow openmetadata nifi trino ranger spark hive ozone postgres".split()
        ])
        self.assertLess(steps.index("stop dp-openmetadata"), steps.index("stop dp-postgres"))
        first_snapshot = min(i for i, s in enumerate(steps) if s.startswith("snapshot dp-"))
        self.assertLess(steps.index("stop dp-airflow"), first_snapshot)

    def test_stop_snapshots_boot_and_data_disks_before_deleting(self):
        steps = self.run_action("stop", running="all")
        snapshots = [s for s in steps if s.startswith("snapshot dp-")]
        self.assertEqual(len(snapshots), 18)
        for role in ROLES:
            for kind in ("boot", "data"):
                self.assertTrue([s for s in snapshots if s.startswith(f"snapshot dp-{role}-{kind}-")])
        delete = next(i for i, s in enumerate(steps) if s.startswith("terraform apply"))
        self.assertEqual(steps[delete].split()[2:], ["vms_present=false", "snapshot_stamp="])
        self.assertTrue(all(steps.index(s) < delete for s in snapshots))

    def test_stop_keeps_the_vms_until_snapshots_are_ready(self):
        steps = self.run_action("stop", running="all", snap_status="UPLOADING", ok=False)
        self.assertEqual(len([s for s in steps if s.startswith("snapshot dp-")]), 18)
        self.assertFalse([s for s in steps if s.startswith("terraform")])

    def test_stop_prunes_to_two_complete_sets(self):
        old = ("20250101t000000", "20250102t000000", "20250103t000000")
        steps = self.run_action("stop", running="all", seed=old, partial=("20250104t000000",))
        deleted = {s for s in steps if s.startswith("snapshot-delete ")}
        self.assertEqual(len(deleted), 18 * 2 + 9)
        self.assertIn("snapshot-delete dp-postgres-boot-20250101t000000", deleted)
        self.assertIn("snapshot-delete dp-postgres-boot-20250104t000000", deleted)
        self.assertNotIn("snapshot-delete dp-postgres-boot-20250103t000000", deleted)

    def test_stop_snapshots_a_stack_that_is_only_powered_off(self):
        steps = self.run_action("stop")
        self.assertEqual(len([s for s in steps if s.startswith("snapshot dp-")]), 18)
        self.assertTrue([s for s in steps if s.startswith("terraform apply vms_present=false")])
        self.assertFalse([s for s in steps if s.startswith(("stop-services", "stop dp-"))])

    def test_stop_when_everything_is_already_deleted(self):
        self.assertEqual(self.run_action("stop", absent=True, seed=("20260101t000000",)), [])

    def test_deploy_refuses_to_replace_snapshotted_vms(self):
        for absent in (True, ("postgres",)):
            self.assertEqual(self.run_action("deploy", absent=absent, seed=("20260101t000000",), ok=False), [])

    def test_deploy_runs_when_no_data_is_at_risk(self):
        for case in ({"absent": True}, {"absent": True, "seed": ("20260101t000000",), "fresh": True},
                     {"running": "all", "seed": ("20260101t000000",)},
                     # Adding a service to a stack whose snapshots predate it.
                     {"running": "all", "absent": ("openmetadata",), "seed": ("20260101t000000",), "legacy": True}):
            with self.subTest(case):
                steps = self.run_action("deploy", **case)
                self.assertEqual(steps[0], "terraform apply")
                self.assertEqual(steps[-1], "install-airflow.yml")

    def test_openmetadata_only(self):
        others = tuple(r for r in ROLES if r not in ("postgres", "openmetadata", "airflow"))
        steps = self.run_action("deploy", absent=True, om_only=True)
        self.assertEqual([s for s in steps if s.startswith("install-")], [
            "install-core.yml", "install-openmetadata.yml", "install-requests.yml"])
        # Stop and start work it out from the VMs, without the input.
        steps = self.run_action("stop", running="all", absent=others)
        self.assertEqual(len([s for s in steps if s.startswith("snapshot dp-")]), 6)
        steps = self.run_action("start", absent=others)
        self.assertEqual([s for s in steps if s.startswith("start-services ")], [
            "start-services postgres", "start-services openmetadata"])

    def test_only_the_request_playbook_gets_the_github_key(self):
        for case in ({}, {"om_only": True}):
            with self.subTest(case):
                steps = self.run_action("deploy", absent=True, **case)
                self.assertIn("install-requests.yml", steps)
                command, = self.saw_key
                self.assertRegex(command, r"^timeout .* ansible-playbook deploy/ansible/install-requests\.yml ")
                self.assertLessEqual({"gcloud", "terraform", "ansible-playbook", "curl", "timeout"}, self.called)
        # Values read there reach every later step of the job.
        for path in [*ROOT.glob(".github/workflows/*.yml"), ROOT / "deploy/lifecycle.sh"]:
            if path.name != "openmetadata-checks.yml":
                self.assertNotIn("DEMO_REQUEST_GITHUB_TOKEN", path.read_text(), path.name)

    def test_only_the_nifi_playbook_gets_the_storage_key(self):
        self.run_action("deploy", absent=True)
        command, = self.saw_storage_key
        self.assertRegex(command, r"^timeout .* ansible-playbook deploy/ansible/install-nifi\.yml ")
        for path in [*ROOT.glob(".github/workflows/*.yml"), ROOT / "deploy/lifecycle.sh"]:
            self.assertNotIn("DEMO_OZONE_SECRETS", path.read_text(), path.name)

    def test_request_key_not_configured(self):
        for error, ok in (("NOT_FOUND", True), ("PERMISSION_DENIED", True), ("UNAVAILABLE", False)):
            with self.subTest(error):
                steps = self.run_action("deploy", absent=True, om_only=True, ok=ok,
                                        request_key=f"ERROR: (gcloud.secrets.versions.access) {error}: no")
                # Without a key the playbook says that it is skipped; an outage must not pass for a missing key.
                self.assertEqual("install-requests.yml" in steps, ok)
                self.assertEqual(self.saw_key, [])

    def test_openmetadata_only_refuses_to_narrow_a_full_stack(self):
        for case in ({"running": "all"}, {"absent": True, "seed": ("20260101t000000",)}):
            with self.subTest(case):
                self.assertEqual(self.run_action("deploy", om_only=True, ok=False, **case), [])

    def test_partial_legacy_stop(self):
        steps = self.run_action("stop", running="ozone", legacy=True)
        self.assertEqual([s for s in steps if not s.startswith(("snapshot", "terraform"))], [
            "start dp-airflow", "stop-services airflow", "stop-services ozone", "stop dp-ozone", "stop dp-airflow",
        ])
        self.assertEqual(len([s for s in steps if s.startswith("snapshot dp-")]), 16)


if __name__ == "__main__":
    unittest.main()
