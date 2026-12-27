#!/usr/bin/env bash
# Read secrets from Secret Manager into the job env, masked, for later steps. Usage: fetch-secrets.sh PROJECT NAME...
# Uses the gcloud identity of the caller (CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE or setup-gcloud).
set -euo pipefail

project=${1:?specify the GCP project}
shift
: "${GITHUB_ENV:?}"

for name in "$@"; do
  value=$(gcloud secrets versions access latest --secret="$name" --project="$project" --quiet)
  if [[ -z "$value" ]]; then
    printf 'Secret %s is empty\n' "$name" >&2
    exit 1
  fi
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then printf '::add-mask::%s\n' "$line"; fi
  done <<<"$value"
  delimiter="EOF_$(openssl rand -hex 16)"
  printf '%s<<%s\n%s\n%s\n' "$name" "$delimiter" "$value" "$delimiter" >> "$GITHUB_ENV"
done
