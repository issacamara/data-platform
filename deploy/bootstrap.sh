#!/usr/bin/env bash
set -euo pipefail

operation=${1:-install}
case "$operation" in
  install) ;;
  stop) shift; : "${1:?specify at least one host to stop}" ;;
  *) printf 'Unknown bootstrap operation: %s\n' "$operation" >&2; exit 2 ;;
esac

: "${RUNNER_TEMP:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_RUN_ATTEMPT:?}"
: "${TF_STATE_BUCKET:?}" "${TF_VAR_project:?}" "${TF_VAR_zone:?}" "${SSH_PRIVATE_KEY:?}"
if [[ ${INSTALL_CORE:-false} == true ]]; then
  : "${KAFKA_CLUSTER_ID:?}" "${DEMO_DATABASE_PASSWORDS:?}"
fi
if [[ ${INSTALL_ANALYTICS:-false} == true || ${INSTALL_AIRFLOW:-false} == true ]]; then
  : "${DEMO_DATABASE_PASSWORDS:?}"
fi
if [[ ${INSTALL_ACCESS:-false} == true ]]; then
  : "${DEMO_DATABASE_PASSWORDS:?}" "${DEMO_ACCESS_PASSWORDS:?}"
fi
if [[ ${INSTALL_NIFI:-false} == true ]]; then
  : "${DEMO_NIFI_SECRETS:?}"
fi
if [[ ${INSTALL_ATLAS:-false} == true ]]; then
  : "${DEMO_ATLAS_SECRETS:?}"
fi
if [[ ${INSTALL_OPENMETADATA:-false} == true ]]; then
  : "${DEMO_DATABASE_PASSWORDS:?}"
fi
umask 077
ssh_dir=$(mktemp -d "$RUNNER_TEMP/demo-ssh.XXXXXX")
rule="dp-runner-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
rule_created=false
cleanup() {
  local status=$?
  if [[ "$rule_created" == true ]] && ! gcloud compute firewall-rules delete "$rule" --project="$TF_VAR_project" --quiet; then
    printf 'Could not delete temporary firewall rule %s\n' "$rule" >&2
    status=1
  fi
  rm -rf -- "$ssh_dir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf '%s\n' "$SSH_PRIVATE_KEY" > "$ssh_dir/key"
unset SSH_PRIVATE_KEY
ssh-keygen -y -f "$ssh_dir/key" >/dev/null

terraform -chdir=infra/gcp init -input=false -lockfile=readonly -backend-config="bucket=$TF_STATE_BUCKET"
jump=$(gcloud compute instances describe dp-airflow --project="$TF_VAR_project" \
  --zone="$TF_VAR_zone" --format='get(networkInterfaces[0].accessConfigs[0].natIP)' --quiet)
python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$jump"
export ANSIBLE_INVENTORY="$ssh_dir/inventory.ini"
terraform -chdir=infra/gcp output -json private_ips |
  jq -er --arg jump "$jump" '
    if has("airflow") and length > 1 then
      "[platform]", (to_entries[] | "\(.key) ansible_host=\(if .key == "airflow" then $jump else .value end)")
    else
      error("missing demo hosts in Terraform output")
    end
  ' > "$ANSIBLE_INVENTORY"

# The deployed object store VM decides which S3 host the lakehouse configs point at.
DP_STORAGE=$(terraform -chdir=infra/gcp output -json private_ips | jq -r 'if has("seaweedfs") then "seaweedfs" else "ozone" end')
export DP_STORAGE
for store in ozone seaweedfs; do
  flag=INSTALL_${store^^}
  if [[ ${!flag:-false} == true && $store != "$DP_STORAGE" ]]; then
    printf 'Cannot install %s: this deployment uses %s (set the Terraform storage variable)\n' "$store" "$DP_STORAGE" >&2
    exit 1
  fi
done
if [[ ${INSTALL_OPENMETADATA:-false} == true ]] &&
  ! terraform -chdir=infra/gcp output -json private_ips | jq -e 'has("openmetadata")' >/dev/null; then
  printf 'Cannot install OpenMetadata: set the Terraform enable_openmetadata variable and deploy first\n' >&2
  exit 1
fi

cat > "$ssh_dir/config" <<EOF
Host 10.42.0.*
  ProxyJump $jump
Host *
  User deploy
  IdentityFile "$ssh_dir/key"
  UserKnownHostsFile "$ssh_dir/known_hosts"
  IdentitiesOnly yes
  StrictHostKeyChecking accept-new
EOF
# A booting VM can answer SSH slowly; the 10s default fails whole runs.
export ANSIBLE_TIMEOUT=60 ANSIBLE_SSH_RETRIES=3
export ANSIBLE_SSH_ARGS="-F \"$ssh_dir/config\" -o ControlMaster=auto -o ControlPersist=60s"

runner_ip=$(curl -4fsS --max-time 15 https://api.ipify.org)
python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$runner_ip"
gcloud compute firewall-rules create "$rule" --project="$TF_VAR_project" \
  --network=dp-demo --direction=INGRESS --allow=tcp:22 \
  --source-ranges="$runner_ip/32" --target-tags=dp-airflow --quiet
rule_created=true

if [[ "$operation" == stop ]]; then
  for role in "$@"; do
    ansible-playbook deploy/ansible/stop-services.yml --limit="$role"
  done
  exit 0
fi

if [[ ${LIFECYCLE_ACTION:-} == start ]]; then
  ansible platform -m ansible.builtin.wait_for_connection -a timeout=300
else
  ansible-playbook deploy/ansible/bootstrap.yml
fi
if [[ ${INSTALL_CORE:-false} == true ]]; then
  timeout --kill-after=15s 15m ansible-playbook deploy/ansible/install-core.yml
fi
if [[ ${INSTALL_OZONE:-false} == true ]]; then
  timeout --kill-after=15s 12m ansible-playbook deploy/ansible/install-ozone.yml
fi
if [[ ${INSTALL_SEAWEEDFS:-false} == true ]]; then
  timeout --kill-after=15s 12m ansible-playbook deploy/ansible/install-seaweedfs.yml
fi
if [[ ${INSTALL_ANALYTICS:-false} == true ]]; then
  timeout --kill-after=15s 25m ansible-playbook deploy/ansible/install-analytics.yml
fi
if [[ ${INSTALL_ACCESS:-false} == true ]]; then
  timeout --kill-after=15s 20m ansible-playbook deploy/ansible/install-access.yml
fi
if [[ ${INSTALL_NIFI:-false} == true ]]; then
  timeout --kill-after=15s 15m ansible-playbook deploy/ansible/install-nifi.yml
fi
if [[ ${INSTALL_ATLAS:-false} == true ]]; then
  timeout --kill-after=15s 75m ansible-playbook deploy/ansible/install-atlas.yml
fi
if [[ ${INSTALL_AIRFLOW:-false} == true ]]; then
  timeout --kill-after=15s 30m ansible-playbook deploy/ansible/install-airflow.yml
fi
if [[ ${INSTALL_OPENMETADATA:-false} == true ]]; then
  timeout --kill-after=15s 30m ansible-playbook deploy/ansible/install-openmetadata.yml
fi
