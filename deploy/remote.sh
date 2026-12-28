#!/usr/bin/env bash
set -euo pipefail

operation=${1:-install}
case "$operation" in
  install) ;;
  start|stop|wait-for-ssh) shift; : "${1:?specify at least one host}" ;;
  *) printf 'Unknown remote operation: %s\n' "$operation" >&2; exit 2 ;;
esac

: "${RUNNER_TEMP:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_RUN_ATTEMPT:?}"
: "${TF_STATE_BUCKET:?}" "${TF_VAR_project:?}" "${TF_VAR_zone:?}" "${SSH_PRIVATE_KEY:?}"
if [[ "$operation" == install ]]; then
  if [[ ${INSTALL_CORE:-false} == true ]]; then
    : "${DEMO_DATABASE_PASSWORDS:?}"
  fi
  if [[ ${INSTALL_ANALYTICS:-false} == true || ${INSTALL_AIRFLOW:-false} == true ]]; then
    : "${DEMO_DATABASE_PASSWORDS:?}"
  fi
  if [[ ${INSTALL_ANALYTICS:-false} == true ]]; then
    : "${DEMO_CATALOG_SECRETS:?}"
  fi
  if [[ ${INSTALL_ACCESS:-false} == true ]]; then
    : "${DEMO_DATABASE_PASSWORDS:?}" "${DEMO_ACCESS_PASSWORDS:?}"
  fi
  if [[ ${INSTALL_NIFI:-false} == true ]]; then
    : "${DEMO_NIFI_SECRETS:?}"
  fi
  images=()
  if [[ ${INSTALL_ANALYTICS:-false} == true ]]; then images+=(hive spark); fi
  if [[ ${INSTALL_ACCESS:-false} == true ]]; then images+=(ranger); fi
  if (( ${#images[@]} )); then
    export IMAGE_REGISTRY="${TF_VAR_region:?}-docker.pkg.dev/$TF_VAR_project/platform" IMAGE_REGISTRY_TOKEN
    IMAGE_REGISTRY_TOKEN=$(gcloud auth print-access-token --quiet)
    printf '::add-mask::%s\n' "$IMAGE_REGISTRY_TOKEN"
    bash deploy/build-images.sh --push "${images[@]}"
  fi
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

hosts=$(IFS=:; echo "$*")
case "$operation" in
  start)
    ansible-playbook deploy/ansible/start-services.yml --limit="$hosts"
    exit 0 ;;
  stop)
    for role in "$@"; do
      ansible-playbook deploy/ansible/stop-services.yml --limit="$role"
    done
    exit 0 ;;
  wait-for-ssh)
    ansible "$hosts" -m ansible.builtin.wait_for_connection -a timeout=300
    exit 0 ;;
esac

ansible-playbook deploy/ansible/bootstrap.yml --limit "${BOOTSTRAP_HOSTS:-platform}"
limit=(--limit "${INSTALL_HOSTS:-platform}")
if [[ ${JUMP_ONLY:-false} == true ]]; then
  ansible-playbook deploy/ansible/stop-services.yml --limit airflow
fi
if [[ ${INSTALL_CORE:-false} == true ]]; then
  timeout --kill-after=15s 15m ansible-playbook deploy/ansible/install-core.yml "${limit[@]}"
fi
if [[ ${INSTALL_OZONE:-false} == true ]]; then
  timeout --kill-after=15s 12m ansible-playbook deploy/ansible/install-ozone.yml "${limit[@]}"
fi
if [[ ${INSTALL_ANALYTICS:-false} == true ]]; then
  timeout --kill-after=15s 25m ansible-playbook deploy/ansible/install-analytics.yml "${limit[@]}"
fi
if [[ ${INSTALL_ACCESS:-false} == true ]]; then
  timeout --kill-after=15s 20m ansible-playbook deploy/ansible/install-access.yml "${limit[@]}"
  # Products read the logins from Secret Manager, so it must hold the fixed demo password the platform runs with.
  printf '%s' '{"analyst":"Admin1234567","ranger_admin":"Admin1234567","airflow_admin":"Admin1234567"}' |
    python3 deploy/sync-secret.py "$TF_VAR_project" DEMO_ACCESS_PASSWORDS
fi
if [[ ${INSTALL_NIFI:-false} == true ]]; then
  # Read only here, not with the job's other secrets: no other command needs the storage key.
  ozone_secrets=$(gcloud secrets versions access latest --secret=DEMO_OZONE_SECRETS \
    --project="$TF_VAR_project" --quiet)
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then printf '::add-mask::%s\n' "$line"; fi
  done <<<"$ozone_secrets"
  DEMO_OZONE_SECRETS=$ozone_secrets timeout --kill-after=15s 15m \
    ansible-playbook deploy/ansible/install-nifi.yml "${limit[@]}"
  printf '%s' '{"admin_password":"Admin1234567"}' | python3 deploy/sync-secret.py "$TF_VAR_project" DEMO_NIFI_SECRETS
fi
if [[ ${INSTALL_AIRFLOW:-false} == true ]]; then
  timeout --kill-after=15s 30m ansible-playbook deploy/ansible/install-airflow.yml "${limit[@]}"
fi
if [[ ${INSTALL_OPENMETADATA:-false} == true ]]; then
  STORE_PUBLISHER_TOKEN=true timeout --kill-after=15s 35m ansible-playbook deploy/ansible/install-openmetadata.yml "${limit[@]}"
fi
if [[ ${INSTALL_OPENMETADATA:-false} == true || ${INSTALL_REQUESTS:-false} == true ]]; then
  # Read only here, not with the job's other secrets: this key can write to every repo, so no other command may get it.
  if ! request_key=$(gcloud secrets versions access latest --secret=DEMO_REQUEST_GITHUB_TOKEN \
    --project="$TF_VAR_project" --quiet 2> "$ssh_dir/request-key-error"); then
    # Google answers PERMISSION_DENIED for a missing secret too. The playbook then says that it is skipped.
    if ! grep -Eq 'NOT_FOUND|PERMISSION_DENIED' "$ssh_dir/request-key-error"; then
      cat "$ssh_dir/request-key-error" >&2
      exit 1
    fi
    request_key=
  fi
  if [[ -n "$request_key" ]]; then printf '::add-mask::%s\n' "$request_key"; fi
  DEMO_REQUEST_GITHUB_TOKEN=$request_key timeout --kill-after=15s 10m \
    ansible-playbook deploy/ansible/install-requests.yml "${limit[@]}"
fi
