# syntax=docker/dockerfile:1.7
FROM apache/spark@sha256:e837540b1b680e7e2b1e2801f0828c6ff59f5d62b09d30a1b0097a020bd83dd4

# Spark 3.5.5, Scala 2.12, Iceberg 1.8.1.
ADD --chmod=0644 --checksum=sha256:a42f6e3f89943ddc67d35738f822396970d0c83d5688c7614099a810aeabf9e0 https://repo.maven.apache.org/maven2/org/apache/iceberg/iceberg-spark-runtime-3.5_2.12/1.8.1/iceberg-spark-runtime-3.5_2.12-1.8.1.jar /opt/spark/jars/iceberg-spark-runtime-3.5_2.12-1.8.1.jar
ADD --chmod=0644 --checksum=sha256:31aeb0880fbdcf9b240326cc0a90a108159c3420a6c0e38bc70d3ade7ea97dd1 https://repo.maven.apache.org/maven2/org/apache/iceberg/iceberg-aws-bundle/1.8.1/iceberg-aws-bundle-1.8.1.jar /opt/spark/jars/iceberg-aws-bundle-1.8.1.jar

# Match the Kafka connector to Spark and include its runtime dependencies.
ADD --chmod=0644 --checksum=sha256:26e2ada52ed32d9310960749da074f3bfa9c20354c282303d1bd87b78856814c https://repo.maven.apache.org/maven2/org/apache/spark/spark-sql-kafka-0-10_2.12/3.5.5/spark-sql-kafka-0-10_2.12-3.5.5.jar /opt/spark/jars/spark-sql-kafka-0-10_2.12-3.5.5.jar
ADD --chmod=0644 --checksum=sha256:475f1ba3d06afef4ab0ddb9e27f0490c07c1f5870212c7f178e7dfbbc433ec1d https://repo.maven.apache.org/maven2/org/apache/spark/spark-token-provider-kafka-0-10_2.12/3.5.5/spark-token-provider-kafka-0-10_2.12-3.5.5.jar /opt/spark/jars/spark-token-provider-kafka-0-10_2.12-3.5.5.jar
ADD --chmod=0644 --checksum=sha256:9d0a9058c8ede79db6e54ae378ed16fe8d1bead2894635a4aa6aa0b7981668c6 https://repo.maven.apache.org/maven2/org/apache/kafka/kafka-clients/3.4.1/kafka-clients-3.4.1.jar /opt/spark/jars/kafka-clients-3.4.1.jar
ADD --chmod=0644 --checksum=sha256:ea0505ee7515e58b1ac0e686e4d1a5d9f7d808e251a61bc371aa0595b9963f83 https://repo.maven.apache.org/maven2/org/apache/commons/commons-pool2/2.11.1/commons-pool2-2.11.1.jar /opt/spark/jars/commons-pool2-2.11.1.jar
