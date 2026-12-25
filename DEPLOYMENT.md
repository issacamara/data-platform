# GCP deployment runbook

Use a GitHub-hosted Ubuntu runner, one Compute Engine VM per server role, and Docker Compose on each host. Run all Terraform commands through GitHub Actions. Run other repository commands at the checkout root. Commands labeled **host** run on the named VM.

## 1. Define nine hosts

Save as `infra/gcp/hosts.tf`. These demo sizes assume one job at a time. The 30 GiB data disk on each host holds Docker images and volumes. Increase catalog disk or memory if its backing services need more during cold start.

```hcl
locals {
  hosts = {
    postgres = "e2-small"
    ozone    = "e2-standard-2"
    hive     = "e2-medium"
    spark    = "e2-standard-2"
    ranger   = "e2-medium"
    trino    = "e2-standard-2"
    nifi     = "e2-medium"
    openmetadata  = "e2-standard-4"
    airflow  = "e2-medium"
  }
}
```

## 2. Prepare GitHub and the runner

Use the existing tool-check workflow once it is on the default branch.

```bash
gh workflow run runner-tools.yml --repo issacamara/data-platform
gh run list --repo issacamara/data-platform --workflow runner-tools.yml --limit 1
```

The GitHub `demo` environment requires owner approval. Its Workload Identity Federation provider checks the immutable owner ID and the `main` branch. The state bucket is `gs://lakehouse-data-platform-tfstate-370806528729` in `europe-west1`. Terraform's GCS backend locks state automatically.

The GitHub lifecycle service account can access the state bucket and inspect, start, and stop the nine named demo VMs in `europe-west1-b`. Step 3 uses the separate account configured as `GCP_TERRAFORM_SERVICE_ACCOUNT`, with the existing workload identity provider and access to the state bucket. Its custom Compute role is defined in `infra/gcp/iam/terraform-provisioner.yaml`. Temporary firewall changes and destroy need separate authorization.

| Input | Example or purpose |
| --- | --- |
| `TF_VAR_project`, `TF_VAR_region`, `TF_VAR_zone` | Existing project, `europe-west1`, `europe-west1-b` |
| `TF_VAR_image` | Exact Ubuntu 24.04 Compute Engine image self-link |
| `TF_STATE_BUCKET` | GitHub environment variable containing the state bucket name |
| `SSH_PRIVATE_KEY` | Deployment key kept in GCP Secret Manager |
| `GOOGLE_APPLICATION_CREDENTIALS` | Runner path supplied by the existing GCP authentication step |
| Service secrets | PostgreSQL application passwords, NiFi sensitive-properties key, Trino TLS and password files, Ranger credentials, Airflow signing keys |

### Secrets live in Secret Manager

`SSH_PRIVATE_KEY`, `TF_PLAN_PASSPHRASE`, `DEMO_DATABASE_PASSWORDS`, `DEMO_ACCESS_PASSWORDS`, `DEMO_NIFI_SECRETS`, `DEMO_CATALOG_SECRETS`, `DEMO_OZONE_SECRETS` and `DEMO_PRODUCT_SECRETS` are Secret Manager secrets in the demo project, not GitHub secrets. [`infra/gcp/bootstrap`](infra/gcp/bootstrap/main.tf) creates the empty secrets and grants `roles/secretmanager.secretAccessor` per service account. Workflows read them with [`deploy/fetch-secrets.sh`](deploy/fetch-secrets.sh) after the GCP login. GitHub keeps only the non-secret variables.

Enable the API and add each value once. Terraform never writes values, so they stay out of state:

```bash
gcloud services enable secretmanager.googleapis.com --project "$PROJECT"
printf '%s' "$VALUE" | gcloud secrets versions add DEMO_NIFI_SECRETS --data-file=- --project "$PROJECT"
```

Apply `infra/gcp/bootstrap` with owner credentials before the next workflow run, then delete the matching GitHub secrets.

