#!/usr/bin/env bash
set -euo pipefail

action=${1:?choose deploy, stop, start, or destroy}
case "$action" in
  deploy|stop|start|destroy) ;;
  *) printf 'Unknown lifecycle action: %s\n' "$action" >&2; exit 2 ;;
esac

: "${TF_STATE_BUCKET:?}" "${TF_VAR_project:?}" "${TF_VAR_zone:?}" "${SSH_PRIVATE_KEY:?}"
umask 077
work_dir=$(mktemp -d "${RUNNER_TEMP:?}/demo-lifecycle.XXXXXX")
trap 'rm -rf -- "$work_dir"' EXIT

roles=(postgres kafka hive spark ranger trino nifi atlas airflow)
# One object store and an optional second catalog exist per deployment; the VMs that exist decide.
optional_roles=(ozone seaweedfs openmetadata)
compute_flags=(--project="$TF_VAR_project" --zone="$TF_VAR_zone" --quiet)

with_credentials() {
  local credentials=$1
  shift
  GOOGLE_APPLICATION_CREDENTIALS="$credentials" \
    CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$credentials" "$@"
}

tf() { terraform -chdir=infra/gcp "$@"; }

init_terraform() {
  : "${TF_VAR_region:?}" "${TF_VAR_image:?}"
  printf '%s\n' "$SSH_PRIVATE_KEY" > "$work_dir/key"
  export TF_VAR_public_key
  TF_VAR_public_key=$(ssh-keygen -y -f "$work_dir/key")
  rm -f "$work_dir/key"
  tf init -input=false -lockfile=readonly -backend-config="bucket=$TF_STATE_BUCKET"
}

provision() {
  init_terraform
  tf validate
  tf plan -input=false -out="$work_dir/deploy.tfplan"
  tf apply -input=false "$work_dir/deploy.tfplan"
}

destroy() {
  init_terraform
  tf plan -destroy -input=false -out="$work_dir/destroy.tfplan"

  gcloud compute firewall-rules list --project="$TF_VAR_project" --quiet \
    --filter='name~^dp-runner-[0-9]+-[0-9]+$' --format='json(name,network)' |
    jq -r --arg suffix "/projects/$TF_VAR_project/global/networks/dp-demo" \
      '.[] | select(.network | endswith($suffix)) | .name' > "$work_dir/runner-rules"
  while IFS= read -r rule; do
    gcloud compute firewall-rules delete "$rule" --project="$TF_VAR_project" --quiet
  done < "$work_dir/runner-rules"

  tf apply -input=false "$work_dir/destroy.tfplan"
  tf state list > "$work_dir/remaining-state"
  if [[ -s "$work_dir/remaining-state" ]]; then
    printf 'Terraform state still contains resources after destroy\n' >&2
    cat "$work_dir/remaining-state" >&2
    return 1
  fi
}

discover_optional_roles() {
  local role out
  for role in "${optional_roles[@]}"; do
    if out=$(with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances describe "dp-$role" "${compute_flags[@]}" --format='get(name)' 2>&1); then
      roles+=("$role")
    elif [[ $out != *"not found"* ]]; then
      printf 'Could not look up dp-%s: %s\n' "$role" "$out" >&2
      return 1
    fi
  done
}

read_vm_statuses() {
  local role status
  for role in "${roles[@]}"; do
    status=$(gcloud compute instances describe "dp-$role" "${compute_flags[@]}" --format='get(status)')
    case "$status" in
      RUNNING|TERMINATED) printf '%s %s\n' "$role" "$status" ;;
      *) printf 'dp-%s is %s. Retry when it is running or terminated.\n' "$role" "$status" >&2; return 1 ;;
    esac
  done
}

if [[ "$action" == destroy ]]; then
  with_credentials "${DESTROY_CREDENTIALS:?}" destroy
  exit 0
fi

: "${LIFECYCLE_CREDENTIALS:?}" "${BOOTSTRAP_CREDENTIALS:?}"
if [[ "$action" == deploy || "$action" == start ]]; then
  : "${KAFKA_CLUSTER_ID:?}" "${DEMO_DATABASE_PASSWORDS:?}" "${DEMO_ACCESS_PASSWORDS:?}"
  : "${DEMO_NIFI_SECRETS:?}" "${DEMO_ATLAS_SECRETS:?}"
fi
if [[ "$action" == deploy ]]; then
  with_credentials "${PROVISION_CREDENTIALS:?}" provision
fi

discover_optional_roles
with_credentials "$LIFECYCLE_CREDENTIALS" read_vm_statuses > "$work_dir/vms"
if [[ "$action" == stop ]]; then
  running=()
  airflow_status=$(awk '$1 == "airflow" {print $2}' "$work_dir/vms")
  # Retain the jump host until the other VMs have shut down.
  for ((i=${#roles[@]}-1; i>=0; i--)); do
    role=${roles[i]}
    if grep -Fxq "$role RUNNING" "$work_dir/vms"; then
      running+=("$role")
    fi
  done
  if ! grep -q ' RUNNING$' "$work_dir/vms"; then
    exit 0
  fi
  if [[ "$airflow_status" == TERMINATED ]]; then
    with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances start dp-airflow "${compute_flags[@]}"
    running=(airflow "${running[@]}")
  fi
  with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/bootstrap.sh stop "${running[@]}"
  for role in "${running[@]}"; do
    if [[ "$role" != airflow ]]; then
      with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances stop "dp-$role" "${compute_flags[@]}"
    fi
  done
  with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances stop dp-airflow "${compute_flags[@]}"
else
  stopped=()
  while read -r role status; do
    if [[ "$status" == TERMINATED ]]; then
      stopped+=("dp-$role")
    fi
  done < "$work_dir/vms"
  if grep -q ' TERMINATED$' "$work_dir/vms"; then
    with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances start "${stopped[@]}" "${compute_flags[@]}"
  fi
  export INSTALL_CORE=true INSTALL_ANALYTICS=true INSTALL_ACCESS=true
  for role in "${optional_roles[@]}"; do
    if grep -q "^$role " "$work_dir/vms"; then
      export "INSTALL_${role^^}=true"
    fi
  done
  export INSTALL_NIFI=true INSTALL_ATLAS=true INSTALL_AIRFLOW=true LIFECYCLE_ACTION="$action"
  with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/bootstrap.sh
fi
