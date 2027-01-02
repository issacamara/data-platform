#!/usr/bin/env bash
# Ephemeral GitHub runner only. Runs the real playbooks against one container per demo VM, then stops and starts them.
set -euo pipefail

: "${HOSTS:?}" "${PLAYBOOKS:?}"
read -ra hosts <<<"$HOSTS"
work=$(mktemp -d)
export TF_VAR_project=ci TF_VAR_zone=smoke IMAGE_REGISTRY=data-platform
export DEMO_DATABASE_PASSWORDS='{"admin":"Admin1234567","metastore":"Admin1234567","ranger":"Admin1234567","airflow":"Admin1234567"}'
export DEMO_ACCESS_PASSWORDS='{"ranger_tagsync":"Admin1234567","ranger_usersync":"Admin1234567","ranger_keyadmin":"Admin1234567","trino_shared_secret":"Admin1234567"}'
export DEMO_NIFI_SECRETS='{"sensitive_props_key":"Admin1234567"}'
export DEMO_OZONE_SECRETS='{"OZONE_ACCESS_KEY_ID":"hadoop","OZONE_SECRET_ACCESS_KEY":"ozone-smoke"}'
export DEMO_CATALOG_SECRETS='{"OPENMETADATA_USER":"ci","OPENMETADATA_PASSWORD":"ci"}'
export ANSIBLE_HOST_KEY_CHECKING=False ANSIBLE_INVENTORY=$work/inventory.ini

report_failure() {
  local status=$?
  if (( status != 0 )); then
    df -h / ; free -m
    for host in "${hosts[@]}"; do
      echo "::group::$host"
      docker exec -w /opt/platform "$host" sh -c 'docker compose ps -a; docker compose logs --no-color --tail 40' || true
      echo '::endgroup::'
    done
  fi
}
trap report_failure EXIT

ssh-keygen -q -t ed25519 -N '' -f "$work/id"
cp deploy/tests/host/Dockerfile "$work/"
docker build --quiet --tag demo-host "$work"
docker network create --subnet 10.42.0.0/24 demo
echo '[platform]' > "$ANSIBLE_INVENTORY"
for host in "${hosts[@]}"; do
  docker run -d --name "$host" --hostname "dp-$host" --privileged --cgroupns private \
    --tmpfs /run --tmpfs /tmp --network demo --network-alias "dp-$host.smoke.c.ci.internal" demo-host
  ip=$(docker inspect --format '{{.NetworkSettings.Networks.demo.IPAddress}}' "$host")
  echo "$host ansible_host=$ip ansible_user=root ansible_ssh_private_key_file=$work/id" >> "$ANSIBLE_INVENTORY"
done
ansible platform -m ansible.builtin.wait_for_connection -a timeout=60
ansible platform -m ansible.builtin.command -a 'timeout 60 sh -c "until docker info >/dev/null 2>&1; do sleep 1; done"'

# The VMs pull these from Artifact Registry. Here they are built once and copied in.
for role in hive spark ranger; do
  if [[ " $HOSTS " == *" $role "* ]]; then
    bash deploy/build-images.sh --load "$role"
    image=$(docker image ls --format '{{.Repository}}:{{.Tag}}' "$IMAGE_REGISTRY/$role")
    docker save "$image" | docker exec -i "$role" docker load
    docker image rm "$image"
  fi
done

for playbook in $PLAYBOOKS; do
  ansible-playbook "deploy/ansible/install-$playbook.yml"
done

# Same order as deploy/lifecycle.sh: start dependencies first, stop them last.
for (( i = ${#hosts[@]} - 1; i >= 0; i-- )); do
  ansible-playbook deploy/ansible/stop-services.yml --limit "${hosts[i]}"
done
for host in "${hosts[@]}"; do
  ansible-playbook deploy/ansible/start-services.yml --limit "$host"
done

if [[ " $HOSTS " == *' airflow '* ]]; then
  # Deploy a one-job product the way the data product kit does, next to an entry Airflow must skip.
  mkdir "$work/jobs"
  cat > "$work/jobs/marker.py" <<'PY'
from pyspark.sql import SparkSession

spark = SparkSession.builder.getOrCreate()
print(f"product-marker={spark.table('lakehouse.install.allowed').first().marker}")
# One quality result, as the kit's gates record it, for the tasks that tell OpenMetadata.
spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.dq")
spark.sql("""CREATE OR REPLACE TABLE lakehouse.dq.check_results USING iceberg AS SELECT 'smoke' AS data_product, 'gold' AS layer,
    'orders' AS table_name, 'a rule' AS rule, 0D AS observed, 'mustBe 0' AS expected, 'Success' AS status,
    CAST(NULL AS string) AS description, current_timestamp() AS check_ts""")
PY
  python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1], "w").write(sys.argv[2], "setup/marker.py")' \
    "$work/jobs.zip" "$work/jobs/marker.py"
  echo '{"id":"smoke","bucket":"dp-smoke","version":"v1","jobs":[{"layer":"setup","name":"marker"}]}' > "$work/smoke.json"
  echo '{' > "$work/broken.json"
  s3=http://$(docker inspect --format '{{.NetworkSettings.Networks.demo.IPAddress}}' ozone):9878
  put() {
    curl -fsS --retry 3 --aws-sigv4 aws:amz:us-east-1:s3 --user hadoop:ozone-smoke -X PUT "$@"
  }
  put "$s3/dp-smoke"
  put "$s3/dp-registry"
  put --data-binary "@$work/jobs.zip" "$s3/dp-smoke/code/v1/jobs.zip"
  put --data-binary "@$work/broken.json" "$s3/dp-registry/products/broken.json"
  put --data-binary "@$work/smoke.json" "$s3/dp-registry/products/smoke.json"
  docker exec -w /opt/platform airflow timeout 300s docker compose exec -T scheduler airflow dags test dp_smoke \
    > "$work/product.log" 2>&1 || { tail -n 80 "$work/product.log"; exit 1; }
  grep -F 'product-marker=42' "$work/product.log"
  # There is no OpenMetadata here: the results are read, then the task is skipped and the run still succeeds.
  grep -E 'publish-run results smoke [0-9]{13} setup\.marker\.success' "$work/product.log"
  grep -F '1 quality rules read' "$work/product.log"
  grep -F 'OpenMetadata was not told: URLError' "$work/product.log"
fi
