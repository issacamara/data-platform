# Data Platform

Deployment scaffold for an open-source data platform on Google Compute Engine. Each server role runs in its own VM with Docker Compose. Terraform provisions the infrastructure, and Ansible configures the hosts and installs the services.

| Directory | Purpose |
| --- | --- |
| `infra/gcp/` | Terraform for the VPC, VM instances, firewall rules, and disks |
| `deploy/ansible/` | Host inventory, Docker installation, and service deployment |
| `deploy/compose/` | Per-VM Compose projects and service configuration |
| `images/` | Dockerfiles for images that need extra drivers or plugins |
| `contracts/` | Pinned Open Data Contract Standard schema and validation inputs |
| `tests/smoke/` | Installation and cross-service integration checks |
| `.github/workflows/` | Pull request validation and manual deployment workflows on GitHub-hosted runners |

[Six-step deployment runbook](DEPLOYMENT.md)

## Deployment from GitHub Actions

A GitHub-hosted Linux runner is the deployment machine. Manual workflows in the `demo` GitHub environment install Terraform and Ansible on the runner. Terraform provisions the GCP resources and outputs the private host inventory. Ansible uses SSH via the entry VM to bootstrap Docker, start services, and run smoke checks.

Use a single public SSH entry point. During host configuration, allow SSH to the entry VM only from the deployment job's public IP and remove that temporary rule when the job ends. All application endpoints and other VMs stay on the private subnet. Serialize deployment and teardown jobs, and keep Terraform state in a durable locking backend outside the runner and demo VMs.

## Service installation order

Boot Airflow VM first for SSH. Start its scheduler last. Install PostgreSQL first. Start Ozone and Hive Metastore before Spark. Start Ranger before Trino. Deploy NiFi and Airflow once their backing services are ready.

After `stop`, use `start` in the Demo platform workflow to bring VMs, Docker, and existing containers back online. Startup checks dependencies and restores the Airflow DAGs paused by shutdown. Use `deploy` to install services or repair missing containers.

Iceberg runs inside Spark and Trino. Both use Hive Metastore for the catalog and Ozone for object storage. Ranger enforces SQL access through Trino. The ODCS and ODPS schemas and validator belong in the deployment validation tooling.

OpenMetadata indexes the allowed Trino table in private OpenSearch. Open the catalog through a local IAP tunnel on `localhost:8585`, since Cloud Shell Web Preview's cookie forwarding breaks sign-in. The read-only Ozone warehouse browser on 8090 is still exposed through Web Preview.
