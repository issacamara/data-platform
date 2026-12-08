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
# Optional VMs: open a tunnel only when the deployment has them.
for store in ozone seaweedfs; do
  gcloud compute instances describe "dp-$store" --zone="$zone" >/dev/null 2>&1 && tunnel "$store" 9878 9878
done
# Ozone web UIs: Ozone Manager 9874, SCM 9876 (only when the Ozone VM exists).
gcloud compute instances describe dp-ozone --zone="$zone" >/dev/null 2>&1 && { tunnel ozone 9874 9874; tunnel ozone 9876 9876; }
gcloud compute instances describe dp-openmetadata --zone="$zone" >/dev/null 2>&1 && tunnel openmetadata 8585 18585
tunnel kafka    9092  9092

cat <<'T'
Web Preview -> "Change port", then open:
  Airflow 18080 | Atlas 21000 | Ranger 16080 | NiFi 28443 | Trino 29443 | OpenMetadata 18585 (if deployed) | Ozone OM 9874, SCM 9876 (if Ozone deployed)
TCP on localhost: Postgres 5432, Hive metastore 9083, Object store S3 (Ozone or SeaweedFS) 9878, Kafka 9092
T
