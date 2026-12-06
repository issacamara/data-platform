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
# Default bind is localhost, which the published port cannot reach.
set_prop atlas.server.bind.address 0.0.0.0
set_prop atlas.kafka.bootstrap.servers "$ATLAS_KAFKA_BOOTSTRAP"

# shortcut: runtime fix; move to the Dockerfile at the next image rebuild.
# log4j-over-slf4j plus the log4j binding makes SLF4J abort the JVM at launch.
find /opt/atlas -name 'log4j-over-slf4j*.jar' -delete

python3 bin/atlas_start.py
pid=$(cat logs/atlas.pid)
if ! kill -0 "$pid" 2>/dev/null; then
  echo "Atlas server exited right after start; recent log lines:" >&2
  tail -n 60 logs/application.log logs/*.out 2>&1 | cut -c1-240 >&2
  exit 1
fi
# Stop Atlas, HBase and Solr cleanly so data in the volume survives.
trap 'python3 bin/atlas_stop.py; exit 0' TERM INT
tail --pid="$pid" -f /dev/null &
wait $!
