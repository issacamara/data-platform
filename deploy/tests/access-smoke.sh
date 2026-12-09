#!/usr/bin/env bash
set -euo pipefail

source deploy/tests/analytics-smoke.sh

report_access_failure() {
  local status=$?
  if (( status != 0 )); then
    dc ranger logs --tail 70 || true
    dc trino logs --tail 60 || true
  fi
}
trap report_access_failure EXIT

export RANGER_IMAGE=data-platform/ranger:access-smoke
export TRINO_IMAGE
TRINO_IMAGE=$(awk '$1 == "trino_image:" {print $2}' deploy/ansible/install-access.yml)
for role in ranger trino; do
  cp -R "deploy/compose/$role" "$smoke_dir/"
  cat > "$smoke_dir/$role/network.yaml" <<EOF
networks:
  default:
    name: analytics-smoke
    external: true
services:
  $role:
    networks:
      default:
        aliases: [dp-$role.smoke.internal]
EOF
done

dc postgres exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres <<'SQL'
CREATE ROLE ranger LOGIN PASSWORD 'test-db-ranger-password';
CREATE DATABASE ranger OWNER ranger;
SQL

sed -e 's/{{ demo_dns_suffix }}/smoke.internal/g' \
  -e 's/{{ database_passwords.ranger }}/test-db-ranger-password/g' \
  -e 's/{{ access_passwords.ranger_admin }}/RangerSmokeAdmin1!/g' \
  -e 's/{{ access_passwords.ranger_tagsync }}/RangerSmokeTagsync1!/g' \
  -e 's/{{ access_passwords.ranger_usersync }}/RangerSmokeUsersync1!/g' \
  -e 's/{{ access_passwords.ranger_keyadmin }}/RangerSmokeKeyadmin1!/g' \
  "$smoke_dir/ranger/install-overrides.properties.j2" > "$smoke_dir/ranger/install-overrides.properties"

docker buildx build --load --tag "$RANGER_IMAGE" images/ranger
dc ranger up -d
for attempt in {1..48}; do
  if curl -fsS --max-time 4 --user 'admin:RangerSmokeAdmin1!' \
    http://localhost:6080/service/public/v2/api/servicedef/name/trino | jq -e '.name == "trino"' >/dev/null; then
    break
  fi
  sleep 5
done
printf '%s\n' 'RangerSmokeAdmin1!' |
  python3 "$smoke_dir/ranger/seed-policies.py" http://localhost:6080 dp-trino.smoke.internal

mkdir -p "$smoke_dir/trino/catalog" "$smoke_dir/trino/tls"
sed 's/{{ demo_dns_suffix }}/smoke.internal/g' \
  "$smoke_dir/trino/lakehouse.properties.j2" > "$smoke_dir/trino/catalog/lakehouse.properties"
sed 's/{{ demo_dns_suffix }}/smoke.internal/g' \
  "$smoke_dir/trino/ranger-trino-security.xml.j2" > "$smoke_dir/trino/ranger-trino-security.xml"
sed 's/{{ access_passwords.trino_shared_secret }}/trino-smoke-shared-secret/g' \
  "$smoke_dir/trino/config.properties.j2" > "$smoke_dir/trino/config.properties"
printf '%s\n' 'TrinoSmokePassword1!' | htpasswd -nBi -C 10 analyst > "$smoke_dir/trino/password.db"
openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj '/CN=localhost' \
  -addext 'subjectAltName=DNS:localhost' -keyout "$smoke_dir/trino/tls/server.key" \
  -out "$smoke_dir/trino/tls/server.crt"
cat "$smoke_dir/trino/tls/server.key" "$smoke_dir/trino/tls/server.crt" > "$smoke_dir/trino/tls/server.pem"

dc trino up -d
run_query() {
  printf '%s\n' 'TrinoSmokePassword1!' |
    dc trino exec -T trino sh -ec 'IFS= read -r TRINO_PASSWORD; export TRINO_PASSWORD; exec trino \
      --server https://localhost:8443 --truststore-path /etc/trino/server.crt \
      --user analyst --password --output-format TSV --execute "$1"' sh "$1"
}

allowed_output="$smoke_dir/allowed"
for attempt in {1..16}; do
  if run_query 'SELECT marker FROM lakehouse.install.allowed' > "$allowed_output" &&
    grep -Fxq 42 "$allowed_output"; then
    break
  fi
  sleep 5
done
grep -Fx 42 "$allowed_output"
if run_query 'SELECT marker FROM lakehouse.install.restricted' > "$smoke_dir/denied" 2>&1; then
  echo 'Expected Ranger to deny the restricted table' >&2
  exit 1
fi
grep -E 'Access Denied: Cannot select.*\brestricted\b' "$smoke_dir/denied"

run_query "SELECT schema_name FROM lakehouse.information_schema.schemata WHERE schema_name = 'install'" |
  grep -Fx install
run_query "SELECT table_name FROM lakehouse.information_schema.tables WHERE table_schema = 'install' AND table_name = 'allowed'" |
  grep -Fx allowed