`DEMO_OZONE_SECRETS` holds `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (the `hadoop` / `ozone-smoke` pair the compose files use). `DEMO_PRODUCT_SECRETS` holds `openmetadata_jwt` (bot `dp-publisher-bot`). Add each as one JSON version, piped from stdin.

### Data product access

Data product repos run as `dp-github-product`. It can read only the four secrets below, open IAP tunnels, view Compute Engine resources and push images to the `data-products` registry. It cannot read `SSH_PRIVATE_KEY` or the Terraform state, or start and stop VMs. Every repo of the GitHub owner can impersonate it (`product_owner_repos` in `infra/gcp/bootstrap`), so new products need no per-repo step. Only `main` can authenticate, not pull requests.

Products reach Airflow through its REST API over an IAP tunnel to port 8080 on `dp-airflow`, not over SSH.

Products created before this split use `dp-github-deploy`, which no longer admits them once the bootstrap module is applied. Before applying it, move each product's CI off SSH. After applying it, set `GCP_SERVICE_ACCOUNT` in the product's `demo` environment to `dp-github-product@PROJECT.iam.gserviceaccount.com`.

| Product ref | Needs | Secret | Key |
|---|---|---|---|
| `trino-dq` | Trino `analyst` password | `DEMO_ACCESS_PASSWORDS` | `analyst` |
| `ranger-publisher` | Ranger `admin` password | `DEMO_ACCESS_PASSWORDS` | `ranger_admin` |
| `airflow-api` | Airflow `admin` password | `DEMO_ACCESS_PASSWORDS` | `airflow_admin` |
| `nifi-api` | NiFi `admin` password | `DEMO_NIFI_SECRETS` | `admin_password` |
| `DEMO_OZONE_SECRETS` | Ozone S3 key pair | `DEMO_OZONE_SECRETS` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` |
| `openmetadata-publisher` | OpenMetadata bot JWT | `DEMO_PRODUCT_SECRETS` | `openmetadata_jwt` |

Grants are per secret, so a product can read every key in `DEMO_ACCESS_PASSWORDS`. Accepted for the demo.

Trino and NiFi use self-signed certificates with no shared CA, so there is no truststore secret. Products skip TLS verification for the demo. Add a demo CA to the playbooks before using this beyond a demo.

Rotate by adding a new version; jobs read `latest` at start. Rotation is manual. The shared demo password rotates together with the platform playbooks, since changing a secret does not change a running platform. Rotate the JWT by regenerating the bot token and adding a new version.

Run after checkout, tool installation and authentication. Use an isolated runner for each job. Write its SSH key outside the checkout.

```bash
set -euo pipefail
install -d -m 700 ~/.ssh
umask 077
printf '%s\n' "$SSH_PRIVATE_KEY" > ~/.ssh/demo
chmod 600 ~/.ssh/demo
export TF_VAR_public_key="$(ssh-keygen -y -f ~/.ssh/demo)"
```

Record exact image tags and resolved digests before deployment. For custom images, include the drivers in CI. Example for a completed Spark Dockerfile and an authenticated GHCR build job:

```bash
docker buildx build --platform linux/amd64 --push \
  --tag "ghcr.io/issacamara/data-platform-spark:${GITHUB_SHA}" images/spark
docker buildx imagetools inspect "ghcr.io/issacamara/data-platform-spark:${GITHUB_SHA}"
```

## 3. Provision GCP with Terraform

Save as `infra/gcp/main.tf`. The persistent disk uses a fixed device name so bootstrap can identify it safely. Airflow doubles as the SSH jump host. Internal firewall rules identify source and destination VMs by network tag.

