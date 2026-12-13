# Plan 1: add the data product's secrets to GCP Secret Manager

**Executed in:** `data-platform` (this repo). **Pairs with:** [02-product-kit-github-vars-and-secret-manager.md](02-product-kit-github-vars-and-secret-manager.md).

## Goal

A data product generated from `data-product-kit-v2` reads every runtime credential from the platform's existing Secret Manager project. Reuse what exists. Create only what is missing, and let the product's GitHub identity read it.

## Decisions already taken

- No TLS truststore secret. Trino (self-signed per VM) and NiFi (random self-signed) have no CA a client can verify. Demo products skip verification. Decided 2026-12-13.
- GitHub only. No GitLab. No Atlas.
- Demo = one GCP project, one shared password (`Admin1234567`, see `DEPLOYMENT.md` "Demo logins"). No per-env or per-domain secrets.
- The product keeps its `dp-<env>-<domain>-<ref>` naming only as a fallback. Demo reads the platform's all-caps `DEMO_*` secrets as they are.
- The product identity is the existing `dp-github-deploy` service account (`infra/gcp/bootstrap/main.tf`, already used for IAP tunnels). It gets read access to the secrets below and nothing else.

## What the product needs, and where it comes from

| Product ref | Needs | Source secret | Key | Status |
|---|---|---|---|---|
| `trino-dq` | password of Trino user `analyst` | `DEMO_ACCESS_PASSWORDS` | `analyst` | exists |
| `ranger-publisher` | password of Ranger `admin` | `DEMO_ACCESS_PASSWORDS` | `ranger_admin` | exists |
| `nifi-api` | password of NiFi `admin` | `DEMO_NIFI_SECRETS` | `admin_password` | exists |
| `DEMO_OZONE_SECRETS` | S3 key pair for the Ozone gateway | `DEMO_OZONE_SECRETS` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | **shell exists, no value** |
| `openmetadata-publisher` | bot JWT (not a password) | `DEMO_PRODUCT_SECRETS` | `openmetadata_jwt` | **new** |

Usernames (`analyst`, `admin`) are not secrets. The kit takes them from its config.

Not carried over (platform-internal, the product never uses them): Postgres roles, Hive, Airflow Fernet and webserver keys, NiFi sensitive-properties key, OpenMetadata DB login, Atlas, GitLab token.

Known limit: Secret Manager grants are per secret, so the product SA can read every key inside `DEMO_ACCESS_PASSWORDS` (including `ranger_keyadmin`, `trino_shared_secret`). Accepted for a demo. Split the secret later if that matters.

## Steps

### 1. Confirm what exists (read only)

```bash
PROJECT=<demo project id>
gcloud secrets list --project "$PROJECT" --format='value(name)'
for s in DEMO_ACCESS_PASSWORDS DEMO_NIFI_SECRETS DEMO_OZONE_SECRETS; do
  echo "$s: $(gcloud secrets versions list "$s" --project "$PROJECT" --format='value(name)' | wc -l) version(s)"
done
```

Expected: the first two have at least one version. `DEMO_OZONE_SECRETS` has none, because the platform playbooks hard-code `hadoop` / `ozone-smoke`. If it already has a version, check its keys and stop short of overwriting it.

Check the key names without printing values:

```bash
gcloud secrets versions access latest --secret DEMO_ACCESS_PASSWORDS --project "$PROJECT" | jq 'keys'
gcloud secrets versions access latest --secret DEMO_NIFI_SECRETS --project "$PROJECT" | jq 'keys'
```

If a key differs from the table, fix the table in this file and in plan 2 before going on.

### 2. Terraform: new secret shell and read grants

Edit `infra/gcp/bootstrap/main.tf`.

1. Add the deploy account to `secret_accounts`:
   ```hcl
   deploy = google_service_account.deploy.email
   ```
2. In `secret_readers`, add the deploy account and the new secret:
   ```hcl
   DEMO_ACCESS_PASSWORDS = ["bootstrap", "deploy"]
   DEMO_NIFI_SECRETS     = ["bootstrap", "deploy"]
   DEMO_OZONE_SECRETS    = ["bootstrap", "deploy"]
   DEMO_PRODUCT_SECRETS  = ["bootstrap", "deploy"]
   ```
3. (Superseded: implemented as one owner-wide `principalSet` binding, `deploy_owner_repos`; the per-subject variant below is not used.) Let product repos impersonate the deploy account. The current binding admits only the platform repo's `demo` environment (`var.deploy_subject`). Add:
   ```hcl
   variable "product_subjects" {
     type        = list(string)
     default     = []
     description = "Immutable subjects of data product repos, e.g. repo:issacamara@7272287/<repo>@<repo id>:environment:demo"
   }
   resource "google_service_account_iam_member" "deploy_products" {
     for_each           = toset(var.product_subjects)
     service_account_id = google_service_account.deploy.name
     role               = "roles/iam.workloadIdentityUser"
     member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/subject/${each.value}"
   }
   ```
   The repo id in a subject comes from `gh api repos/issacamara/<repo> --jq .id`. Plan 2 step A4 produces the exact subject string.
