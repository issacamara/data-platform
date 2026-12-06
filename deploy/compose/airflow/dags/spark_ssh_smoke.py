from datetime import datetime

from airflow.providers.ssh.operators.ssh import SSHOperator
from airflow.sdk import DAG

# The Spark host forces its own command, so the text below is only a label.
with DAG("spark_ssh_smoke", start_date=datetime(2026, 1, 1), schedule=None, catchup=False):
    SSHOperator(task_id="spark_version", ssh_conn_id="spark_ssh", command="spark-version", cmd_timeout=120)
