# syntax=docker/dockerfile:1.7
FROM apache/hive@sha256:b957bb0e698e560d24e162b7549d79f191d58703e92899a886618c317f6e8f30

# Hive 4.1.0 includes Hadoop 3.4.1. Its S3A connector uses AWS SDK v2.24.6.
ADD --chmod=0644 --checksum=sha256:2a32a9dcbc42d67a50ad3a0de5efd102c8d2be46720045f2cbd6689f160ab7c7 https://repo.maven.apache.org/maven2/org/postgresql/postgresql/42.7.8/postgresql-42.7.8.jar /opt/hive/lib/postgresql-42.7.8.jar
ADD --chmod=0644 --checksum=sha256:01334a07e179cae2b7e251f24857f11e3759108c9d6a79dcbe362a4295227da2 https://repo.maven.apache.org/maven2/org/apache/hadoop/hadoop-aws/3.4.1/hadoop-aws-3.4.1.jar /opt/hive/lib/hadoop-aws-3.4.1.jar
ADD --chmod=0644 --checksum=sha256:890bf9f2a80488f7a8aa8277d64d13a9ea3a3cdff8607ef3b63a878d8b467b41 https://repo.maven.apache.org/maven2/software/amazon/awssdk/bundle/2.24.6/bundle-2.24.6.jar /opt/hive/lib/bundle-2.24.6.jar
