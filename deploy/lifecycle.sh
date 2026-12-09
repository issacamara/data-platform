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

roles=(postgres kafka ozone hive spark ranger trino nifi atlas catalog airflow)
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
if [[ "$action" == deploy ]]; then
  : "${KAFKA_CLUSTER_ID:?}" "${DEMO_DATABASE_PASSWORDS:?}" "${DEMO_ACCESS_PASSWORDS:?}"
  : "${DEMO_NIFI_SECRETS:?}" "${DEMO_ATLAS_SECRETS:?}" "${DEMO_CATALOG_SECRETS:?}"
  with_credentials "${PROVISION_CREDENTIALS:?}" provision
fi

# Stacks provisioned before the catalog release can still be stopped and resumed.
if [[ "$action" != deploy ]]; then
  catalog=$(with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances list \
    --project="$TF_VAR_project" --filter="name=dp-catalog AND zone:($TF_VAR_zone)" --format='value(name)')
  if [[ -z "$catalog" ]]; then
    roles=(postgres kafka ozone hive spark ranger trino nifi atlas airflow)
  fi
fi
with_credentials "$LIFECYCLE_CREDENTIALS" read_vm_statuses > "$work_dir/vms"

boot_vms() {
  local role stopped=()
  for role in "$@"; do
    if grep -Fxq "$role TERMINATED" "$work_dir/vms"; then stopped+=("dp-$role"); fi
  done
  if (( ${#stopped[@]} )); then
    with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances start "${stopped[@]}" "${compute_flags[@]}"
    for role in "${stopped[@]}"; do
      role=${role#dp-}
      sed -i.bak "s/^$role TERMINATED$/$role RUNNING/" "$work_dir/vms"
    done
  fi
}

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
  with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/remote.sh stop "${running[@]}"
  for role in "${running[@]}"; do
    if [[ "$role" != airflow ]]; then
      with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances stop "dp-$role" "${compute_flags[@]}"
    fi
  done
  with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances stop dp-airflow "${compute_flags[@]}"
elif [[ "$action" == start ]]; then
  start_services() {
    boot_vms "$@"
    with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/remote.sh start "$@"
  }

  boot_vms airflow
  with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/remote.sh wait-for-ssh airflow
  start_services postgres kafka
  for role in "${roles[@]:2}"; do
    start_services "$role"
  done
else
  export LIFECYCLE_ACTION=deploy

  stage() {
    local install=$1 dependencies=$2 hosts
    shift 2
    boot_vms "$@"
    hosts=$(IFS=:; echo "$*")
    with_credentials "$BOOTSTRAP_CREDENTIALS" env "$install=true" BOOTSTRAP_HOSTS="$hosts" \
      INSTALL_HOSTS="$hosts${dependencies:+:$dependencies}" bash deploy/bootstrap.sh
  }

  stage JUMP_ONLY '' airflow
  stage INSTALL_CORE '' postgres kafka
  stage INSTALL_OZONE '' ozone
  stage INSTALL_ANALYTICS '' hive
  stage INSTALL_ANALYTICS '' spark
  stage INSTALL_ACCESS '' ranger
  stage INSTALL_ACCESS '' trino
  stage INSTALL_NIFI kafka nifi
  # Provision topics on the healthy broker before booting the Atlas VM.
  stage INSTALL_ATLAS '' kafka
  stage INSTALL_ATLAS '' atlas
  if grep -q '^catalog ' "$work_dir/vms"; then stage INSTALL_CATALOG '' catalog; fi
  stage INSTALL_AIRFLOW spark airflow
fi
