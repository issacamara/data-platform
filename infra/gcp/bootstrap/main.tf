# One-time identity setup for the destroy workflow. Apply with owner credentials, not from CI:
# the demo stack in ../ is destroyed by this identity, so it cannot live there.
# Already created by hand? imports.tf adopts them on the first apply; review the plan before applying.
terraform {
  required_version = ">= 1.10"
  backend "gcs" {
    prefix = "platform/bootstrap"
  }
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
}
variable "project" { type = string }
variable "state_bucket" { type = string }
variable "workload_identity_member" {
  type        = string
  description = "principalSet that GitHub signs in as; copy it from the bootstrap service account's IAM policy"
}

variable "github_owner_id" {
  type        = string
  default     = "7272287"
  description = "Immutable GitHub owner ID whose repos the provider admits"
}
variable "deploy_subject" {
  type        = string
  default     = "repo:issacamara@7272287/data-platform@1484148152:environment:demo"
  description = "Immutable subject of the data-platform demo environment, bound on dp-github-deploy"
}

provider "google" {
  project = var.project
}

# Admits any repo of the owner on main. Access comes only from each service account's
# roles/iam.workloadIdentityUser binding; data products use google_service_account.product.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "dp-github"
  display_name              = "Data platform GitHub Actions"
}
resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  attribute_condition                = "assertion.repository_owner_id=='${var.github_owner_id}' && assertion.ref=='refs/heads/main'"
  attribute_mapping = {
    "google.subject"                = "assertion.sub"
    "attribute.repository_id"       = "assertion.repository_id"
    "attribute.repository_owner_id" = "assertion.repository_owner_id"
  }
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Deploy identity. Its lifecycle role is limited to the named demo VMs by an IAM condition.
resource "google_service_account" "deploy" {
  account_id   = "dp-github-deploy"
  display_name = "Data platform deployment"
}
resource "google_service_account_iam_member" "deploy_github" {
  service_account_id = google_service_account.deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/subject/${var.deploy_subject}"
}
# Data product identity: publishes products, with no SSH key, Terraform state or VM control.
resource "google_service_account" "product" {
  account_id   = "dp-github-product"
  display_name = "Data product releases"
}
# PoC: every repo of the owner (on main, per the provider condition) acts as the product account,
# so new data products need no per-repo binding. shortcut: broad, narrow to a repo-name prefix before real use.
resource "google_service_account_iam_member" "product_owner_repos" {
  service_account_id = google_service_account.product.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_owner_id/${var.github_owner_id}"
}
locals {
  demo_vms = ["airflow", "openmetadata", "hive", "nifi", "ozone", "postgres", "ranger", "spark", "trino"]
}
resource "google_project_iam_custom_role" "lifecycle" {
  role_id     = "dpDemoInstanceLifecycle"
  title       = "Demo VM lifecycle"
  permissions = ["compute.instances.get", "compute.instances.start", "compute.instances.stop"]
}
resource "google_project_iam_member" "lifecycle" {
  project = var.project
  role    = google_project_iam_custom_role.lifecycle.id
  member  = "serviceAccount:${google_service_account.deploy.email}"
  condition {
    title       = "OnlyTenDemoVMs"
    description = "Limit GitHub VM lifecycle access to the named demo VM names in europe-west1-b"
    expression  = "resource.type == 'compute.googleapis.com/Instance' && resource.name in [${join(", ", [for v in local.demo_vms : "\"projects/${var.project}/zones/europe-west1-b/instances/dp-${v}\""])}]"
  }
}
# lifecycle.sh lists the demo VMs as the deploy account.
resource "google_project_iam_member" "deploy_viewer" {
  project = var.project
  role    = "roles/compute.viewer"
  member  = "serviceAccount:${google_service_account.deploy.email}"
}
moved {
  from = google_project_iam_member.deploy_iap["roles/compute.viewer"]
  to   = google_project_iam_member.deploy_viewer
}
# A data product's release workflow opens IAP tunnels to the demo VMs.
resource "google_project_iam_member" "product_iap" {
  for_each = toset(["roles/iap.tunnelResourceAccessor", "roles/compute.viewer"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${google_service_account.product.email}"
}

# Docker registry for data product images; the release workflow pushes here as dp-github-product.
resource "google_project_service" "artifactregistry" {
  service            = "artifactregistry.googleapis.com"
  disable_on_destroy = false
}
resource "google_artifact_registry_repository" "data_products" {
  repository_id = "data-products"
  location      = "europe-west1"
  format        = "DOCKER"
  depends_on    = [google_project_service.artifactregistry]
}
resource "google_artifact_registry_repository_iam_member" "product_writer" {
  repository = google_artifact_registry_repository.data_products.name
  location   = google_artifact_registry_repository.data_products.location
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.product.email}"
}

# Platform images. The deploy runner pushes each one once, as the bootstrap account, and hands the VMs its token to pull.
resource "google_artifact_registry_repository" "platform" {
  repository_id = "platform"
  location      = "europe-west1"
  format        = "DOCKER"
  docker_config {
    immutable_tags = true
  }
  depends_on = [google_project_service.artifactregistry]
}
resource "google_artifact_registry_repository_iam_member" "platform_writer" {
  repository = google_artifact_registry_repository.platform.name
  location   = google_artifact_registry_repository.platform.location
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.bootstrap.email}"
}

