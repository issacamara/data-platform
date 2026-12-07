# One-time identity setup for the destroy workflow. Apply with owner credentials, not from CI:
# the demo stack in ../ is destroyed by this identity, so it cannot live there.
# Already created by hand? Import the role and service account first:
#   terraform import google_project_iam_custom_role.destroyer projects/PROJECT/roles/demoTerraformDestroyer
#   terraform import google_service_account.destroyer projects/PROJECT/serviceAccounts/dp-github-destroy@PROJECT.iam.gserviceaccount.com
#   terraform import google_iam_workload_identity_pool.github projects/PROJECT/locations/global/workloadIdentityPools/dp-github
#   terraform import google_iam_workload_identity_pool_provider.github projects/PROJECT/locations/global/workloadIdentityPools/dp-github/providers/github
#   terraform import google_service_account.deploy projects/PROJECT/serviceAccounts/dp-github-deploy@PROJECT.iam.gserviceaccount.com
#   terraform import google_project_iam_custom_role.lifecycle projects/PROJECT/roles/dpDemoInstanceLifecycle
#   terraform import google_project_iam_member.lifecycle "PROJECT projects/PROJECT/roles/dpDemoInstanceLifecycle serviceAccount:dp-github-deploy@PROJECT.iam.gserviceaccount.com OnlyTenDemoVMs"
terraform {
  required_version = ">= 1.10"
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
# roles/iam.workloadIdentityUser binding; data products add theirs outside this repo.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "dp-github"
  display_name              = "Data platform GitHub Actions"
}
resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  attribute_condition                = "assertion.repository_owner_id=='${var.github_owner_id}' && assertion.ref=='refs/heads/main'"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository_id" = "assertion.repository_id"
  }
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Deploy identity. Its lifecycle role is limited to the ten demo VMs by an IAM condition.
resource "google_service_account" "deploy" {
  account_id   = "dp-github-deploy"
  display_name = "Data platform deployment"
}
resource "google_service_account_iam_member" "deploy_github" {
  service_account_id = google_service_account.deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/subject/${var.deploy_subject}"
}
locals {
  demo_vms = ["airflow", "atlas", "hive", "kafka", "nifi", "ozone", "postgres", "ranger", "spark", "trino"]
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
    description = "Limit GitHub VM lifecycle access to the ten demo VM names in europe-west1-b"
    expression  = "resource.type == 'compute.googleapis.com/Instance' && resource.name in [${join(", ", [for v in local.demo_vms : "\"projects/${var.project}/zones/europe-west1-b/instances/dp-${v}\""])}]"
  }
}
# A data product's release workflow opens IAP tunnels to the demo VMs.
resource "google_project_iam_member" "deploy_iap" {
  for_each = toset(["roles/iap.tunnelResourceAccessor", "roles/compute.viewer"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${google_service_account.deploy.email}"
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
output "destroy_service_account" {
  value = google_service_account.destroyer.email
}