4. No change to the provider condition. It already requires owner id `7272287` and `ref == refs/heads/main`. Consequence: product workflows can authenticate to GCP only from `main`, not from pull requests.

Apply with owner credentials, as the file header says (not from CI). Read the plan first. It should show only: one new secret, the new reader bindings, one new `deploy_products` binding per subject.

### 3. Add the secret values (once, by hand, never through Terraform)

Terraform must not write values, so they stay out of state. Pipe from stdin so nothing lands in shell history or `ps`.

**3a. `DEMO_OZONE_SECRETS`** (same pair the platform compose files use):

```bash
jq -n --arg k hadoop --arg s ozone-smoke '{AWS_ACCESS_KEY_ID:$k, AWS_SECRET_ACCESS_KEY:$s}' |
  gcloud secrets versions add DEMO_OZONE_SECRETS --data-file=- --project "$PROJECT"
```

Check the pair against `deploy/compose/spark/compose.yaml` first. If Ozone ever gets real S3 secrets, rotate here and in those compose files together.

**3b. OpenMetadata bot JWT** (goes in `DEMO_PRODUCT_SECRETS`):

1. Open OpenMetadata through the Cloud Shell tunnel (`bash deploy/cloudshell/tunnels.sh`, port 8585). Sign in as `catalog-admin@open-metadata.org`.
2. Settings → Bots → add a bot named `dp-publisher-bot` (the kit's `openmetadata.bot`). Give it a role that may create and edit tables, lineage and data quality. Admin is acceptable for the demo.
3. Copy its token (set expiry to Unlimited for the demo).
4. Store it as below.

```bash
# Read the JWT from a prompt, never inline.
read -rs JWT
jq -n --arg jwt "$JWT" '{openmetadata_jwt:$jwt}' |
  gcloud secrets versions add DEMO_PRODUCT_SECRETS --data-file=- --project "$PROJECT"
unset JWT
```

No TLS CA is stored (see decisions).

### 4. Verify

Names and keys only. Never print values.

```bash
gcloud secrets get-iam-policy DEMO_PRODUCT_SECRETS --project "$PROJECT" \
  --format='value(bindings.members)' | grep dp-github-deploy
gcloud secrets versions access latest --secret DEMO_PRODUCT_SECRETS --project "$PROJECT" | jq 'keys'
gcloud secrets versions access latest --secret DEMO_OZONE_SECRETS  --project "$PROJECT" | jq 'keys'
```

Expected keys: `["openmetadata_jwt"]` and `["AWS_ACCESS_KEY_ID","AWS_SECRET_ACCESS_KEY"]`.

End-to-end check once plan 2 is done: the product repo's workflow authenticates as `dp-github-deploy` and `check_secrets_exist.py` passes. A denied read there means the grant in step 2 or the subject in step 2.3 is wrong.

### 5. Update docs

In `DEPLOYMENT.md`:
- In "Secrets live in Secret Manager", add `DEMO_PRODUCT_SECRETS` to the list and say `DEMO_OZONE_SECRETS` now has a value.
- Add a "Data product access" table: the six rows from the matrix above.
- Add: every repo of the owner is bound through `deploy_owner_repos` (PoC); only `main` can authenticate.
- The heading "Data product quality jobs" appears twice; fix it while there.

### 6. Rotation

Add to the runbook: rotate by adding a new version (`latest` is read at job start). Demo rotation is manual. The shared demo password rotates together with the platform playbooks (changing a secret does not change a running platform). The JWT rotates by regenerating the bot token and adding a new version.

## Done when

- [ ] `terraform plan` on `infra/gcp/bootstrap` shows only the expected additions, and apply succeeded.
- [ ] `DEMO_OZONE_SECRETS` and `DEMO_PRODUCT_SECRETS` each have one version with the expected keys.
- [ ] `dp-github-deploy` is `secretAccessor` on `DEMO_ACCESS_PASSWORDS`, `DEMO_NIFI_SECRETS`, `DEMO_OZONE_SECRETS`, `DEMO_PRODUCT_SECRETS` and nothing else new.
- [ ] `DEPLOYMENT.md` documents the new secret and the binding.
- [x] Superseded: no per-product subject. One owner-wide `deploy_owner_repos` binding replaces `product_subjects` (PoC decision).

## Risks and open points

- **Subject needs the repo id**, so the product repo must exist before the binding. Order: create repo (plan 2) → add subject here → apply.
- **VMs have no attached service account** (`infra/gcp/main.tf` sets none). Secret Manager reads work from the GitHub runner (WIF) but not from inside the VMs. Plan 2 injects secrets from the workflow. To let jobs on the VMs call Secret Manager themselves, add a runtime service account to the Terraform VM definitions. That needs a stop/start of each VM and `compute.instances.setServiceAccount` in `infra/gcp/iam/terraform-provisioner.yaml`.
- **The shared demo password is committed in `DEPLOYMENT.md`.** Fine for this demo, not for anything else.
- `infra/gcp/bootstrap/terraform.tfstate` exists locally next to a GCS backend. Confirm which one is current before applying.
- Key names in the table come from `DEPLOYMENT.md`, not from reading the live secrets. Step 1 confirms them.
