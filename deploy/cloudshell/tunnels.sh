#!/usr/bin/env bash
# Run in Cloud Shell (from ~/.bashrc): opens an IAP tunnel to every demo service. Safe to re-run.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
zone=$(gcloud compute instances list --filter='name=dp-atlas' --format='value(zone.basename())')
[[ -n "$zone" ]] || { echo "dp-atlas not found: is the platform deployed in this project?" >&2; exit 1; }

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
tunnel atlas   21000 21000
tunnel ranger   6080 16080
tunnel nifi     8443 18443;  bridge 28443 18443 localhost:8443
tunnel trino    8443 19443;  bridge 29443 19443
tunnel postgres 5432  5432
tunnel hive     9083  9083
tunnel ozone    8090  8090
tunnel catalog  8585  8585
tunnel ozone    9878  9878
tunnel kafka    9092  9092

cat <<'T'
Web Preview -> "Change port", then open:
  Ozone warehouse 8090 | OpenMetadata 8585
  Airflow 18080 | Atlas 21000 | Ranger 16080 | NiFi 28443 | Trino 29443
TCP on localhost: Postgres 5432, Hive metastore 9083, Ozone S3 9878, Kafka 9092
T
