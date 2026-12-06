#!/usr/bin/env bash
set -euo pipefail
cd /opt/atlas

# The volume outlives containers; stale pid files would make HBase, Solr or Atlas think they still run.
find /tmp /opt/atlas -maxdepth 4 -name '*.pid' -delete 2>/dev/null || true

conf=conf/atlas-application.properties
set_prop() {
  if grep -q "^$1=" "$conf"; then sed -i "s|^$1=.*|$1=$2|" "$conf"; else echo "$1=$2" >> "$conf"; fi
}
set_prop atlas.notification.embedded false
set_prop atlas.notification.create.topics false
set_prop atlas.kafka.bootstrap.servers "$ATLAS_KAFKA_BOOTSTRAP"

python3 bin/atlas_start.py
pid=$(cat logs/atlas.pid)
kill -0 "$pid"
# Stop Atlas, HBase and Solr cleanly so data in the volume survives.
trap 'python3 bin/atlas_stop.py; exit 0' TERM INT
tail --pid="$pid" -f /dev/null &
wait $!
