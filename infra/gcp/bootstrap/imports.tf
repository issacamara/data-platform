# Adopts the identities that were first created by hand. A fresh project has nothing to adopt:
# delete this file before the first apply there. Once applied, the blocks are harmless no-ops.
data "google_project" "this" {}

locals {
  sa    = { for n in ["deploy", "provision", "bootstrap", "destroy"] : n => "dp-github-${n}@${var.project}.iam.gserviceaccount.com" }
  pool  = "projects/${var.project}/locations/global/workloadIdentityPools/dp-github"
  roles = "projects/${var.project}/roles"
  subj  = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/dp-github/subject/${var.deploy_subject}"
}

import {
  to = google_iam_workload_identity_pool.github
  id = local.pool
}
import {
  to = google_iam_workload_identity_pool_provider.github
  id = "${local.pool}/providers/github"
}

import {
  to = google_service_account.deploy
  id = "projects/${var.project}/serviceAccounts/${local.sa.deploy}"
}
import {
  to = google_service_account.provision
  id = "projects/${var.project}/serviceAccounts/${local.sa.provision}"
}
import {
  to = google_service_account.bootstrap
  id = "projects/${var.project}/serviceAccounts/${local.sa.bootstrap}"
}
import {
  to = google_service_account.destroyer
  id = "projects/${var.project}/serviceAccounts/${local.sa.destroy}"
}

import {
  to = google_project_iam_custom_role.destroyer
  id = "${local.roles}/demoTerraformDestroyer"
}
import {
  to = google_project_iam_custom_role.lifecycle
  id = "${local.roles}/dpDemoInstanceLifecycle"
}
import {
  to = google_project_iam_custom_role.provisioner
  id = "${local.roles}/dpDemoTerraformProvisioner"
}
import {
  to = google_project_iam_custom_role.bootstrap
  id = "${local.roles}/DemoBootstrapFirewall"
}

import {
  to = google_project_iam_member.destroyer
  id = "${var.project} ${local.roles}/demoTerraformDestroyer serviceAccount:${local.sa.destroy}"
}
import {
  to = google_project_iam_member.lifecycle
  id = "${var.project} ${local.roles}/dpDemoInstanceLifecycle serviceAccount:${local.sa.deploy} OnlyTenDemoVMs"
}
import {
  to = google_project_iam_member.provision
  id = "${var.project} ${local.roles}/dpDemoTerraformProvisioner serviceAccount:${local.sa.provision}"
}
import {
  to = google_project_iam_member.bootstrap
  id = "${var.project} ${local.roles}/DemoBootstrapFirewall serviceAccount:${local.sa.bootstrap}"
}

import {
  to = google_service_account_iam_member.github
  id = "projects/${var.project}/serviceAccounts/${local.sa.destroy} roles/iam.workloadIdentityUser ${var.workload_identity_member}"
}
import {
  to = google_service_account_iam_member.deploy_github
  id = "projects/${var.project}/serviceAccounts/${local.sa.deploy} roles/iam.workloadIdentityUser ${local.subj}"
}
import {
  to = google_service_account_iam_member.demo_github["provision"]
  id = "projects/${var.project}/serviceAccounts/${local.sa.provision} roles/iam.workloadIdentityUser ${local.subj}"
}
import {
  to = google_service_account_iam_member.demo_github["bootstrap"]
  id = "projects/${var.project}/serviceAccounts/${local.sa.bootstrap} roles/iam.workloadIdentityUser ${local.subj}"
}

import {
  to = google_storage_bucket_iam_member.state
  id = "b/${var.state_bucket} roles/storage.objectAdmin serviceAccount:${local.sa.destroy}"
}
import {
  to = google_storage_bucket_iam_member.state_others["deploy"]
  id = "b/${var.state_bucket} roles/storage.objectAdmin serviceAccount:${local.sa.deploy}"
}
import {
  to = google_storage_bucket_iam_member.state_others["provision"]
  id = "b/${var.state_bucket} roles/storage.objectAdmin serviceAccount:${local.sa.provision}"
}
import {
  to = google_storage_bucket_iam_member.state_others["bootstrap"]
  id = "b/${var.state_bucket} roles/storage.objectViewer serviceAccount:${local.sa.bootstrap}"
}
