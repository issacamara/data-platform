# syntax=docker/dockerfile:1.7
FROM apache/hive@sha256:bd3570dfbc0a988f71f6f20520e03d6f6d6b458e0a1f2baba95d4fde2717b8c9

# Hive 4.0.0 still exposes the Thrift get_table method used by Spark's client.
# Its Hadoop 3.3.6 S3A connector uses AWS SDK v1.12.367.
ADD --chmod=0644 --checksum=sha256:2a32a9dcbc42d67a50ad3a0de5efd102c8d2be46720045f2cbd6689f160ab7c7 https://repo.maven.apache.org/maven2/org/postgresql/postgresql/42.7.8/postgresql-42.7.8.jar /opt/hive/lib/postgresql-42.7.8.jar
ADD --chmod=0644 --checksum=sha256:fba9eb73e6f0f5458355627fe095f5124705d4048551f4d6aa4084777b824c13 https://repo.maven.apache.org/maven2/org/apache/hadoop/hadoop-aws/3.3.6/hadoop-aws-3.3.6.jar /opt/hive/lib/hadoop-aws-3.3.6.jar
ADD --chmod=0644 --checksum=sha256:5e51f896c86c922c254c0184d91a1957929d12c3f1d6fe17aae65909230bc125 https://repo.maven.apache.org/maven2/com/amazonaws/aws-java-sdk-bundle/1.12.367/aws-java-sdk-bundle-1.12.367.jar /opt/hive/lib/aws-java-sdk-bundle-1.12.367.jar
