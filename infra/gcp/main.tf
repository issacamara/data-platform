terraform {
  required_version = ">= 1.6, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
  }
  backend "gcs" {
    prefix = "platform/demo"
  }
}
variable "project" { type = string }
variable "region" { type = string }
variable "zone" { type = string }
variable "image" { type = string }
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
variable "only_hosts" {
  type        = list(string)
  default     = []
  description = "Create VMs and disks for these roles only. Empty means every role."
}
locals {
  active  = { for k, v in local.hosts : k => v if var.vms_present && (length(var.only_hosts) == 0 || contains(var.only_hosts, k)) }
  restore = var.snapshot_stamp != ""
}
variable "ui_source_ranges" {
  type        = list(string)
  default     = ["10.42.0.0/24"] # the demo subnet; add a VPN range to browse from a laptop
  description = "Internal ranges allowed to open the web UIs"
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
    s3       = { from = ["spark", "trino", "hive", "airflow", "nifi"], to = ["ozone"], port = "9878" }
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
resource "google_compute_firewall" "ui" {
  name          = "dp-ui"
  network       = google_compute_network.demo.id
  source_ranges = var.ui_source_ranges
  target_tags   = ["dp-host"]
  allow {
    protocol = "tcp"
    ports    = ["8080", "8443", "6080"]
  }
}
resource "google_compute_firewall" "iap" {
  name          = "dp-iap"
  network       = google_compute_network.demo.id
  source_ranges = ["35.235.240.0/20"] # Google IAP TCP forwarding, used by Cloud Shell
  target_tags   = ["dp-host"]
  allow {
    protocol = "tcp"
    ports    = ["22", "5432", "6080", "8080", "8443", "9083", "9878"]
  }
}
resource "google_compute_firewall" "iap_browser" {
  for_each      = { ozone = "8090", openmetadata = "8585" }
  name          = "dp-iap-${each.key}-ui"
  network       = google_compute_network.demo.id
  source_ranges = ["35.235.240.0/20"]
  target_tags   = ["dp-${each.key}"]
  allow {
    protocol = "tcp"
    ports    = [each.value]
  }
}
resource "google_compute_firewall" "openmetadata_internal" {
  name          = "dp-openmetadata-internal"
  description   = "Allow the demo subnet to reach OpenMetadata"
  network       = google_compute_network.demo.id
  source_ranges = [google_compute_subnetwork.demo.ip_cidr_range]
  target_tags   = ["dp-openmetadata"]
  allow {
    protocol = "tcp"
    ports    = ["8585"]
  }
}
output "private_ips" {
  value = { for k, v in google_compute_address.private : k => v.address }
}
output "jump_ip" {
  value = try(google_compute_instance.vm["airflow"].network_interface[0].access_config[0].nat_ip, null)
}
