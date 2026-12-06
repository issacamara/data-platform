# One-time identity setup for the destroy workflow. Apply with owner credentials, not from CI:
# the demo stack in ../ is destroyed by this identity, so it cannot live there.
# Already created by hand? Import the role and service account first:
#   terraform import google_project_iam_custom_role.destroyer projects/PROJECT/roles/demoTerraformDestroyer
#   terraform import google_service_account.destroyer projects/PROJECT/serviceAccounts/dp-github-destroy@PROJECT.iam.gserviceaccount.com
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

provider "google" {
  project = var.project
}

resource "google_project_iam_custom_role" "destroyer" {
  role_id     = "demoTerraformDestroyer"
  title       = "Demo Terraform Destroyer"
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
