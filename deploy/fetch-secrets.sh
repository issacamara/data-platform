#!/usr/bin/env bash
# Read secrets from Secret Manager into the job env, masked, for later steps. Usage: fetch-secrets.sh PROJECT NAME...
# NAME? is optional: skipped with a message when it has no value or cannot be read by this identity.
# Uses the gcloud identity of the caller (CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE or setup-gcloud).
set -euo pipefail

project=${1:?specify the GCP project}
shift
: "${GITHUB_ENV:?}"
errors=$(mktemp)
trap 'rm -f "$errors"' EXIT

for name in "$@"; do
  optional=false
  if [[ "$name" == *'?' ]]; then optional=true name=${name%'?'}; fi
  if ! value=$(gcloud secrets versions access latest --secret="$name" --project="$project" --quiet 2> "$errors"); then
    # Google answers PERMISSION_DENIED for a missing secret too. Other errors, such as the network, still fail.
    if [[ "$optional" == true ]] && grep -Eq 'NOT_FOUND|PERMISSION_DENIED' "$errors"; then
      printf 'Optional secret %s is not configured, skipped\n' "$name"
      continue
    fi
    cat "$errors" >&2
    exit 1
  fi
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
