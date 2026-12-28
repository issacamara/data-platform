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

roles=(postgres ozone hive spark ranger trino nifi openmetadata airflow)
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

# Create or delete every VM and its disks. $1 is vms_present, $2 the snapshot set to restore from.
apply_vms() {
  init_terraform
  tf validate
  tf plan -input=false -var="vms_present=$1" -var="snapshot_stamp=$2" -out="$work_dir/vms.tfplan"
  tf apply -input=false "$work_dir/vms.tfplan"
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

  # Snapshots are not in Terraform state; destroy removes the disk data for good.
  gcloud compute snapshots list --project="$TF_VAR_project" --quiet \
    --filter='labels.dp_demo=true' --format='value(name)' > "$work_dir/snapshots"
  while IFS= read -r snapshot; do
    gcloud compute snapshots delete "$snapshot" --project="$TF_VAR_project" --quiet
  done < "$work_dir/snapshots"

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
    if status=$(gcloud compute instances describe "dp-$role" "${compute_flags[@]}" --format='get(status)' 2>"$work_dir/describe-error"); then
      case "$status" in
        RUNNING|TERMINATED) printf '%s %s\n' "$role" "$status" ;;
        *) printf 'dp-%s is %s. Retry when it is running or terminated.\n' "$role" "$status" >&2; return 1 ;;
      esac
    elif grep -q 'was not found' "$work_dir/describe-error"; then
      printf '%s ABSENT\n' "$role"
    else
      cat "$work_dir/describe-error" >&2
      return 1
    fi
  done
}

# One line per demo snapshot: name, status, set stamp.
snapshot_table() {
  gcloud compute snapshots list --project="$TF_VAR_project" --quiet \
    --filter='labels.dp_demo=true' --format='value(name,status,labels.dp_set)'
}

# Stamps of snapshot sets that hold a READY boot and data snapshot for every role.
complete_snapshot_stamps() {
  local table
  table=$(snapshot_table)
  awk -v n="$expected" '$2 == "READY" {c[$3]++} END {for (s in c) if (c[s] == n) print s}' <<<"$table" | sort
}

# Stored in the disks' region: the default multi-region costs more and bills every upload and restore.
snapshot_disks() {
  local role kind disk pid pids=() failed=0
  for role in "${roles[@]}"; do
    for kind in boot data; do
      disk=dp-$role
      if [[ $kind == data ]]; then disk=dp-$role-data; fi
      gcloud compute snapshots create "dp-$role-$kind-$stamp" --source-disk="$disk" \
        --source-disk-zone="$TF_VAR_zone" --storage-location="$TF_VAR_region" --labels="dp_demo=true,dp_set=$stamp" \
        --project="$TF_VAR_project" --quiet &
      pids+=($!)
    done
  done
  for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
  done
  return "$failed"
}

# Deleting the disks is only safe once every snapshot of the set reports READY.
wait_for_snapshots() {
  local attempt
  for ((attempt=0; attempt<120; attempt++)); do
    if complete_snapshot_stamps | grep -Fx "$stamp" >/dev/null; then return 0; fi
    sleep 10
  done
  printf 'Snapshot set %s is not READY after 20 minutes.\n' "$stamp" >&2
  return 1
}

