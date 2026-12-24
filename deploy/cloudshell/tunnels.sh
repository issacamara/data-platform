#!/usr/bin/env bash
# Run in Cloud Shell (from ~/.bashrc): opens an IAP tunnel to every demo service. Safe to re-run.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
zone=$(gcloud compute instances list --filter='name=dp-airflow' --format='value(zone.basename())')
[[ -n "$zone" ]] || { echo "dp-airflow not found: is the platform deployed in this project?" >&2; exit 1; }

# role remote_port local_port
tunnel() {
  pgrep -f "start-iap-tunnel dp-$1 $2 " >/dev/null && return
  nohup gcloud compute start-iap-tunnel "dp-$1" "$2" --local-host-port="localhost:$3" --zone="$zone" >/dev/null 2>&1 &
}
# local_port backend_port [host_header]
bridge() {
  pgrep -f "https_bridge.py $1 " >/dev/null && return
  nohup python3 "$here/https_bridge.py" "$@" >/dev/null 2>&1 &
}

tunnel airflow  8080 18080
tunnel ranger   6080 16080
tunnel nifi     8443 18443;  bridge 28443 18443 localhost:8443
tunnel trino    8443 19443;  bridge 29443 19443
tunnel postgres 5432  5432
tunnel hive     9083  9083
tunnel ozone    8090  8090
tunnel openmetadata 8585  8585
tunnel ozone    9878  9878

cat <<'T'
Web Preview -> "Change port", then open:
  Ozone warehouse 8090
  Airflow 18080 | Ranger 16080 | NiFi 28443 | Trino 29443
OpenMetadata: use a local tunnel instead of Web Preview (its sign-in breaks there):
  gcloud compute start-iap-tunnel dp-openmetadata 8585 --local-host-port=localhost:8585 --zone=<zone> --project=<project>
  then open http://localhost:8585
TCP on localhost: Postgres 5432, Hive metastore 9083, Ozone S3 9878
T
