"""Read the Iceberg marker tables with PySpark and print them as 'markers=<allowed>:<restricted>'."""
from pyspark.sql import SparkSession

spark = SparkSession.builder.appName("smoke-iceberg").getOrCreate()
allowed = spark.table("lakehouse.install.allowed").first().marker
restricted = spark.table("lakehouse.install.restricted").first().marker
print(f"markers={allowed}:{restricted}")
spark.stop()
