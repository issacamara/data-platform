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

On **each fresh runner** that needs SSH, regenerate the inventory and open a temporary firewall rule for that runner's public IP. Execute the following in one Bash process with the deployment commands, or use an Actions cleanup step with `if: always()`. Delete a stale runner-specific rule if its job was forcibly interrupted.

```bash
rule="dp-runner-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
runner_ip=$(curl -4fsS https://api.ipify.org)
python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$runner_ip"
gcloud compute firewall-rules create "$rule" --project="$TF_VAR_project" \
  --network=dp-demo --direction=INGRESS --allow=tcp:22 \
  --source-ranges="$runner_ip/32" --target-tags=dp-airflow
trap 'gcloud compute firewall-rules delete "$rule" --project="$TF_VAR_project" --quiet' EXIT
tf output -json private_ips > "$RUNNER_TEMP/ips.json"
jump=$(gcloud compute instances describe dp-airflow --zone="$TF_VAR_zone" \
  --project="$TF_VAR_project" --format='get(networkInterfaces[0].accessConfigs[0].natIP)')
export ANSIBLE_INVENTORY="$RUNNER_TEMP/inventory.ini"
{
  echo '[platform]'
  jq -r 'to_entries[] | "\(.key) ansible_host=\(.value)"' "$RUNNER_TEMP/ips.json" |
    sed "s/^airflow ansible_host=.*/airflow ansible_host=$jump/"
} > "$ANSIBLE_INVENTORY"
cat > ~/.ssh/config <<EOF
Host *
  User deploy
  IdentityFile ~/.ssh/demo
  IdentitiesOnly yes
  StrictHostKeyChecking accept-new
Host 10.42.0.*
  ProxyJump deploy@$jump
EOF
chmod 600 ~/.ssh/config
ansible platform -m wait_for_connection -a 'timeout=300'
```

This uses trust on first SSH connection on the ephemeral runner. To use pinned host identities, distribute the verified host keys or a host CA to the runner.

Save the following as `deploy/ansible/bootstrap.yml`. It mounts the data disk before installing Docker. Docker named volumes then live on that disk. The blank-disk check deliberately stops on existing partitions or an unexpected signature.

```yaml
- hosts: platform
  become: true
  tasks:
    - name: Mount the persistent data disk
      ansible.builtin.shell: |
        set -eu
        dev=/dev/disk/by-id/google-platform-data
        test -b "$dev"
        fs=$(lsblk -dnro FSTYPE "$dev")
        if [ -z "$fs" ]; then
          test "$(lsblk -nro TYPE "$dev" | wc -l)" -eq 1
          test -z "$(wipefs -n --noheadings -o TYPE "$dev")"
          mkfs.ext4 "$dev"
        else
          test "$fs" = ext4
        fi
        uuid=$(blkid -s UUID -o value "$dev")
        mkdir -p /srv/platform
        if ! findmnt --fstab --mountpoint /srv/platform >/dev/null; then
          echo "UUID=$uuid /srv/platform ext4 defaults 0 2" >> /etc/fstab
        fi
        mountpoint -q /srv/platform || mount /srv/platform
        test "$(findmnt -no UUID /srv/platform)" = "$uuid"
    - name: Set Docker data directory before first startup
      ansible.builtin.file:
        path: /etc/docker
        state: directory
    - ansible.builtin.copy:
        dest: /etc/docker/daemon.json
        content: '{"data-root":"/srv/platform/docker"}'
    - name: Install Ubuntu Docker and Compose v2 packages
      ansible.builtin.apt:
        name: [docker.io, docker-compose-v2]
        update_cache: true
    - ansible.builtin.systemd_service:
        name: docker
        enabled: true
        state: started
    - name: Verify the live Docker data directory
      ansible.builtin.shell: docker info --format '{{ "{{.DockerRootDir}}" }}' | grep -Fx /srv/platform/docker
    - ansible.builtin.file:
        path: /opt/platform
        state: directory
    - name: Install the role's Compose files
      ansible.builtin.copy:
        src: "../compose/{{ inventory_hostname }}/"
        dest: /opt/platform/
```