```hcl
terraform {
  required_version = ">= 1.6, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
  backend "gcs" {
    prefix = "platform/demo"
  }
}
variable "project"    { type = string }
variable "region"     { type = string }
variable "zone"       { type = string }
variable "image"      { type = string }
variable "public_key" { type = string }
variable "vms_present" {
  type        = bool
  default     = true
  description = "false deletes every VM and its disks. Snapshot them first (deploy/lifecycle.sh stop)."
}
variable "snapshot_stamp" {
  type        = string
  default     = ""
  description = "Create the VMs and disks from the dp-ROLE-boot/data-STAMP snapshots instead of the base image"
  validation {
    condition     = can(regex("^[a-z0-9]{0,20}$", var.snapshot_stamp))
    error_message = "snapshot_stamp must be lowercase letters and digits."
  }
}
locals {
  active  = var.vms_present ? local.hosts : {}
  restore = var.snapshot_stamp != ""
}

provider "google" {
  project = var.project
  region  = var.region
  zone    = var.zone
}
resource "google_compute_network" "demo" {
  name                    = "dp-demo"
  auto_create_subnetworks = false
}
resource "google_compute_subnetwork" "demo" {
  name          = "dp-demo"
  network       = google_compute_network.demo.id
  ip_cidr_range = "10.42.0.0/24"
}
resource "google_compute_router" "demo" {
  name    = "dp-demo"
  network = google_compute_network.demo.id
}
resource "google_compute_router_nat" "demo" {
  name                               = "dp-egress"
  router                             = google_compute_router.demo.name
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "LIST_OF_SUBNETWORKS"
  subnetwork {
    name                    = google_compute_subnetwork.demo.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }
}
resource "google_compute_address" "private" {
  for_each     = local.hosts
  name         = "dp-${each.key}"
  address_type = "INTERNAL"
  subnetwork   = google_compute_subnetwork.demo.id
}
resource "google_compute_disk" "data" {
  for_each = local.active
  name     = "dp-${each.key}-data"
  type     = "pd-balanced"
  size     = each.key == "openmetadata" ? 80 : 30
  snapshot = local.restore ? "dp-${each.key}-data-${var.snapshot_stamp}" : null
  lifecycle {
    ignore_changes = [snapshot] # only matters when the disk is created
  }
}
resource "google_compute_instance" "vm" {
  for_each     = local.active
  name         = "dp-${each.key}"
  machine_type = each.value
  tags         = ["dp-host", "dp-${each.key}"]
  metadata     = { ssh-keys = "deploy:${var.public_key}", block-project-ssh-keys = "TRUE" }
  boot_disk {
    initialize_params {
      image    = local.restore ? null : var.image
      snapshot = local.restore ? "dp-${each.key}-boot-${var.snapshot_stamp}" : null
      size     = 20
    }
  }
  lifecycle {
    ignore_changes = [boot_disk] # the source only matters at creation; never replace a running VM for it
  }
  attached_disk {
    source      = google_compute_disk.data[each.key].id
    device_name = "platform-data"
  }
  network_interface {
    subnetwork = google_compute_subnetwork.demo.id
    network_ip = google_compute_address.private[each.key].address
    dynamic "access_config" {
      for_each = each.key == "airflow" ? [1] : []
      content {}
    }
  }
}
locals {
  paths = {
    ssh      = { from = ["airflow"], to = ["host"], port = "22" }
    postgres = { from = ["airflow", "hive", "ranger", "openmetadata"], to = ["postgres"], port = "5432" }
    s3       = { from = ["spark", "trino", "hive", "airflow"], to = ["ozone"], port = "9878" }
    catalog  = { from = ["spark", "trino"], to = ["hive"], port = "9083" }
    policy   = { from = ["trino"], to = ["ranger"], port = "6080" }
    query    = { from = ["airflow", "openmetadata"], to = ["trino"], port = "8443" }
  }
}
resource "google_compute_firewall" "internal" {
  for_each    = local.paths
  name        = "dp-${each.key}"
  network     = google_compute_network.demo.id
  source_tags = [for s in each.value.from : "dp-${s}"]
  target_tags = [for s in each.value.to : "dp-${s}"]
  allow {
    protocol = "tcp"
    ports    = [each.value.port]
  }
}
output "private_ips" {
  value = { for k, v in google_compute_address.private : k => v.address }
}
output "jump_ip" {
  value = google_compute_instance.vm["airflow"].network_interface[0].access_config[0].nat_ip
}
```

Once the Terraform configuration and provider lockfile are on `main`, dispatch the GitHub Actions workflow to create the plan. The `demo` environment requires reviewer approval for both runs. Open the plan run summary and verify the resource changes before dispatching the apply with that run's ID. The workflow encrypts the saved plan with the `TF_PLAN_PASSPHRASE` Secret Manager secret and retains it for one day.

```bash
gh workflow run terraform-demo.yml --ref main
gh run list --workflow terraform-demo.yml --limit 1
gh workflow run terraform-demo.yml --ref main -f plan_run_id=PLAN_RUN_ID
```

## 4. Open the deployment connection and bootstrap Docker

After step 3 has provisioned the VMs and the bootstrap workflow is on `main`, dispatch [`bootstrap-demo.yml`](.github/workflows/bootstrap-demo.yml). The `demo` environment requires owner approval.

