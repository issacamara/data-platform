variable "storage" {
  type        = string
  default     = "ozone"
  description = "Object store behind the lakehouse: ozone or seaweedfs. Changing it replaces that VM and its data."
  validation {
    condition     = contains(["ozone", "seaweedfs"], var.storage)
    error_message = "storage must be ozone or seaweedfs."
  }
}
variable "enable_openmetadata" {
  type        = bool
  default     = false
  description = "Add the OpenMetadata VM next to Atlas as a second catalog"
}

locals {
  hosts = merge(
    {
      postgres = "e2-small"
      kafka    = "e2-medium"
      hive     = "e2-medium"
      spark    = "e2-standard-2"
      ranger   = "e2-medium"
      trino    = "e2-standard-2"
      nifi     = "e2-medium"
      atlas    = "e2-standard-4"
      airflow  = "e2-medium"
    },
    { (var.storage) = var.storage == "ozone" ? "e2-standard-2" : "e2-medium" },
    var.enable_openmetadata ? { openmetadata = "e2-standard-4" } : {},
  )
}
