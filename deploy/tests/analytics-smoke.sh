#!/usr/bin/env bash
set -euo pipefail

storage=${STORAGE:-ozone}
case "$storage" in ozone|seaweedfs) ;; *) printf 'Unknown STORAGE: %s\n' "$storage" >&2; exit 2 ;; esac
smoke_dir=$(mktemp -d)
export POSTGRES_IMAGE
POSTGRES_IMAGE=$(awk '$1 == "postgres_image:" {print $2}' deploy/ansible/install-core.yml)
export OZONE_IMAGE
OZONE_IMAGE=$(awk '$1 == "ozone_image:" {print $2}' deploy/ansible/install-ozone.yml)
export SEAWEEDFS_IMAGE
SEAWEEDFS_IMAGE=$(awk '$1 == "seaweedfs_image:" {print $2}' deploy/ansible/install-seaweedfs.yml)
export HIVE_IMAGE=data-platform/hive:analytics-smoke
export SPARK_IMAGE=data-platform/spark:analytics-smoke

dc() {
  local role=$1
  shift
  docker compose -p "smoke-$role" -f "$smoke_dir/$role/compose.yaml" \
    -f "$smoke_dir/$role/network.yaml" "$@"
}

report_failure() {
  local status=$?
  if (( status != 0 )); then
    for role in postgres "$storage" hive spark; do
      dc "$role" ps || true
      dc "$role" logs --tail 25 || true
    done
  fi
}
trap report_failure EXIT

docker network create analytics-smoke
for role in postgres "$storage" hive spark; do
  cp -R "deploy/compose/$role" "$smoke_dir/"
  service=$role
  if [[ $role == ozone ]]; then
    service=s3g
  fi
  cat > "$smoke_dir/$role/network.yaml" <<EOF
networks:
  default:
    name: analytics-smoke
    external: true
services:
  $service:
    networks:
      default:
        aliases: [dp-$role.smoke.internal]
EOF
done

printf 'test-postgres-admin\n' > "$smoke_dir/postgres/pg_admin"
chmod 0444 "$smoke_dir/postgres/pg_admin"
sed -e 's/{{ demo_dns_suffix }}/smoke.internal/g' \
  -e 's/{{ metastore_database }}/metastore_iceberg/g' \
  -e 's/{{ database_passwords.metastore | e }}/test-metastore-password/g' \
  "$smoke_dir/hive/hive-site.xml.j2" > "$smoke_dir/hive/hive-site.xml"
sed -e 's/{{ demo_dns_suffix }}/smoke.internal/g' -e "s/{{ storage }}/$storage/g" \
  "$smoke_dir/hive/core-site.xml.j2" > "$smoke_dir/hive/core-site.xml"
sed -e 's/{{ demo_dns_suffix }}/smoke.internal/g' -e "s/{{ storage }}/$storage/g" \
  "$smoke_dir/spark/spark-defaults.conf.j2" > "$smoke_dir/spark/spark-defaults.conf"

docker buildx build --load --tag "$HIVE_IMAGE" images/hive
docker buildx build --load --tag "$SPARK_IMAGE" images/spark

dc postgres up -d
for attempt in {1..30}; do
  if dc postgres exec -T --interactive=false postgres pg_isready -h 127.0.0.1 -U postgres; then
    break
  fi
  sleep 2
done
dc postgres exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres <<'SQL'
CREATE ROLE metastore LOGIN PASSWORD 'test-metastore-password';
CREATE DATABASE metastore_iceberg OWNER metastore;
SQL

if [[ $storage == ozone ]]; then
  dc ozone up -d scm
  dc ozone up -d om datanode s3g
  dc ozone exec -T --interactive=false scm ozone admin safemode wait --timeout 150
  dc ozone exec -T --interactive=false om ozone sh bucket create --layout obs --type RATIS --replication 1 /s3v/warehouse
else
  dc seaweedfs up -d
  for attempt in {1..30}; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --aws-sigv4 aws:amz:us-east-1:s3 --user hadoop:ozone-smoke \
      -X PUT http://localhost:9878/warehouse || true)
    [[ $code == 200 || $code == 409 ]] && break
    sleep 2
  done
  [[ $code == 200 || $code == 409 ]]
fi

dc hive run --rm -T --interactive=false --entrypoint /opt/hive/bin/schematool hive -dbType postgres -initSchema
dc hive run --rm -T --interactive=false --entrypoint /opt/hive/bin/schematool hive -dbType postgres -info
dc hive up -d hive
dc spark up -d spark
for attempt in {1..30}; do
  if dc spark exec -T --interactive=false spark bash -c 'true </dev/tcp/dp-hive.smoke.internal/9083' 2>/dev/null; then
    break
  fi
  sleep 3
done

marker_query="SELECT concat(CAST((SELECT marker FROM lakehouse.install.allowed) AS STRING), ':', CAST((SELECT marker FROM lakehouse.install.restricted) AS STRING))"
dc spark exec -T --interactive=false spark /opt/spark/bin/spark-sql -S -e "
  CREATE NAMESPACE IF NOT EXISTS lakehouse.install;
  CREATE TABLE IF NOT EXISTS lakehouse.install.allowed USING iceberg AS SELECT 42 AS marker;
  CREATE TABLE IF NOT EXISTS lakehouse.install.restricted USING iceberg AS SELECT 7 AS marker;
  $marker_query;" | grep -Fx '42:7'
dc spark restart --timeout 15 spark
dc spark exec -T --interactive=false spark /opt/spark/bin/spark-sql -S -e "$marker_query;" | grep -Fx '42:7'
dc spark exec -T --interactive=false spark /opt/spark/bin/spark-submit /opt/spark/jobs/smoke_iceberg.py | grep -Fx 'markers=42:7'