Use GCE internal DNS with the actual VM names (`dp-kafka`, `dp-hive`, and so on). Where the container resolver requires a fully qualified name, use `dp-ROLE.ZONE.c.PROJECT.internal` for zonal DNS, or render Compose `extra_hosts` entries from `private_ips`. Use the same names in Kafka advertisements and TLS certificates.

```bash
ansible-playbook deploy/ansible/bootstrap.yml
ansible platform -b -m command -a 'docker compose version'
```

## 5. Install and check the services

Prepare the following files under `deploy/compose/<role>/` **before** running bootstrap. Each directory gets a `compose.yaml`. Deploy role-specific secrets as protected files to `/opt/platform` separately, using Ansible Vault or GitHub environment secrets. Run host commands in `/opt/platform` with Docker privileges. Throughout this section, `dc` means:

```bash
cd /opt/platform
dc() { sudo docker compose "$@"; }
```

Use named volumes for state, declare them at the top level of each Compose file, and set the image references in each host's `.env` to the selected digest. Mount config files at the image paths named below. Pin images as a compatible set and qualify the set with the smoke tests before using it for a demo.

### PostgreSQL

Example `deploy/compose/postgres/compose.yaml` for PostgreSQL 16. Mount a root-provisioned password file readable by the image's database user.

```yaml
services:
  postgres:
    image: ${POSTGRES_IMAGE:?select PostgreSQL 16 digest}
    restart: unless-stopped
    ports: ["5432:5432"]
    environment:
      POSTGRES_PASSWORD_FILE: /run/secrets/pg_admin
    secrets: [pg_admin]
    volumes: ["pgdata:/var/lib/postgresql/data"]
secrets:
  pg_admin:
    file: ./pg_admin
volumes:
  pgdata: {}
```

**Postgres host.** Start the server and provision the three databases. Provide the three application passwords through protected inputs. On repeated runs, this script retains existing roles and databases.

```bash
dc up -d
until dc exec -T postgres pg_isready -U postgres; do sleep 2; done
```

Save the SQL as `provision.sql` on the Postgres host.

```sql
\getenv pass APP_PASSWORD
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app', :'pass')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'app') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'app', :'app')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'app') \gexec
```

```bash
dc cp provision.sql postgres:/tmp/provision.sql
for app in metastore ranger airflow; do
  password_var="DB_PASSWORD_${app}"
  printf '%s\n' "${!password_var:?missing database password}" |
    dc exec -T postgres sh -ec '
      IFS= read -r APP_PASSWORD
      export APP_PASSWORD
      exec psql -X -v ON_ERROR_STOP=1 -U postgres -v app="$1" -f /tmp/provision.sql
    ' sh "$app"
done
```

### Kafka

Use the Apache Kafka image with its KRaft entry point. Generate the cluster ID once with `docker run --rm --entrypoint /opt/kafka/bin/kafka-storage.sh "$KAFKA_IMAGE" random-uuid` and persist it in the role's environment.

```yaml
services:
  kafka:
    image: ${KAFKA_IMAGE:?required}
    restart: unless-stopped
    ports: ["9092:9092"]
    environment:
      CLUSTER_ID: ${KAFKA_CLUSTER_ID:?required}
      KAFKA_NODE_ID: 1
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@localhost:9093
      KAFKA_LISTENERS: INTERNAL://:9092,CONTROLLER://:9093
      KAFKA_ADVERTISED_LISTENERS: INTERNAL://dp-kafka:9092
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT
      KAFKA_INTER_BROKER_LISTENER_NAME: INTERNAL
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: 1
      KAFKA_LOG_DIRS: /var/lib/kafka/data
    volumes: ["broker:/var/lib/kafka/data"]
volumes:
  broker: {}
```

**Kafka host.** Create the installation topic. A producer on the NiFi VM will exercise the advertised listener.

```bash
dc up -d
dc exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
  --create --if-not-exists --topic install-smoke --partitions 1 --replication-factor 1
```

### Ozone

