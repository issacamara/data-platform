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
    catalog  = "e2-standard-4"
    airflow  = "e2-medium"
  }
}
