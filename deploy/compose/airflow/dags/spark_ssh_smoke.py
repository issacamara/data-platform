from datetime import datetime

from airflow.providers.ssh.operators.ssh import SSHOperator
from airflow.sdk import DAG

# The Spark host allow-lists these exact command names and runs fixed jobs.
with DAG("spark_ssh_smoke", start_date=datetime(2026, 1, 1), schedule=None, catchup=False):
    SSHOperator(task_id="spark_version", ssh_conn_id="spark_ssh", command="spark-version", cmd_timeout=120)
    SSHOperator(task_id="smoke_iceberg", ssh_conn_id="spark_ssh", command="smoke_iceberg", cmd_timeout=180)
