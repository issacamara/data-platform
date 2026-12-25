"""One DAG per data product, from the registry entries `dpctl deploy` writes (data-product-kit deploy contract, point 4)."""
import json
import logging
import os
from datetime import datetime

import boto3
from airflow.providers.ssh.operators.ssh import SSHOperator
from airflow.sdk import DAG
from botocore.config import Config

log = logging.getLogger(__name__)


def registry():
    # shortcut: reads S3 on every DAG parse; fine for tens of products, cache it if parsing gets slow.
    client = boto3.client("s3", endpoint_url=os.environ["DP_S3_ENDPOINT"], config=Config(s3={"addressing_style": "path"}))
    bucket = os.environ.get("DP_REGISTRY_BUCKET", "dp-registry")
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="products/")
    try:
        for page in pages:
            for item in page.get("Contents", []):
                yield item["Key"], client.get_object(Bucket=bucket, Key=item["Key"])["Body"].read()
    except client.exceptions.NoSuchBucket:
        return  # no product deployed yet


def build(product):
    with DAG(
        f"dp_{product['id'].replace('-', '_')}",
        start_date=datetime(2026, 1, 1),
        schedule=product.get("schedule"),
        catchup=False,
        max_active_runs=1,
        tags=["data-product", product["id"]],
        auto_register=False,  # a DAG that fails halfway must not load without its remaining jobs
    ) as dag:
        previous = None
        for job in product["jobs"]:
            # The Spark host validates every argument again before running anything.
            task = SSHOperator(
                task_id=f"{job['layer']}.{job['name']}",
                ssh_conn_id="spark_ssh",
                command=f"product-job {product['bucket']} {product['version']} {job['layer']} {job['name']}",
                cmd_timeout=3600,
            )
            if previous:
                previous >> task
            previous = task
    return dag


for key, body in registry():
    try:
        product_dag = build(json.loads(body))
    except Exception:  # one bad entry must not take down the other products
        log.exception("Skipped invalid registry entry %s", key)
        continue
    globals()[product_dag.dag_id] = product_dag
