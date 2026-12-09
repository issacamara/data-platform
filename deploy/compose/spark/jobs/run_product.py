"""Run one job of a deployed data product: run_product.py BUCKET VERSION LAYER JOB.

Implements point 5 of the data-product-kit deploy contract. Fetches s3://BUCKET/code/VERSION/jobs.zip through Iceberg's S3FileIO (same endpoint and
credentials as the lakehouse catalog, so it works on any S3-compatible store) and runs LAYER/JOB.py.
"""
import io
import re
import runpy
import sys
import tempfile
import zipfile

from pyspark.sql import SparkSession

SAFE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")


def main(bucket, version, layer, job):
    for value in (bucket, version, layer, job):
        if not SAFE.match(value):
            raise SystemExit(f"rejected argument {value!r}")
    if layer not in ("setup", "bronze", "silver", "gold", "dq"):
        raise SystemExit(f"rejected layer {layer!r}")

    spark = SparkSession.builder.appName(f"{bucket}:{layer}.{job}").getOrCreate()
    prefix = "spark.sql.catalog.lakehouse."
    props = {k[len(prefix):]: v for k, v in spark.sparkContext.getConf().getAll() if k.startswith(prefix)}
    jvm = spark._jvm
    fileio = jvm.org.apache.iceberg.aws.s3.S3FileIO()
    fileio.initialize(props)
    buffer = jvm.java.io.ByteArrayOutputStream()
    stream = fileio.newInputFile(f"s3://{bucket}/code/{version}/jobs.zip").newStream()
    try:
        stream.transferTo(buffer)
    finally:
        stream.close()
        fileio.close()

    with tempfile.TemporaryDirectory() as workdir:
        zipfile.ZipFile(io.BytesIO(bytes(buffer.toByteArray()))).extractall(workdir)
        sys.path.insert(0, workdir)  # jobs may import shared helpers bundled next to them
        sys.argv = [f"{layer}/{job}.py"]
        runpy.run_path(f"{workdir}/{layer}/{job}.py", run_name="__main__")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit("usage: run_product.py BUCKET VERSION LAYER JOB")
    main(*sys.argv[1:])