resource "google_project_iam_custom_role" "destroyer" {
  role_id     = "demoTerraformDestroyer"
  title       = "Demo Terraform Destroyer"
  description = "Read and delete the demo Terraform resources and remove stale runner firewall rules."
  permissions = yamldecode(file("${path.module}/../iam/terraform-destroyer.yaml")).includedPermissions
}
resource "google_service_account" "destroyer" {
  account_id   = "dp-github-destroy"
  display_name = "Demo Terraform destroyer"
}
resource "google_project_iam_member" "destroyer" {
  project = var.project
  role    = google_project_iam_custom_role.destroyer.id
  member  = "serviceAccount:${google_service_account.destroyer.email}"
}
resource "google_storage_bucket_iam_member" "state" {
  bucket = var.state_bucket
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.destroyer.email}"
}
resource "google_service_account_iam_member" "github" {
  service_account_id = google_service_account.destroyer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = var.workload_identity_member
}
# The other two demo identities: Terraform provisioning and the runner firewall bootstrap.
locals {
  provisioner_role = yamldecode(file("${path.module}/../iam/terraform-provisioner.yaml"))
  bootstrap_role   = yamldecode(file("${path.module}/../iam/bootstrap-firewall.yaml"))
}
resource "google_project_iam_custom_role" "provisioner" {
  role_id     = "dpDemoTerraformProvisioner"
  title       = local.provisioner_role.title
  description = local.provisioner_role.description
  permissions = local.provisioner_role.includedPermissions
}
resource "google_project_iam_custom_role" "bootstrap" {
  role_id     = "DemoBootstrapFirewall"
  title       = local.bootstrap_role.title
  description = local.bootstrap_role.description
  permissions = local.bootstrap_role.includedPermissions
}
resource "google_service_account" "provision" {
  account_id   = "dp-github-provision"
  display_name = "GitHub demo Terraform provisioning"
  description  = "Federated identity for Terraform planning and provisioning in GitHub Actions"
}
resource "google_service_account" "bootstrap" {
  account_id   = "dp-github-bootstrap"
  display_name = "GitHub demo bootstrap"
}
resource "google_project_iam_member" "provision" {
  project = var.project
  role    = google_project_iam_custom_role.provisioner.id
  member  = "serviceAccount:${google_service_account.provision.email}"
}
resource "google_project_iam_member" "bootstrap" {
  project = var.project
  role    = google_project_iam_custom_role.bootstrap.id
  member  = "serviceAccount:${google_service_account.bootstrap.email}"
}
resource "google_service_account_iam_member" "demo_github" {
  for_each           = { provision = google_service_account.provision.name, bootstrap = google_service_account.bootstrap.name }
  service_account_id = each.value
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/subject/${var.deploy_subject}"
}

# State bucket access for the identities besides the destroyer (above).
resource "google_storage_bucket_iam_member" "state_others" {
  for_each = {
    deploy    = { email = google_service_account.deploy.email, role = "roles/storage.objectAdmin" }
    provision = { email = google_service_account.provision.email, role = "roles/storage.objectAdmin" }
    bootstrap = { email = google_service_account.bootstrap.email, role = "roles/storage.objectViewer" }
  }
  bucket = var.state_bucket
  role   = each.value.role
  member = "serviceAccount:${each.value.email}"
}

# Secret shells and who may read them. Values are added by hand (gcloud secrets versions add),
# never by Terraform, so they stay out of state. Needs secretmanager.googleapis.com enabled.
locals {
  secret_readers = {
    SSH_PRIVATE_KEY         = ["provision", "bootstrap", "destroyer"]
    TF_PLAN_PASSPHRASE      = ["provision"]
    DEMO_DATABASE_PASSWORDS = ["bootstrap"]
    DEMO_ACCESS_PASSWORDS   = ["bootstrap", "product"]
    DEMO_NIFI_SECRETS       = ["bootstrap", "product"]
    DEMO_CATALOG_SECRETS    = ["bootstrap"]
    DEMO_OZONE_SECRETS      = ["bootstrap", "product"]
    DEMO_PRODUCT_SECRETS    = ["bootstrap", "product"]
    # Can write to every repo of the owner: never give it to products.
    DEMO_REQUEST_GITHUB_TOKEN = ["bootstrap"]
  }
  secret_accounts = {
    provision = google_service_account.provision.email
    bootstrap = google_service_account.bootstrap.email
    destroyer = google_service_account.destroyer.email
    product   = google_service_account.product.email
  }
  # Keys are static names so for_each works before the accounts exist.
  secret_grants = merge([
    for secret, accounts in local.secret_readers : { for account in accounts : "${secret}/${account}" => { secret = secret, account = account } }
  ]...)
}
resource "google_secret_manager_secret" "demo" {
  for_each  = local.secret_readers
  secret_id = each.key
  replication {
    auto {}
  }
}
resource "google_secret_manager_secret_iam_member" "reader" {
  for_each  = local.secret_grants
  secret_id = google_secret_manager_secret.demo[each.value.secret].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.secret_accounts[each.value.account]}"
}

# The deploy stores what it created: the publisher bot token, and the demo logins the products read.
resource "google_secret_manager_secret_iam_member" "writer" {
  for_each  = toset(["DEMO_PRODUCT_SECRETS", "DEMO_ACCESS_PASSWORDS", "DEMO_NIFI_SECRETS"])
  secret_id = google_secret_manager_secret.demo[each.key].id
  role      = "roles/secretmanager.secretVersionAdder"
  member    = "serviceAccount:${google_service_account.bootstrap.email}"
}

output "destroy_service_account" {
  value = google_service_account.destroyer.email
}