Vendor the [Apache Ozone Compose example](https://github.com/apache/ozone-docker/blob/latest/docker-compose.yaml) at a reviewed commit. Keep the single-node replication setting, initialization markers and service commands. Persist each daemon's entire `/data` directory. On the **runner**, generate a single Compose file with this command (`python3-yaml` supplies PyYAML).

```bash
: "${OZONE_COMMIT:?set the reviewed ozone-docker commit SHA}"
curl -fsSL "https://raw.githubusercontent.com/apache/ozone-docker/$OZONE_COMMIT/docker-compose.yaml" \
  -o "$RUNNER_TEMP/ozone.yaml"
python3 - "$RUNNER_TEMP/ozone.yaml" > deploy/compose/ozone/compose.yaml <<'PY'
import sys, yaml
source = yaml.safe_load(open(sys.argv[1]))
services, volumes = {}, {}
for name in ("scm", "om", "datanode", "s3g"):
    service = source["services"][name].copy()
    service["image"] = "${OZONE_IMAGE:?required}"
    service.pop("ports", None)
    service["restart"] = "unless-stopped"
    if name == "s3g":
        service["ports"] = ["9878:9878"]
    else:
        volume = f"{name}-data"
        volumes[volume] = {}
        service["volumes"] = [f"{volume}:/data"]
    services[name] = service
print(yaml.safe_dump({"services": services, "volumes": volumes}))
PY
```

**Ozone host.** Start SCM first, then OM, DataNode and gateway. Wait for one healthy DataNode and for SCM to exit safe mode. Create the S3-visible bucket once. The isolated demo uses Ozone simple mode. Configure a consistent demo S3 client access ID, secret and region for request signing. Network rules restrict gateway access.

```bash
dc up -d scm
dc up -d om datanode s3g
dc exec -T scm ozone admin datanode list
dc exec -T scm ozone admin safemode status
dc exec -T om ozone sh bucket info /s3v/warehouse ||
  dc exec -T om ozone sh bucket create /s3v/warehouse
```

### Hive Metastore and Spark with Iceberg

For Hive, extend `apache/hive` with a PostgreSQL JDBC JAR in `/opt/hive/lib`. Include the matching Hadoop S3A connector and AWS SDK dependencies for Hive's Hadoop version. Configure `hive-site.xml` with these properties and mount it under `/opt/hive/conf/`. Render passwords from protected inputs. Configure Hive's Hadoop filesystem alias for the same `s3://` locations that Spark creates.

```properties
javax.jdo.option.ConnectionURL=jdbc:postgresql://dp-postgres:5432/metastore
javax.jdo.option.ConnectionDriverName=org.postgresql.Driver
javax.jdo.option.ConnectionUserName=metastore
javax.jdo.option.ConnectionPassword=<metastore database password>
hive.metastore.warehouse.dir=s3://warehouse/
fs.s3.impl=org.apache.hadoop.fs.s3a.S3AFileSystem
fs.s3a.endpoint=http://dp-ozone:9878
fs.s3a.path.style.access=true
fs.s3a.connection.ssl.enabled=false
fs.s3a.access.key=<demo S3 access ID>
fs.s3a.secret.key=<demo S3 secret>
```

Example Hive service. On a blank database, initialize the schema once and inspect it before starting the service. On subsequent deployments, use `-info` to verify the schema version.

```yaml
services:
  hive:
    image: ${HIVE_IMAGE:?required}
    restart: unless-stopped
    environment: {SERVICE_NAME: metastore, DB_DRIVER: postgres, IS_RESUME: "true"}
    volumes: ["./hive-site.xml:/opt/hive/conf/hive-site.xml:ro"]
    ports: ["9083:9083"]
```

```bash
dc run --rm --entrypoint /opt/hive/bin/schematool hive -dbType postgres -initSchema
dc run --rm --entrypoint /opt/hive/bin/schematool hive -dbType postgres -info
dc up -d hive
```

For Spark, match the Spark minor version and Scala binary version in both Maven coordinates. Example candidate set for Spark 3.5.5 with Scala 2.12 and Iceberg 1.8.1. Fetch the complete runtime dependencies during the image build. Use the resulting image in the Spark Compose service. The job runner can stay idle with `command: ["sleep", "infinity"]`.

```dockerfile
FROM apache/spark:3.5.5
USER root
RUN mkdir -p /opt/spark/ivy && chown 185:0 /opt/spark/ivy
USER 185
RUN /opt/spark/bin/spark-sql --master 'local[1]' \
    --conf spark.jars.ivy=/opt/spark/ivy \
    --packages org.apache.iceberg:iceberg-spark-runtime-3.5_2.12:1.8.1,org.apache.iceberg:iceberg-aws-bundle:1.8.1,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.5 \
    -e 'SELECT 1'
```

Mount `spark-defaults.conf` at `/opt/spark/conf/spark-defaults.conf`. Pass `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_REGION=us-east-1` into the Spark container. Set the Ivy directory and packages to the same values used during the build.

```properties
spark.master local[2]
spark.jars.ivy /opt/spark/ivy
spark.jars.packages org.apache.iceberg:iceberg-spark-runtime-3.5_2.12:1.8.1,org.apache.iceberg:iceberg-aws-bundle:1.8.1,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.5
spark.sql.extensions org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions
spark.sql.catalog.telecom org.apache.iceberg.spark.SparkCatalog
spark.sql.catalog.telecom.type hive
spark.sql.catalog.telecom.uri thrift://dp-hive:9083
spark.sql.catalog.telecom.warehouse s3://warehouse/
spark.sql.catalog.telecom.io-impl org.apache.iceberg.aws.s3.S3FileIO
spark.sql.catalog.telecom.s3.endpoint http://dp-ozone:9878
spark.sql.catalog.telecom.s3.path-style-access true
```

Save as `deploy/compose/spark/compose.yaml`.

```yaml
services:
  spark:
    image: ${SPARK_IMAGE:?required}
    restart: unless-stopped
    command: ["sleep", "infinity"]
    env_file: spark.env
    volumes: ["./spark-defaults.conf:/opt/spark/conf/spark-defaults.conf:ro"]
```

**Spark host.** The two independent sessions must return the same marker after restart.

```bash
dc up -d spark
dc exec -T spark /opt/spark/bin/spark-sql -e "
CREATE NAMESPACE IF NOT EXISTS telecom.install;
CREATE TABLE IF NOT EXISTS telecom.install.allowed USING iceberg AS SELECT 42 AS marker;
CREATE TABLE IF NOT EXISTS telecom.install.restricted USING iceberg AS SELECT 7 AS marker;"
dc exec -T spark /opt/spark/bin/spark-sql -e 'SELECT marker FROM telecom.install.allowed'
```

### Ranger and Trino

Build the Ranger Admin image from the Apache release on an amd64 build machine. The release build requires Maven and its supported JDK. Its Docker build files supply the PostgreSQL driver. Replace the sample installation properties with deployment values at runtime. [Apache Ranger Docker build](https://github.com/apache/ranger/blob/release-ranger-2.6.0/dev-support/ranger-docker/README.md)

```bash
git clone --depth 1 --branch release-ranger-2.6.0 https://github.com/apache/ranger.git "$RUNNER_TEMP/ranger"
(
  cd "$RUNNER_TEMP/ranger"
  mvn clean package -DskipTests
  cd dev-support/ranger-docker
  mkdir -p dist
  cp ../../target/ranger-*-admin.tar.gz ../../target/version dist/
  ./download-archives.sh
  export RANGER_DB_TYPE=postgres
  docker compose -f docker-compose.ranger-base.yml build
  docker compose -f docker-compose.ranger.yml -f docker-compose.ranger-postgres.yml build ranger
  docker tag ranger:latest "ghcr.io/issacamara/data-platform-ranger:${GITHUB_SHA}"
  docker push "ghcr.io/issacamara/data-platform-ranger:${GITHUB_SHA}"
)
```

Take the release's `scripts/ranger-admin-install-postgres.properties` as `install.properties`. Set `DB_FLAVOR=POSTGRES`, `db_host=dp-postgres`, `db_name=ranger`, `db_user=ranger`, `db_password`, and `SQL_CONNECTOR_JAR=/usr/share/java/postgresql.jar`. Use the release's separate-DBA mode with the database owner provisioned above. Set the initial Admin password and turn off the optional Solr audit destination for this deployment. Mount the rendered properties at the image's actual install path, resolving its Admin symlink first:

```bash
sudo docker run --rm --entrypoint sh "$RANGER_IMAGE" -c 'readlink -f "$RANGER_HOME/admin/install.properties"'
```

In Ranger Compose, name the service `ranger`, publish `6080:6080`, and mount the properties at the returned path. Run the release setup and Admin service (omit the upstream sample-service seeding script). Persist the configured Admin installation or rerun its supported schema/setup checks on container replacement.

```yaml
services:
  ranger:
    image: ${RANGER_IMAGE:?required}
    restart: unless-stopped
    ports: ["6080:6080"]
    volumes:
      - "./install.properties:${RANGER_INSTALL_PATH:?resolved path}:ro"

    entrypoint: ["/bin/bash", "-ec"]
    command:
      - |
        cd "$${RANGER_HOME}/admin"
        ./setup.sh
        ./ews/ranger-admin-services.sh start
        pid=$$(pgrep -f '[o]rg.apache.ranger.server.tomcat.EmbeddedServer' | head -1)
        test -n "$$pid"
        exec tail --pid="$$pid" -f /dev/null
```

**Ranger host.** Start Admin and register the Trino service. Supply the initial admin credential as `RANGER_PASSWORD`. Through the local Ranger UI, create one allow policy for each row below. The two test tables already exist in Hive Metastore. Grant the Trino service identity permission to download policies in the Ranger service configuration when required by the selected plugin authentication mode.

```bash
dc up -d ranger
curl -fsS -u "admin:$RANGER_PASSWORD" http://localhost:6080/service/public/v2/api/servicedef/name/trino >/dev/null
curl --fail-with-body -u "admin:$RANGER_PASSWORD" -H 'Content-Type: application/json' \
  -d '{"name":"telecom-trino","type":"trino","configs":{"username":"trino","jdbc.driverClassName":"io.trino.jdbc.TrinoDriver","jdbc.url":"jdbc:trino://dp-trino:8443"}}' \
  http://localhost:6080/service/public/v2/api/service
```

| Ranger resource | Recipient | Permission |
| --- | --- | --- |
| Query ID `*` | `analyst` | Execute |
| Trino user `analyst` | `analyst` | Impersonate |
| Catalog `telecom`, schema `install`, table `allowed`, column `*` | `analyst` | Select |

**Trino host.** Mount the following files into `/etc/trino` in the official Trino image. This example uses Trino 484 configuration names. Keep the image's packaged JVM configuration. Use a stable `node.id` and writable data directory in `node.properties`. Create a demo TLS key pair with a hostname matching the CLI connection, a password file for the analyst, and a shared internal secret. Keep the generated files on the persistent disk. Install `apache2-utils` and `openssl` for these commands.

Copy the packaged `/etc/trino` directory out of the pinned image before adding the configuration files so the image's JVM and node defaults are available.

```bash
cid=$(sudo docker create "$TRINO_IMAGE")
mkdir -p etc
sudo docker cp "$cid:/etc/trino/." etc/
sudo docker rm "$cid"
```

```bash
umask 077
mkdir -p etc/catalog
openssl req -x509 -newkey rsa:3072 -nodes -days 90 -subj '/CN=dp-trino' \
  -addext 'subjectAltName=DNS:dp-trino,DNS:localhost' -keyout etc/server.key -out etc/server.crt
cat etc/server.key etc/server.crt > etc/server.pem
htpasswd -B -C 10 -c etc/password.db analyst
openssl rand -hex 32 > etc/internal.secret
```

| File | Contents or settings |
| --- | --- |
| `config.properties` | One setting per line: `coordinator=true`, `node-scheduler.include-coordinator=true`, `discovery.uri=http://localhost:8080`, `http-server.https.enabled=true`, `http-server.https.port=8443`, `http-server.https.keystore.path=/etc/trino/server.pem`, `http-server.authentication.type=PASSWORD`, `internal-communication.shared-secret=<contents of internal.secret>` |
| `password-authenticator.properties` | `password-authenticator.name=file` and `file.password-file=/etc/trino/password.db` |
| `access-control.properties` | `access-control.name=ranger`, `ranger.service.name=telecom-trino`, `ranger.plugin.config.resource=/etc/trino/ranger-trino-security.xml` |
| `catalog/telecom.properties` | `connector.name=iceberg`, `iceberg.catalog.type=hive_metastore`, `hive.metastore.uri=thrift://dp-hive:9083`, `fs.s3.enabled=true`, `s3.endpoint=http://dp-ozone:9878`, `s3.region=us-east-1`, `s3.path-style-access=true`, `s3.aws-access-key=<demo access ID>`, `s3.aws-secret-key=<demo secret>` |

Save as `deploy/compose/trino/compose.yaml`. 

```yaml
services:
  trino:
    image: ${TRINO_IMAGE:?required}
    restart: unless-stopped
    ports: ["8443:8443"]
    volumes:
      - ./etc:/etc/trino:ro
      - trino-data:/data/trino
volumes:
  trino-data: {}
```

Save this as `etc/ranger-trino-security.xml`. Give the service UID read access to the mounted configs and secret files. Publish only the HTTPS listener on the host.

```xml
<configuration>
  <property>
    <name>ranger.plugin.trino.policy.rest.url</name>
    <value>http://dp-ranger:6080</value>
  </property>
</configuration>
```

```bash
dc up -d trino
# Run with the Trino CLI and the generated certificate on the same host.
# The CLI prompts for the analyst password on each invocation.
trino --server https://localhost:8443 --truststore-path etc/server.crt \
  --user analyst --password --execute 'SELECT marker FROM telecom.install.allowed'
trino --server https://localhost:8443 --truststore-path etc/server.crt \
  --user analyst --password --execute 'SELECT marker FROM telecom.install.restricted'
```

Expect `42` from the first query and an explicit access-denied error from the second. A TLS or connection failure fails the installation check. [Trino Ranger configuration](https://trino.io/docs/current/security/ranger-access-control.html)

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

**NiFi host.** `dc up -d nifi`. From an authorized SSH client with the jump configuration from step 4, forward the UI. Sign in, add a stopped `GenerateFlowFile → PublishKafka` flow, set its broker to `dp-kafka:9092` and topic to `install-smoke`, then run the generator once. For NiFi releases using Kafka controller services, configure the broker on the controller service and enable it first.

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

Set `atlas.kafka.bootstrap.servers=dp-kafka:9092` and `atlas.notification.embedded=false` in `conf/atlas-application.properties`. Keep the remaining packaged settings. For a single Kafka broker, create the required notification topics with replication factor one. On the **Kafka host**:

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

### Airflow and ODCS validation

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

**Runner.** ODCS is a specification. Fetch the pinned release's schema and install the validator in the CI environment. This check accepts an ODCS YAML contract path and reports JSON Schema violations. Use a known-valid example from the same ODCS release and a copy with its required `kind` field removed for the negative test.

```bash
python3 -m venv "$RUNNER_TEMP/odcs"
"$RUNNER_TEMP/odcs/bin/pip" install 'jsonschema==4.25.1' 'PyYAML==6.0.2'
curl -fsSL https://raw.githubusercontent.com/bitol-io/open-data-contract-standard/v3.0.2/schema/odcs-json-schema-v3.0.2.json \
  -o contracts/odcs.schema.json
"$RUNNER_TEMP/odcs/bin/python" - contracts/odcs.schema.json "$CONTRACT_PATH" <<'PY'
import json, sys, yaml
from jsonschema.validators import validator_for
schema = json.load(open(sys.argv[1]))
cls = validator_for(schema)
cls.check_schema(schema)
v = cls(schema)
contract = yaml.safe_load(open(sys.argv[2]))
v.validate(contract)
assert not v.is_valid({k: value for k, value in contract.items() if k != "kind"})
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

# Place the step 4 temporary firewall, SSH and inventory block here.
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
