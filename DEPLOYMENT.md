# GCP deployment runbook

Use a GitHub-hosted Ubuntu runner, one Compute Engine VM per server role, and Docker Compose on each host. Run all Terraform commands through GitHub Actions. Run other repository commands at the checkout root. Commands labeled **host** run on the named VM.

## 1. Define the ten hosts

Save as `infra/gcp/hosts.tf`. These demo sizes assume one job at a time. The 30 GiB data disk on each host holds Docker images and volumes. Increase Atlas disk or memory if its backing services need more during cold start.

```hcl
locals {
  hosts = {
    postgres = "e2-small"
    kafka    = "e2-medium"
    ozone    = "e2-standard-2"
    hive     = "e2-medium"
    spark    = "e2-standard-2"
    ranger   = "e2-medium"
    trino    = "e2-standard-2"
    nifi     = "e2-medium"
    atlas    = "e2-standard-4"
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

The GitHub `demo` environment requires owner approval. Its Workload Identity Federation provider checks the immutable repository and owner IDs, the `main` branch, and the immutable subject for the `demo` environment. The state bucket is `gs://lakehouse-data-platform-tfstate-370806528729` in `europe-west1`. Terraform's GCS backend locks state automatically.

The GitHub lifecycle service account can access the state bucket and inspect, start, and stop the ten named demo VMs in `europe-west1-b`. Step 3 uses the separate account configured as `GCP_TERRAFORM_SERVICE_ACCOUNT`, with the existing workload identity provider and access to the state bucket. Its custom Compute role is defined in `infra/gcp/iam/terraform-provisioner.yaml`. Temporary firewall changes and destroy need separate authorization.

