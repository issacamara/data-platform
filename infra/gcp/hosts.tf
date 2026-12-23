locals {
  hosts = {
    postgres     = "e2-small"
    ozone        = "e2-standard-2"
    hive         = "e2-medium"
    spark        = "e2-standard-2"
    ranger       = "e2-medium"
    trino        = "e2-standard-2"
    nifi         = "e2-medium"
    openmetadata = "e2-standard-4"
    airflow      = "e2-medium"
  }
}