Configure `GCP_BOOTSTRAP_SERVICE_ACCOUNT` in the `demo` environment with the existing workload identity provider, read access to the Terraform state bucket, and the separately authorized Compute permissions in [`bootstrap-firewall.yaml`](infra/gcp/iam/bootstrap-firewall.yaml). The workflow also uses the existing `GCP_PROJECT`, `GCP_ZONE`, `TF_STATE_BUCKET`, and `SSH_PRIVATE_KEY` Secret Manager secret.

```bash
gh workflow run bootstrap-demo.yml --ref main
gh run list --workflow bootstrap-demo.yml --limit 1
```

On each fresh runner, [`deploy/bootstrap.sh`](deploy/bootstrap.sh) reads Terraform's private IPs and looks up Airflow's current public IP. It opens TCP 22 to Airflow from the runner's public IPv4 address only, uses Airflow as the jump host, and removes the rule on exit. SSH trusts the first connection within that run. If a job was forcibly terminated, check for its `dp-runner-RUN_ID-RUN_ATTEMPT` rule and arrange authorized cleanup.

The [bootstrap playbook](deploy/ansible/bootstrap.yml) checks the attached disk before formatting, mounts it at `/srv/platform`, and verifies Docker uses `/srv/platform/docker` and can run Compose v2.

## 5. Install and check the services

Once the bootstrap workflow is on `main`, install and verify PostgreSQL through the existing `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_core=true
```

The `DEMO_DATABASE_PASSWORDS` Secret Manager secret holds JSON with `admin`, `metastore`, `ranger` and `airflow` keys. Keep the secret stable for the lifetime of its data volumes. The [installation playbook](deploy/ansible/install-core.yml) pins the image and verifies each application database login.

Prepare each role's `compose.yaml` and related files under `deploy/compose/<role>/`. Copy the role's files to the corresponding host's `/opt/platform` directory and deploy secrets separately as protected files using Ansible Vault or GitHub environment secrets.

Use the actual GCE VM names (`dp-postgres`, `dp-hive`, and so on). For zonal DNS, use `dp-ROLE.ZONE.c.PROJECT.internal` where a container needs a fully qualified name, or render Compose `extra_hosts` entries from Terraform's `private_ips`. Use the same names in TLS certificates.

Open a root shell on the host before running these commands. This allows access to the protected `/opt/platform` directory. Throughout this section, `dc` means:

```bash
cd /opt/platform
dc() { docker compose "$@"; }
```

Use named volumes for state, declare them at the top level of each Compose file, and set the image references in each host's `.env` to the selected digest. Mount config files at the image paths named below. Pin images as a compatible set and qualify the set with the smoke tests before using it for a demo.

### PostgreSQL

Copy the [PostgreSQL role files](deploy/compose/postgres/) to the host. Set `POSTGRES_IMAGE` in `.env` and provision `/opt/platform/pg_admin` as a protected file readable by the image's database user.

**Postgres host.** Start the server and provision the three databases. Provide the three application passwords through protected inputs. On repeated runs, this script retains existing roles and databases.

```bash
dc up -d
sudo timeout 120s bash -c '
  until docker compose exec -T postgres pg_isready -h 127.0.0.1 -U postgres; do
    sleep 2
  done
'
```

```bash
for app in metastore ranger airflow; do
  password_var="DB_PASSWORD_${app}"
  printf '%s\n' "${!password_var:?missing database password}" |
    dc exec -T postgres sh -ec '
      IFS= read -r APP_PASSWORD
      export APP_PASSWORD
      exec psql -X -v ON_ERROR_STOP=1 -U postgres -v app="$1" -f /opt/provision.sql
    ' sh "$app"
done
```

### Ozone

Dispatch the Ozone install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_ozone=true
```

The [Ozone playbook](deploy/ansible/install-ozone.yml) pins Apache Ozone 2.2.2 and deploys the [Ozone Compose role](deploy/compose/ozone/compose.yaml). It starts SCM first, waits for safe mode to end and for a healthy DataNode, then creates the S3-visible `warehouse` bucket if needed. It verifies the gateway by writing, reading and deleting a smoke object. The Compose role is based on the [pinned Apache example](https://github.com/apache/ozone-docker/blob/692de104d843bdd5a6ef4375979d2262932c6eea/docker-compose.yaml).

The isolated demo uses Ozone simple mode with an S3 endpoint at `http://dp-ozone:9878`. Clients sign requests with the `us-east-1` region and demo credentials. Network rules restrict gateway access to the Hive, Spark and Trino hosts.