| Input | Example or purpose |
| --- | --- |
| `TF_VAR_project`, `TF_VAR_region`, `TF_VAR_zone` | Existing project, `europe-west1`, `europe-west1-b` |
| `TF_VAR_image` | Exact Ubuntu 24.04 Compute Engine image self-link |
| `TF_STATE_BUCKET` | GitHub environment variable containing the state bucket name |
| `SSH_PRIVATE_KEY` | Deployment key kept as a GitHub environment secret |
| `GOOGLE_APPLICATION_CREDENTIALS` | Runner path supplied by the existing GCP authentication step |
| Service secrets | PostgreSQL application passwords, NiFi sensitive-properties key, Trino TLS and password files, Ranger credentials, Airflow signing keys |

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
  for_each = local.hosts
  name     = "dp-${each.key}-data"
  type     = "pd-balanced"
  size     = 30
}
resource "google_compute_instance" "vm" {
  for_each     = local.hosts
  name         = "dp-${each.key}"
  machine_type = each.value
  tags         = ["dp-host", "dp-${each.key}"]
  metadata     = { ssh-keys = "deploy:${var.public_key}", block-project-ssh-keys = "TRUE" }
  boot_disk {
    initialize_params {
      image = var.image
      size  = 20
    }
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
    postgres = { from = ["airflow", "hive", "ranger"], to = ["postgres"], port = "5432" }
    kafka    = { from = ["nifi", "spark", "atlas"], to = ["kafka"], port = "9092" }
    s3       = { from = ["spark", "trino", "hive"], to = ["ozone"], port = "9878" }
    catalog  = { from = ["spark", "trino"], to = ["hive"], port = "9083" }
    policy   = { from = ["trino"], to = ["ranger"], port = "6080" }
    query    = { from = ["airflow"], to = ["trino"], port = "8443" }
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

Once the Terraform configuration and provider lockfile are on `main`, dispatch the GitHub Actions workflow to create the plan. The `demo` environment requires reviewer approval for both runs. Open the plan run summary and verify the resource changes before dispatching the apply with that run's ID. The workflow encrypts the saved plan with the `TF_PLAN_PASSPHRASE` environment secret and retains it for one day.

```bash
gh workflow run terraform-demo.yml --ref main
gh run list --workflow terraform-demo.yml --limit 1
gh workflow run terraform-demo.yml --ref main -f plan_run_id=PLAN_RUN_ID
```

## 4. Open the deployment connection and bootstrap Docker

After step 3 has provisioned the VMs and the bootstrap workflow is on `main`, dispatch [`bootstrap-demo.yml`](.github/workflows/bootstrap-demo.yml). The `demo` environment requires owner approval.

Configure `GCP_BOOTSTRAP_SERVICE_ACCOUNT` in the `demo` environment with the existing workload identity provider, read access to the Terraform state bucket, and the separately authorized Compute permissions in [`bootstrap-firewall.yaml`](infra/gcp/iam/bootstrap-firewall.yaml). The workflow also uses the existing `GCP_PROJECT`, `GCP_ZONE`, `TF_STATE_BUCKET`, and `SSH_PRIVATE_KEY` configuration.

```bash
gh workflow run bootstrap-demo.yml --ref main
gh run list --workflow bootstrap-demo.yml --limit 1
```

On each fresh runner, [`deploy/bootstrap.sh`](deploy/bootstrap.sh) reads Terraform's private IPs and looks up Airflow's current public IP. It opens TCP 22 to Airflow from the runner's public IPv4 address only, uses Airflow as the jump host, and removes the rule on exit. SSH trusts the first connection within that run. If a job was forcibly terminated, check for its `dp-runner-RUN_ID-RUN_ATTEMPT` rule and arrange authorized cleanup.

The [bootstrap playbook](deploy/ansible/bootstrap.yml) checks the attached disk before formatting, mounts it at `/srv/platform`, and verifies Docker uses `/srv/platform/docker` and can run Compose v2.

## 5. Install and check the services

Once the bootstrap workflow is on `main`, install and verify PostgreSQL and Kafka through the existing `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_core=true
```

The `demo` environment uses a `DEMO_DATABASE_PASSWORDS` JSON secret with `admin`, `metastore`, `ranger` and `airflow` keys and a `KAFKA_CLUSTER_ID` variable. Keep the secret and cluster ID stable for the lifetime of their data volumes. The [installation playbook](deploy/ansible/install-core.yml) pins the images, verifies each application database login and checks the Kafka installation topic.

Prepare each role's `compose.yaml` and related files under `deploy/compose/<role>/`. Copy the role's files to the corresponding host's `/opt/platform` directory and deploy secrets separately as protected files using Ansible Vault or GitHub environment secrets.

Use the actual GCE VM names (`dp-kafka`, `dp-hive`, and so on). For zonal DNS, use `dp-ROLE.ZONE.c.PROJECT.internal` where a container needs a fully qualified name, or render Compose `extra_hosts` entries from Terraform's `private_ips`. Use the same names in Kafka advertisements and TLS certificates.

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

### Kafka

Copy the [Kafka role files](deploy/compose/kafka/) to the host. Generate the KRaft cluster ID once with `docker run --rm --entrypoint /opt/kafka/bin/kafka-storage.sh "$KAFKA_IMAGE" random-uuid`. Persist `KAFKA_CLUSTER_ID` and `KAFKA_IMAGE` in `.env`. Set `KAFKA_HOSTNAME` to the zonal DNS name if clients require it, and use the same hostname in NiFi.

**Kafka host.** Create the installation topic. A producer on the NiFi VM will exercise the advertised listener.

```bash
dc up -d
sudo timeout 120s bash -c '
  until docker compose exec -T kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 --list; do
    sleep 2
  done
'
dc exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
  --create --if-not-exists --topic install-smoke --partitions 1 --replication-factor 1
```

### Ozone

Dispatch the Ozone install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_ozone=true
```

The [Ozone playbook](deploy/ansible/install-ozone.yml) pins Apache Ozone 2.2.2 and deploys the [Ozone Compose role](deploy/compose/ozone/compose.yaml). It starts SCM first, waits for safe mode to end and for a healthy DataNode, then creates the S3-visible `warehouse` bucket if needed. It verifies the gateway by writing, reading and deleting a smoke object. The Compose role is based on the [pinned Apache example](https://github.com/apache/ozone-docker/blob/692de104d843bdd5a6ef4375979d2262932c6eea/docker-compose.yaml).

The isolated demo uses Ozone simple mode with an S3 endpoint at `http://dp-ozone:9878`. Clients sign requests with the `us-east-1` region and demo credentials. Network rules restrict gateway access to the Hive, Spark and Trino hosts.

### Hive Metastore and Spark with Iceberg

After PostgreSQL and Ozone pass their checks, dispatch the analytics install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_analytics=true
```

The [analytics playbook](deploy/ansible/install-analytics.yml) builds the [Hive 4.0.0 image](images/hive/Dockerfile) and [Spark 3.5.5 image](images/spark/Dockerfile) on their respective VMs from digest-pinned bases and checksum-verified JARs. Hive 4.0.0 provides the Thrift methods used by Spark's Iceberg client. Hive uses the existing `metastore` role and password in the dedicated `metastore_iceberg` database. The playbook initializes the schema only when PostgreSQL reports an empty database and checks the installed schema before starting Hive.

Spark uses Iceberg 1.8.1, the Hive Metastore catalog and Ozone S3 storage. The smoke check creates `telecom.install.allowed` with marker `42` and `telecom.install.restricted` with marker `7`. It reads both through Spark SQL, restarts the Spark container, then verifies both markers again in a new session.

### Ranger and Trino

After Hive and Spark pass their checks, dispatch the access-control install through the `demo` approval gate.

```bash
gh workflow run bootstrap-demo.yml --ref main -f install_access=true
```

The [access playbook](deploy/ansible/install-access.yml) builds Ranger Admin 2.6.0 from the checksum-verified Apache distribution and deploys digest-pinned Trino 484. Ranger uses the existing PostgreSQL `ranger` database. The `demo` environment uses `DEMO_ACCESS_PASSWORDS` with `ranger_admin`, `ranger_tagsync`, `ranger_usersync`, `ranger_keyadmin`, `analyst` and `trino_shared_secret` keys.

Ranger registers `telecom-trino` and lets the analyst execute queries and select from `telecom.install.allowed`. A separate policy explicitly denies selection from `telecom.install.restricted`. Trino publishes HTTPS on port 8443 and uses the Hive catalog and Ozone warehouse. The smoke test expects marker `42` through authenticated Trino SQL and an explicit access denial on the restricted table.

### NiFi

Use the official `apache/nifi` image. Example Compose file for the NiFi VM. Store the login password and sensitive-properties key in the role's protected environment file. Keep the key stable across container replacement.

```yaml
services:
  nifi:
    image: ${NIFI_IMAGE:?required}
    restart: unless-stopped
    ports: ["127.0.0.1:8443:8443"]
    environment:
      SINGLE_USER_CREDENTIALS_USERNAME: demo-admin
      SINGLE_USER_CREDENTIALS_PASSWORD: ${NIFI_PASSWORD:?required}
      NIFI_SENSITIVE_PROPS_KEY: ${NIFI_KEY:?required}
      NIFI_WEB_PROXY_HOST: localhost:8443
    volumes:
      - conf:/opt/nifi/nifi-current/conf
      - state:/opt/nifi/nifi-current/state
      - flowfile:/opt/nifi/nifi-current/flowfile_repository
      - content:/opt/nifi/nifi-current/content_repository
      - provenance:/opt/nifi/nifi-current/provenance_repository
      - database:/opt/nifi/nifi-current/database_repository
volumes:
  conf: {}
  state: {}
  flowfile: {}
  content: {}
  provenance: {}
  database: {}
```

**NiFi host.** `dc up -d nifi`. From an authorized SSH client with the jump configuration from step 4, forward the UI. Sign in, add a stopped `GenerateFlowFile → PublishKafka` flow, set its broker to `dp-kafka:9092` (or the configured Kafka hostname and port), set its topic to `install-smoke`, then run the generator once. For NiFi releases using Kafka controller services, configure the broker on the controller service and enable it first.

```bash
ssh -N -L 8443:localhost:8443 "$(jq -r .nifi "$RUNNER_TEMP/ips.json")"
```

**Kafka host.** Read the generated record and verify the payload.

```bash
dc exec -T kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic install-smoke --from-beginning \
  --max-messages 1 --timeout-ms 30000
```

### Atlas

Build the Apache Atlas 2.4.0 distribution with its embedded HBase and Solr profiles using the release-supported Maven and JDK. Package that distribution in a Linux image with the matching JRE, Bash, Python 3, `ps`, `hostname` and `tar`. The embedded services run on the Atlas VM. [Apache Atlas release source](https://github.com/apache/atlas/tree/release-2.4.0)

```bash
git clone --depth 1 --branch release-2.4.0 https://github.com/apache/atlas.git "$RUNNER_TEMP/atlas"
(cd "$RUNNER_TEMP/atlas" && mvn -Pdist,embedded-hbase-solr -DskipTests clean package)
mkdir -p images/atlas
cp "$RUNNER_TEMP/atlas/distro/target/apache-atlas-2.4.0-server.tar.gz" images/atlas/
```

Example runtime Dockerfile. Atlas initializes the embedded stores using the packaged configuration. Mount persistent volumes at the configured HBase root, ZooKeeper data, Solr data and Atlas data paths. Inspect the built release configs to identify paths relative to the distribution before choosing volume targets.

```dockerfile
FROM eclipse-temurin:8-jdk-jammy
RUN apt-get update && apt-get install -y --no-install-recommends python3 procps hostname lsof curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/atlas
COPY apache-atlas-2.4.0-server.tar.gz /tmp/atlas.tgz
RUN tar -xzf /tmp/atlas.tgz --strip-components=1 && rm /tmp/atlas.tgz
ENV MANAGE_LOCAL_HBASE=true MANAGE_LOCAL_SOLR=true
CMD ["bash","-ec","python3 bin/atlas_start.py && exec tail --pid=$(cat logs/atlas.pid) -f /dev/null"]
```

A simple demo layout persists the full installed distribution as a Docker volume. On first creation Docker copies the installed distribution into that volume. Keep embedded data directories under it and use the same image digest on restart. Mount the edited release configuration file over the copy.

```yaml
services:
  atlas:
    image: ${ATLAS_IMAGE:?required}
    restart: unless-stopped
    ports: ["127.0.0.1:21000:21000"]
    volumes:
      - atlas-home:/opt/atlas
      - ./atlas-application.properties:/opt/atlas/conf/atlas-application.properties:ro
volumes:
  atlas-home: {}
```

Set `atlas.kafka.bootstrap.servers=dp-kafka:9092` (or the configured Kafka hostname and port) and `atlas.notification.embedded=false` in `conf/atlas-application.properties`. Keep the remaining packaged settings. For a single Kafka broker, create the required notification topics with replication factor one. On the **Kafka host**:

```bash
for topic in ATLAS_HOOK ATLAS_ENTITIES; do
  dc exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
    --create --if-not-exists --topic "$topic" --partitions 1 --replication-factor 1
done
```

**Atlas host.** Bind the API port to loopback for administration through SSH. On first installation, create a dataset using an authenticated Atlas REST call, retain its GUID, and read it again after a stop/start.

```bash
dc up -d atlas
api=http://localhost:21000/api/atlas/v2
guid=$(curl -fsS -u "$ATLAS_USER:$ATLAS_PASSWORD" -H 'Content-Type: application/json' \
  -d '{"entity":{"guid":"-1","typeName":"DataSet","attributes":{"qualifiedName":"install-smoke@demo","name":"install-smoke"}}}' \
  "$api/entity" | jq -er '.guidAssignments["-1"] // empty' )
curl -fsS -u "$ATLAS_USER:$ATLAS_PASSWORD" "$api/entity/guid/$guid"
```

### Airflow, ODCS and ODPS validation

Start from the Apache Airflow 3 image with compatible PostgreSQL and SSH providers installed using the exact Airflow release constraints. Example Compose file. Have the runner distribute a protected `airflow.env` file shared by these containers. Percent-encode special characters in the PostgreSQL URL password.

```yaml
x-runtime: &runtime
  image: ${AIRFLOW_IMAGE:?required}
  env_file: airflow.env
  restart: unless-stopped
  volumes: ["aflogs:/opt/airflow/logs", "./dags:/opt/airflow/dags:ro"]
services:
  api:
    <<: *runtime
    command: api-server
    ports: ["127.0.0.1:8080:8080"]
  scheduler:
    <<: *runtime
    command: scheduler
  processor:
    <<: *runtime
    command: dag-processor
volumes:
  aflogs: {}
```

```dotenv
AIRFLOW__CORE__EXECUTOR=LocalExecutor
AIRFLOW__CORE__PARALLELISM=1
AIRFLOW__CORE__LOAD_EXAMPLES=False
AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=postgresql+psycopg2://airflow:<encoded-password>@dp-postgres:5432/airflow
AIRFLOW__API_AUTH__JWT_SECRET=<shared-random-signing-secret>
AIRFLOW__CORE__FERNET_KEY=<stable-fernet-key>
AIRFLOW__CORE__EXECUTION_API_SERVER_URL=http://api:8080/execution/
```

**Airflow host.** Run migrations before the services. Provide the Airflow task user a dedicated SSH key, a verified Spark host key and restricted access to a Spark-side wrapper that executes `docker compose exec -T spark /opt/spark/bin/spark-submit --version`. Register the SSH connection and test an `SSHOperator` task against it.

```bash
dc run --rm api db migrate
dc up -d api scheduler processor
dc exec -T scheduler airflow db check
dc exec -T scheduler airflow jobs check --job-type SchedulerJob --allow-multiple
dc exec -T scheduler airflow providers list | grep -E 'ssh|postgres'
```

**Runner.** ODCS (data contract) and ODPS (data product) are specifications. Fetch each pinned release's schema and install the validator in the CI environment. This check accepts an ODCS contract path and an ODPS product path, and reports JSON Schema violations for each. Use a known-valid example from the same release and a copy with its required `kind` field removed for the negative test. An ODPS product refers to its contracts, so validate the contract files first.

```bash
python3 -m venv "$RUNNER_TEMP/odcs"
"$RUNNER_TEMP/odcs/bin/pip" install 'jsonschema==4.25.1' 'PyYAML==6.0.2'
curl -fsSL https://raw.githubusercontent.com/bitol-io/open-data-contract-standard/v3.0.2/schema/odcs-json-schema-v3.0.2.json \
  -o contracts/odcs.schema.json
curl -fsSL https://raw.githubusercontent.com/bitol-io/open-data-product-standard/v1.1.0/schema/odps-json-schema-v1.1.0.json \
  -o contracts/odps.schema.json
"$RUNNER_TEMP/odcs/bin/python" - contracts/odcs.schema.json "$CONTRACT_PATH" contracts/odps.schema.json "$PRODUCT_PATH" <<'PY'
import json, sys, yaml
from jsonschema.validators import validator_for
for schema_path, doc_path in zip(sys.argv[1::2], sys.argv[2::2]):
    schema = json.load(open(schema_path))
    cls = validator_for(schema)
    cls.check_schema(schema)
    v = cls(schema)
    doc = yaml.safe_load(open(doc_path))
    v.validate(doc)
    assert not v.is_valid({k: value for k, value in doc.items() if k != "kind"})
PY
```

## 6. Deploy, stop, start and destroy

Use one manual Actions workflow with four choices. This keeps the approval environment and concurrency lock common to every operation. Save the YAML in `.github/workflows/platform.yml` once the configuration and scripts described here have been materialized. Put the step 2 runner setup into the job, supply the environment inputs from step 2, and use your existing runner authentication step before invoking the operation. Fresh runners always need `terraform init`.

```yaml
name: Demo platform
on:
  workflow_dispatch:
    inputs:
      action:
        type: choice
        required: true
        options: [deploy, stop, start, destroy]
concurrency:
  group: data-platform-demo
  cancel-in-progress: false
jobs:
  platform:
    runs-on: ubuntu-24.04
    environment: demo
    permissions:
      contents: read
      id-token: write
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_wrapper: false
      - uses: google-github-actions/auth@v3
        with:
          workload_identity_provider: ${{ vars.GCP_WORKLOAD_IDENTITY_PROVIDER }}
          service_account: ${{ vars.GCP_SERVICE_ACCOUNT }}
      - uses: google-github-actions/setup-gcloud@v3
      - name: Install deployment tools
        run: |
          sudo apt-get update
          sudo apt-get install -y ansible-core openssh-client jq python3-yaml
      - name: Run selected operation
        env:
          ACTION: ${{ inputs.action }}
          SSH_PRIVATE_KEY: ${{ secrets.SSH_PRIVATE_KEY }}
          TF_VAR_project: ${{ vars.GCP_PROJECT }}
          TF_VAR_region: ${{ vars.GCP_REGION }}
          TF_VAR_zone: ${{ vars.GCP_ZONE }}
          TF_STATE_BUCKET: ${{ vars.TF_STATE_BUCKET }}
          TF_VAR_image: ${{ vars.GCE_IMAGE }}
        run: bash deploy/lifecycle.sh "$ACTION"
```

For `deploy/lifecycle.sh`, run step 2's input setup and initialize Terraform first. For **deploy**, apply step 3, open SSH, deploy the role files with step 4, and do step 5's database initialization before launching dependent services. For **start**, start the VMs before opening SSH. Start and stop containers in dependency order. For **destroy**, clean up any leftover temporary SSH rules belonging to this deployment before deleting its VPC. Keep the remote Terraform backend.

```bash
set -euo pipefail
tf() { terraform -chdir=infra/gcp "$@"; }
tf init -input=false -backend-config="bucket=$TF_STATE_BUCKET"
roles=(postgres kafka ozone hive spark ranger trino nifi atlas airflow)
vms=()
for role in "${roles[@]}"; do vms+=("dp-$role"); done

case "${1:?choose deploy, stop, start, or destroy}" in
  deploy)
    tf validate
    tf plan -input=false -out=tfplan
    tf apply -input=false tfplan
    ;;
  start)
    gcloud compute instances start "${vms[@]}" --project="$TF_VAR_project" --zone="$TF_VAR_zone"
    ;;
  stop) ;;
  destroy)
    tf plan -destroy -input=false -out=destroy.tfplan
    tf show -no-color destroy.tfplan
    tf apply -input=false destroy.tfplan
    exit 0
    ;;
  *) exit 2 ;;
