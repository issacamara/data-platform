# syntax=docker/dockerfile:1.7
FROM eclipse-temurin@sha256:06a8d63a1eadcea9d40af631e1a1ae98a89610d1c077f768f80a39fd37a9db12

RUN apt-get update \
    && apt-get install -y --no-install-recommends bc procps python3 xmlstarlet \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0755 /usr/share/java \
    && useradd --create-home --user-group --shell /bin/bash ranger
ADD --chmod=0644 --checksum=sha256:8d322bd789ba8a0ed66ed99b2b7929dac964675c513305eb00d01bcaaa221a21 https://repo.maven.apache.org/maven2/org/apache/ranger/ranger-distro/2.6.0/ranger-distro-2.6.0-admin.tar.gz /tmp/ranger-admin.tar.gz
ADD --chmod=0644 --checksum=sha256:2a32a9dcbc42d67a50ad3a0de5efd102c8d2be46720045f2cbd6689f160ab7c7 https://repo.maven.apache.org/maven2/org/postgresql/postgresql/42.7.8/postgresql-42.7.8.jar /usr/share/java/postgresql.jar
RUN mkdir -p /opt/ranger/admin /var/log/ranger /var/run/ranger \
    && tar -xzf /tmp/ranger-admin.tar.gz --strip-components=1 -C /opt/ranger/admin \
    && rm /tmp/ranger-admin.tar.gz \
    && chown -R ranger:ranger /opt/ranger /var/log/ranger /var/run/ranger

ENV RANGER_ADMIN_LOG_DIR=/var/log/ranger \
    RANGER_PID_DIR_PATH=/var/run/ranger
USER ranger
WORKDIR /opt/ranger/admin