### Hive Metastore and Spark with Iceberg

After PostgreSQL and Ozone pass their checks, set the [Spark catalog credentials](#data-product-quality-jobs) and dispatch the analytics install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_analytics=true
```

The [analytics playbook](deploy/ansible/install-analytics.yml) builds the [Hive 4.0.0 image](images/hive/Dockerfile) and [Spark 3.5.5 image](images/spark/Dockerfile) on their respective VMs from digest-pinned bases and checksum-verified JARs. Hive 4.0.0 provides the Thrift methods used by Spark's Iceberg client. Hive uses the existing `metastore` role and password in the dedicated `metastore_iceberg` database. The playbook initializes the schema only when PostgreSQL reports an empty database and checks the installed schema before starting Hive.

Spark uses Iceberg 1.8.1, the Hive Metastore catalog and Ozone S3 storage. The smoke check creates `lakehouse.install.allowed` with marker `42` and `lakehouse.install.restricted` with marker `7`. It reads both through Spark SQL, restarts the Spark container, then verifies both markers again in a new session.

### Ranger and Trino

After Hive and Spark pass their checks, dispatch the access-control install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_access=true
```

The [access playbook](deploy/ansible/install-access.yml) builds Ranger Admin 2.6.0 from the checksum-verified Apache distribution and deploys digest-pinned Trino 484. Ranger uses the existing PostgreSQL `ranger` database. The `DEMO_ACCESS_PASSWORDS` secret holds with `ranger_admin`, `ranger_tagsync`, `ranger_usersync`, `ranger_keyadmin`, `analyst` and `trino_shared_secret` keys.

Ranger registers `lakehouse-trino` and lets the analyst execute queries and select from `lakehouse.install.allowed`. A separate policy explicitly denies selection from `lakehouse.install.restricted`. Trino publishes HTTPS on port 8443 and uses the Hive catalog and Ozone warehouse. The smoke test expects marker `42` through authenticated Trino SQL and an explicit access denial on the restricted table.

### NiFi

Dispatch the NiFi install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_nifi=true
```

The `DEMO_NIFI_SECRETS` Secret Manager secret holds JSON with `admin_password` and `sensitive_props_key` keys, each 12 or more characters from `A-Za-z0-9_-`. Keep the sensitive-properties key stable for the lifetime of the NiFi volumes.

The [NiFi playbook](deploy/ansible/install-nifi.yml) pins NiFi 2.13.0 and deploys the [NiFi Compose role](deploy/compose/nifi/compose.yaml), with the UI bound to loopback. It waits for the single-user login, then [`smoke-flow.py`](deploy/compose/nifi/smoke-flow.py) uses the REST API to build a `GenerateFlowFile → PutFile` flow and run it once. The playbook searches NiFi's output directory and requires the run's unique marker. To use the UI, forward it with `ssh -N -L 8443:localhost:8443` through the Airflow jump host.

## Demo logins

Every app uses the same demo password. The playbooks set it directly and override the matching secrets, so the secrets only need to exist.

| App | Username | Password |
|---|---|---|
| Airflow | `admin` | `Admin1234567` |
| NiFi | `admin` | `Admin1234567` |
| Ranger | `admin` | `Admin1234567` |
| Trino | `analyst` | `Admin1234567` |

Hive and Ozone have no web login.

The Secret Manager secrets hold the same password (set 2026-12-06), so these also work:

| Credential | Value | Secret and key |
|---|---|---|
| Postgres roles `admin`, `metastore`, `ranger`, `airflow` | `Admin1234567` | `DEMO_DATABASE_PASSWORDS`, key of the same name |
| Ranger service users `keyadmin`, `tagsync`, `usersync` | `Admin1234567` | `DEMO_ACCESS_PASSWORDS`, keys `ranger_keyadmin`, `ranger_tagsync`, `ranger_usersync` |
| Airflow `admin` | `Admin1234567` | `DEMO_ACCESS_PASSWORDS`, key `airflow_admin` (added by hand, read only by data products) |
| Trino internal shared secret | `Admin1234567` | `DEMO_ACCESS_PASSWORDS`, key `trino_shared_secret` |
| NiFi sensitive properties key | `Admin1234567` | `DEMO_NIFI_SECRETS`, key `sensitive_props_key` |

Changing these secrets does not change a running platform. Postgres roles, Ranger's database and NiFi keep the values they were first created with, so run `destroy` then `deploy` for a clean start.

### Airflow

After PostgreSQL and Spark pass their checks, dispatch the Airflow install through the `demo` approval gate. It needs only the existing `DEMO_DATABASE_PASSWORDS` secret.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_airflow=true
```

The [Airflow playbook](deploy/ansible/install-airflow.yml) pins the Apache Airflow 3.3.2 image by digest, whose bundled SSH and PostgreSQL providers it checks. It generates the Fernet key, the JWT signing secret and a dedicated SSH key once on the Airflow host, and writes a protected `airflow.env` with the percent-encoded database URL. The [Compose role](deploy/compose/airflow/compose.yaml) runs the API server (bound to loopback), scheduler and DAG processor with the local executor.

On the Spark host it creates the `airflow-task` user. Its authorized key is restricted to one wrapper, run through a narrow `sudo` rule, that executes `spark-submit --version` in the Spark container. The playbook registers the `spark_ssh` connection with the Spark host key. It then checks the database, the scheduler heartbeat and the providers, and runs the [`spark_ssh_smoke`](deploy/compose/airflow/dags/spark_ssh_smoke.py) DAG, requiring a Spark version in its output.

### ODCS and ODPS validation

The [ODCS workflow](.github/workflows/odcs-validate.yml) runs on pull requests that change `contracts/` and needs no VMs or approval. [`odcs-validate.sh`](deploy/tests/odcs-validate.sh) fetches the pinned ODCS v3.0.2 JSON Schema, validates each `contracts/*.odcs.yaml` file, and requires a copy without `kind` to fail. [`telecom-install.odcs.yaml`](contracts/telecom-install.odcs.yaml) is the valid example. The same workflow validates each `contracts/*.odps.yaml` product against the pinned ODPS v1.1.0 schema through the same script and negative check, and [`telecom-install.odps.yaml`](contracts/telecom-install.odps.yaml) is its valid example, whose output port points at that contract.

### Warehouse browser and OpenMetadata

Apply the updated [bootstrap IAM module](infra/gcp/bootstrap/) with its existing state before the first platform deploy. The VM lifecycle condition now includes `dp-openmetadata`. Run **Demo platform → deploy** once to upgrade an existing stack. This adds one private `e2-standard-4` VM and an 80 GiB persistent disk. Budget for compute while running and disk while stopped.

In Cloud Shell, run `bash deploy/cloudshell/tunnels.sh`. Use Web Preview port **8090** to browse or download keys under `warehouse`. The signed S3 endpoint remains on 9878. Open OpenMetadata through a local tunnel, not Web Preview. The Web Preview's cookie forwarding to port 8090 is blocked by CORS and makes sign-in fail with a 302 and "An unexpected error occurred". Run this on your own machine, with `gcloud` authenticated to the demo project:

```bash
gcloud compute start-iap-tunnel dp-openmetadata 8585 --local-host-port=localhost:8585 --zone=europe-west1-b --project=lakehouse-data-platform
```

Then open `http://localhost:8585`. Sign in with one of the demo accounts below. All use the password `Admin1234567`.

| Account (`@open-metadata.org`) | Persona | Can do |
| --- | --- | --- |
| `om-admin` | Admin | Everything |
| `data-citizen` | Regular user | Read only |
| `data-product-owner` | Data Product Owner | Create data products and manage what they own. An admin must first create a domain, which every data product needs. |
| `data-governor` | Data Governor, Data Governance Office team | Data Steward edits, plus glossaries, classifications, tags and policies |

A stack that still has a `dp-catalog` VM cannot be upgraded in place: the new VM would get new keys that do not match the existing database. Run **Demo platform → destroy** (this erases all demo data), apply the bootstrap IAM module, then deploy.

Back up this directory alongside PostgreSQL. It holds the DB login, JWT signing keys, and Fernet encryption key.

The installer migrates a dedicated PostgreSQL database, starts OpenMetadata against private OpenSearch, and runs a one-shot Trino metadata scan with the existing Ranger analyst login. It checks search for `demo-trino.lakehouse.install.allowed`. Redeploy to refresh metadata. Start checks that the server and search are healthy before releasing Airflow.
### Data product quality jobs

Set the `DEMO_CATALOG_SECRETS` JSON Secret Manager secret with `OPENMETADATA_USER` and `OPENMETADATA_PASSWORD`. Use the active OpenMetadata login. For the existing OpenMetadata demo admin, use `om-admin@open-metadata.org` and `Admin1234567`. Spark stores these credentials in its root-only `/opt/platform/.env`.

If `dp-openmetadata-internal` was created by hand, import it once into the initialized demo Terraform state before applying any plan that adds the rule. Use the same project, state bucket, and input variables as the demo Terraform workflow.

```bash
terraform -chdir=infra/gcp import google_compute_firewall.openmetadata_internal \
  "projects/${TF_VAR_project}/global/firewalls/dp-openmetadata-internal"
```

With the catalog running, use `bootstrap-demo.yml` on `main` with `install_analytics=true` and `install_airflow=true` to refresh the Spark runner and SSH wrapper. From the Spark container, check a TCP connection to `dp-openmetadata.<suffix>:8585`, where `<suffix>` is `<zone>.c.<project>.internal`.

Trigger a product DAG. Check that `dq.bronze`, `dq.silver`, and `dq.gold` pass. Check the gold task log for `dq scores not pushed`, and the OpenMetadata gold table for a `Data quality:` line. Verify `dp_customer_profile`, `dp_network_usage`, `dp_billing_invoices`, and `dp_churn_risk` stay unpaused.

### Data product quality jobs with Atlas

Set the `DEMO_CATALOG_SECRETS` JSON Secret Manager secret with `CATALOG_USER`, `CATALOG_PASSWORD`, `OPENMETADATA_USER`, and `OPENMETADATA_PASSWORD`. Use the active Atlas and OpenMetadata logins. For the existing OpenMetadata demo admin, use `om-admin@open-metadata.org` and `Admin1234567`. Spark stores these credentials in its root-only `/opt/platform/.env`.

If `dp-openmetadata-internal` was created by hand, import it once into the initialized demo Terraform state before applying any plan that adds the rule. Use the same project, state bucket, and input variables as the demo Terraform workflow.

```bash
terraform -chdir=infra/gcp import google_compute_firewall.openmetadata_internal \
  "projects/${TF_VAR_project}/global/firewalls/dp-openmetadata-internal"
```

With the catalogs running, use `bootstrap-demo.yml` on `main` with `install_analytics=true` and `install_airflow=true` to refresh the Spark runner and SSH wrapper. From the Spark container, check TCP connections to `dp-atlas.<suffix>:21000` and `dp-openmetadata.<suffix>:8585`, where `<suffix>` is `<zone>.c.<project>.internal`.

Trigger a product DAG. Check that `dq.bronze`, `dq.silver`, and `dq.gold` pass. Check the gold task log for `dq scores not pushed`, the Atlas gold table for `dq_*` attributes, and the OpenMetadata gold table for a `Data quality:` line. Verify `dp_customer_profile`, `dp_network_usage`, `dp_billing_invoices`, and `dp_churn_risk` stay unpaused.

## 6. Deploy, stop, start and destroy

Dispatch [Demo platform](.github/workflows/platform.yml) from `main` once it is on the default branch. Each operation requires owner approval in the `demo` environment and shares the concurrency group used by provisioning and bootstrap.

| GitHub environment variable | Used for |
| --- | --- |
| `GCP_TERRAFORM_SERVICE_ACCOUNT` | Terraform plan and apply during deploy, plus the snapshots, VM and disk deletion on stop and the restore on start. Uses the [provisioner role](infra/gcp/iam/terraform-provisioner.yaml). Apply [infra/gcp/bootstrap](infra/gcp/bootstrap/main.tf) with owner credentials first so the role gains the snapshot and delete permissions. |
| `GCP_SERVICE_ACCOUNT` | Read and change the power state of the nine demo VMs. |
| `GCP_BOOTSTRAP_SERVICE_ACCOUNT` | Read Terraform outputs, look up the jump host, and manage per-run SSH ingress. Uses the [bootstrap role](infra/gcp/iam/bootstrap-firewall.yaml). |
| `GCP_DESTROY_SERVICE_ACCOUNT` | Clean up stale runner ingress in `dp-demo` and apply a Terraform destroy plan. Configure this separate identity with the [destroyer role](infra/gcp/iam/terraform-destroyer.yaml), read/write access to the state bucket, and the existing workload identity provider. |

Use the same project, zone, state bucket, SSH key and service secrets from steps 2–5. Run a successful `deploy` through this workflow before the first `start` so the NiFi deployment marker has been recorded.

```bash
gh workflow run platform.yml --ref main -f action=deploy
gh workflow run platform.yml --ref main -f action=stop
gh workflow run platform.yml --ref main -f action=start
gh workflow run platform.yml --ref main -f action=destroy
```

Dispatch one operation per milestone and wait for it to succeed before dispatching the next. `deploy` applies Terraform, starts any stopped VMs, bootstraps Docker, and installs and verifies the services in dependency order. `stop` stops the Compose services in reverse order, then stops the VMs with Airflow last so it can serve as the SSH jump host. It then snapshots the boot and data disk of every VM and waits until all snapshots are `READY`. Only then does Terraform delete the VMs and their disks (`vms_present=false`). If a snapshot fails or is not `READY` after 20 minutes, nothing is deleted. `start` recreates the VMs and disks from the newest complete snapshot set (`snapshot_stamp`) before it boots anything. Snapshots are named `dp-ROLE-boot-STAMP` and `dp-ROLE-data-STAMP` and carry the labels `dp_demo=true` and `dp_set=STAMP`. Each stop keeps the two newest complete sets and deletes the rest. `deploy` refuses to run when a deleted VM still has snapshots, because it would rebuild that VM empty and later stops would prune the snapshots. Use `start` to resume, or pass `-f fresh=true` to begin with empty disks. The guard covers this workflow only, not `terraform-demo.yml`. On resume, the jump host boots first. Each VM stage waits for its service checks before the next stage. Trino precedes catalog ingestion. Airflow scheduler starts last. Stop pauses enabled DAGs, waits for dispatched tasks to drain, then shuts down consumers before providers. Start restores DAGs paused by stop. A failed check halts later stages. Retry the same action after fixing the fault. While stopped, only the snapshots, the reserved internal addresses and the network stay billable. Restored disks load lazily from the snapshots, so the first reads after a start are slow.

A successful `start` verifies Spark and Trino can read marker `42`, Ranger explicitly denies the restricted table, and NiFi's output directory still contains the record recorded by deploy. It also renews Trino's certificate when it is within 30 days of expiry. `destroy` permanently deletes the managed demo infrastructure, the disk data and every `dp_demo` snapshot. It removes leftover runner SSH rules before deleting the VPC and checks that Terraform state is empty. The state bucket is kept for future deployments.

## Opening the apps from Cloud Shell

The VMs have no public access. In Cloud Shell, clone this repo once and add `bash ~/data-platform/deploy/cloudshell/tunnels.sh` to `~/.bashrc`. Every new Cloud Shell then opens an IAP tunnel to each service. The script prints the Web Preview ports for each UI. Your account needs `roles/iap.tunnelResourceAccessor` and `roles/compute.viewer`.

### Trust model

The `github` provider in pool `dp-github` admits any repo of GitHub owner `7272287` running on `main`. It grants no access by itself. A repo can use a service account only if that account has a `roles/iam.workloadIdentityUser` binding for the repo's immutable subject. This repo binds the `demo` environment subject of data-platform on `dp-github-deploy`; data products use the separate `dp-github-product` account, described in [Data product access](#data-product-access). The provider, pool and identities are defined in [infra/gcp/bootstrap](infra/gcp/bootstrap/main.tf).

To create the destroy identity from code, apply [infra/gcp/bootstrap](infra/gcp/bootstrap/main.tf) once with owner credentials, passing `project`, `state_bucket` and `workload_identity_member`. `imports.tf` there adopts the existing identities on the first apply, so read the plan before applying. Its state lives in the state bucket under `platform/bootstrap`, so initialise with `terraform init -backend-config="bucket=<state bucket>"`. Then set `GCP_DESTROY_SERVICE_ACCOUNT` to its `destroy_service_account` output.
