#!/usr/bin/env bash
# Ephemeral GitHub runner only. Local aliases stand in for the three GCE VMs.
set -euo pipefail
root=$PWD
mkdir -p /opt/platform/{catalog,tls}
cd /opt/platform
cp "$root/deploy/compose/postgres/provision.sql" .
cp "$root/deploy/compose/trino/password-authenticator.properties" .
sed 's/{{ access_passwords.trino_shared_secret }}/fixture-secret/' "$root/deploy/compose/trino/config.properties.j2" > config.properties
printf 'connector.name=memory\n' > catalog/lakehouse.properties
htpasswd -nbBC 10 analyst Admin1234567 > password.db
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=dp-trino \
  -addext subjectAltName=DNS:localhost,DNS:dp-trino -keyout tls/key -out tls/server.crt
cat tls/key tls/server.crt > tls/server.pem
chmod 444 tls/server.pem
cat > compose.yaml <<'YAML'
services: {}
YAML
cat > compose.override.yaml <<'YAML'
services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: fixture-only
    volumes: ["./provision.sql:/opt/provision.sql:ro"]
    networks:
      default:
        aliases: [dp-postgres]
  dp-trino:
    image: trinodb/trino@sha256:53ae4217c7cf8447d620ac5d84c3d1f5b1f60677d1fd369ee5b6572fb08bceae
    volumes:
      - ./config.properties:/etc/trino/config.properties:ro
      - ./password-authenticator.properties:/etc/trino/password-authenticator.properties:ro
      - ./password.db:/etc/trino/password.db:ro
      - ./catalog:/etc/trino/catalog:ro
      - ./tls/server.pem:/etc/trino/server.pem:ro
      - ./tls/server.crt:/etc/trino/server.crt:ro
YAML
docker compose up -d
sql() {
  docker compose exec -T -e TRINO_PASSWORD=Admin1234567 dp-trino trino \
    --server https://localhost:8443 --truststore-path /etc/trino/server.crt \
    --user analyst --password --execute "$1"
}
for _ in {1..60}; do
  if sql 'SELECT 1'; then break; fi
  sleep 3
done
sql 'CREATE SCHEMA lakehouse.install'
sql 'CREATE TABLE lakehouse.install.allowed AS SELECT 42 AS marker'