# Keep the two newest complete sets and drop the rest, including partial ones.
prune_snapshots() {
  local keep table name old=()
  keep=$(complete_snapshot_stamps | tail -n 2 | tr '\n' ' ')
  table=$(snapshot_table)
  while IFS= read -r name; do
    old+=("$name")
  done < <(awk -v keep="$keep" 'BEGIN {n = split(keep, k, " "); for (i = 1; i <= n; i++) kept[k[i]] = 1} !($3 in kept) {print $1}' <<<"$table")
  if (( ${#old[@]} )); then
    gcloud compute snapshots delete "${old[@]}" --project="$TF_VAR_project" --quiet
  fi
}

# Recreate any missing VM and disk from the newest complete snapshot set.
restore_vms() {
  local restore_stamp
  if ! grep -q ' ABSENT$' "$work_dir/vms"; then return 0; fi
  restore_stamp=$(complete_snapshot_stamps | tail -n 1)
  if [[ -z "$restore_stamp" ]]; then
    printf 'No complete snapshot set to restore from. Run deploy.\n' >&2
    return 1
  fi
  apply_vms true "$restore_stamp"
  sed -i.bak 's/ ABSENT$/ RUNNING/' "$work_dir/vms"
}

# A deleted VM that has snapshots holds real data. Deploy would rebuild it empty, and later stops would prune the snapshots.
require_no_snapshot_loss() {
  local lost
  if [[ ${FRESH:-false} == true ]]; then return 0; fi
  read_vm_statuses > "$work_dir/vms"
  snapshot_table > "$work_dir/snapshots"
  lost=$(awk 'NR == FNR {if ($2 == "ABSENT") gone[$1] = 1; next} {split($1, part, "-"); if (part[2] in gone) print part[2]}' \
    "$work_dir/vms" "$work_dir/snapshots" | sort -u | tr '\n' ' ')
  if [[ -n "$lost" ]]; then
    printf 'Snapshots exist for deleted VMs: %s\nRun start to restore them, or deploy with fresh=true to begin with empty disks.\n' "$lost" >&2
    return 1
  fi
}

# OpenMetadata-only stacks: the catalog, its database and the SSH jump host.
om_pattern='^(postgres|openmetadata|airflow)$'
other_vms() { awk -v om="$om_pattern" '$1 !~ om && $2 != "ABSENT" {print $1}' "$work_dir/vms"; }
other_snapshots() {
  local table
  table=$(snapshot_table)
  awk -v om="$om_pattern" 'NF {split($1, part, "-"); if (part[2] !~ om) print part[2]}' <<<"$table" | sort -u
}
only_openmetadata() {
  roles=(postgres openmetadata airflow)
  export OPENMETADATA_ONLY=true TF_VAR_only_hosts='["postgres","openmetadata","airflow"]'
}

# Narrowing a full stack would delete its other VMs, and the next stop would prune their snapshots.
require_no_other_hosts() {
  local others
  read_vm_statuses > "$work_dir/vms"
  others=$(other_vms)
  if [[ ${FRESH:-false} != true ]]; then others+=$(other_snapshots); fi
  if [[ -n "$others" ]]; then
    printf 'An OpenMetadata-only deploy would drop other hosts: %s\nDestroy the demo first.\n' "$(tr '\n' ' ' <<<"$others")" >&2
    return 1
  fi
}

if [[ "$action" == destroy ]]; then
  with_credentials "${DESTROY_CREDENTIALS:?}" destroy
  exit 0
fi

: "${LIFECYCLE_CREDENTIALS:?}" "${BOOTSTRAP_CREDENTIALS:?}" "${PROVISION_CREDENTIALS:?}"
if [[ "$action" == deploy ]]; then
  : "${DEMO_DATABASE_PASSWORDS:?}" "${DEMO_ACCESS_PASSWORDS:?}"
  : "${DEMO_NIFI_SECRETS:?}" "${DEMO_CATALOG_SECRETS:?}"
  if [[ ${OPENMETADATA_ONLY:-false} == true ]]; then
    with_credentials "$PROVISION_CREDENTIALS" require_no_other_hosts
    only_openmetadata
  fi
  with_credentials "$PROVISION_CREDENTIALS" require_no_snapshot_loss
  with_credentials "$PROVISION_CREDENTIALS" provision
fi

# Stacks provisioned before the OpenMetadata release can still be stopped and resumed.
# A stopped stack has no VMs, so its snapshots also say whether it had OpenMetadata.
if [[ "$action" != deploy ]]; then
  openmetadata=$(with_credentials "$LIFECYCLE_CREDENTIALS" gcloud compute instances list \
    --project="$TF_VAR_project" --filter="name=dp-openmetadata AND zone:($TF_VAR_zone)" --format='value(name)')
  snapshots=$(with_credentials "$PROVISION_CREDENTIALS" snapshot_table)
  if [[ -z "$openmetadata" ]] && ! grep -q '^dp-openmetadata-boot-' <<<"$snapshots"; then
    roles=(postgres ozone hive spark ranger trino nifi airflow)
  fi
fi
# The provisioner identity can tell a deleted VM from an unreachable one.
with_credentials "$PROVISION_CREDENTIALS" read_vm_statuses > "$work_dir/vms"

# Stop and start recognise an OpenMetadata-only stack from what exists.
if [[ "$action" != deploy ]]; then
  OPENMETADATA_ONLY=false
  others=$(other_vms)$(with_credentials "$PROVISION_CREDENTIALS" other_snapshots)
  if [[ -z "$others" ]] && { grep -Eq '^openmetadata (RUNNING|TERMINATED)$' "$work_dir/vms" ||
    grep -q '^dp-openmetadata-boot-' <<<"$snapshots"; }; then
    only_openmetadata
    awk -v om="$om_pattern" '$1 ~ om' "$work_dir/vms" > "$work_dir/om-vms"
    mv "$work_dir/om-vms" "$work_dir/vms"
  fi
fi
expected=$(( ${#roles[@]} * 2 ))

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
  if ! grep -Eq ' (RUNNING|TERMINATED)$' "$work_dir/vms"; then
    exit 0
  fi
  if grep -q ' ABSENT$' "$work_dir/vms"; then
    printf 'Some VMs are missing, so a snapshot set would be incomplete. Run start first.\n' >&2
    exit 1
  fi
  if (( ${#running[@]} )); then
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
  fi

  # Every VM is off. Snapshot the boot and data disks, wait for READY, then delete the VMs and disks.
  snapshot_and_delete() {
    stamp=$(date -u +%Y%m%dt%H%M%S)
    if ! snapshot_disks; then
      printf 'A snapshot failed. The VMs and disks were kept.\n' >&2
      return 1
    fi
    wait_for_snapshots
    apply_vms false ''
    prune_snapshots || printf 'Old snapshots were not pruned.\n' >&2
  }
  with_credentials "$PROVISION_CREDENTIALS" snapshot_and_delete
elif [[ "$action" == start ]]; then
  with_credentials "$PROVISION_CREDENTIALS" restore_vms

  start_services() {
    boot_vms "$@"
    with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/remote.sh start "$@"
  }

  boot_vms airflow
  with_credentials "$BOOTSTRAP_CREDENTIALS" bash deploy/remote.sh wait-for-ssh airflow
  start_services postgres
  for role in "${roles[@]:1}"; do
    # Without Airflow installed, its host is only the SSH jump host.
    if [[ $OPENMETADATA_ONLY == true && $role == airflow ]]; then continue; fi
    start_services "$role"
  done
else
  stage() {
    local install=$1 dependencies=$2 hosts
    shift 2
    boot_vms "$@"
    hosts=$(IFS=:; echo "$*")
    with_credentials "$BOOTSTRAP_CREDENTIALS" env "$install=true" BOOTSTRAP_HOSTS="$hosts" \
      INSTALL_HOSTS="$hosts${dependencies:+:$dependencies}" bash deploy/bootstrap.sh
  }

  stage JUMP_ONLY '' airflow
  stage INSTALL_CORE '' postgres
  if [[ ${OPENMETADATA_ONLY:-false} == true ]]; then
    stage INSTALL_OPENMETADATA '' openmetadata
    exit 0
  fi
  stage INSTALL_OZONE '' ozone
  stage INSTALL_ANALYTICS '' hive
  stage INSTALL_ANALYTICS '' spark
  stage INSTALL_ACCESS '' ranger
  stage INSTALL_ACCESS '' trino
  stage INSTALL_NIFI '' nifi
  if grep -q '^openmetadata ' "$work_dir/vms"; then stage INSTALL_OPENMETADATA '' openmetadata; fi
  stage INSTALL_AIRFLOW spark airflow
fi