esac

# Set up temporary runner SSH access and the inventory as in deploy/bootstrap.sh.
```

After inventory and SSH setup, the lifecycle script continues with the following commands. Wrap the per-service setup and readiness commands in step 5 as Ansible tasks before enabling unattended deployment. In particular, a successful `compose up` alone does not establish database, broker, or API readiness.

```bash
compose_on() {
  ansible "$1" -b -m command -a "chdir=/opt/platform docker compose $2"
}
if [[ "$1" == stop ]]; then
  for ((i=${#roles[@]}-1; i>=0; i--)); do
    compose_on "${roles[i]}" 'stop --timeout 90'
  done
  gcloud compute instances stop "${vms[@]}" --project="$TF_VAR_project" --zone="$TF_VAR_zone"
else
  ansible-playbook deploy/ansible/bootstrap.yml
  for role in "${roles[@]}"; do
    compose_on "$role" 'config --quiet'
    compose_on "$role" 'up -d'
    # Run this role's initialization (first deploy) and readiness check (every start).
  done
fi
```

When the workflow is installed, dispatch **one operation per demo milestone**. Stop retains billable disks and networking. Destroy deletes the demo infrastructure and the data on its managed disks.

```bash
gh workflow run platform.yml -f action=deploy
# After the demo, retain state for a restart:
gh workflow run platform.yml -f action=stop
# At the next demo:
gh workflow run platform.yml -f action=start
# When the demo data can be discarded:
gh workflow run platform.yml -f action=destroy
```

Acceptance checks after start are the Spark marker `42`, the same marker through Trino, an explicit Ranger denial on the restricted table, the retained Kafka record and the Atlas dataset lookup. After destroy, `terraform -chdir=infra/gcp state list` should be empty.
