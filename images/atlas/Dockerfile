# syntax=docker/dockerfile:1.7
FROM maven@sha256:daa5d635ffdeb1a3c31d12079b6829115214701828e43d61e4e7f6a61640e62c AS build
# Apache publishes only source for Atlas 2.4.0, so build the embedded HBase and Solr distribution.
ADD --chmod=0644 https://archive.apache.org/dist/atlas/2.4.0/apache-atlas-2.4.0-sources.tar.gz /tmp/atlas-src.tar.gz
RUN echo '870bc43d17e7744fb74a71bd3bf0ae4d5243ba741ef26a33c9beb365c46ed95ac366e0f7738368ef0d8cb0f9b5c7a7de3eb2c2666f4c4d0a91c0c0ee58b67c81  /tmp/atlas-src.tar.gz' | sha512sum -c - \
    && mkdir /src && tar -xzf /tmp/atlas-src.tar.gz --strip-components=1 -C /src
# The dashboard build compiles node-sass, which needs Python and a C++ toolchain.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python-is-python3 make g++ \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
ENV MAVEN_OPTS="-Xms2g -Xmx2g"
RUN mvn -B -ntp -T 1 -DskipTests -DskipITs -Drat.skip=true -Pdist,embedded-hbase-solr clean package

FROM eclipse-temurin@sha256:1875de38138b685e8fb03963db7a4bb1427c397c6eeb46f87e9e68ef427fa1b7
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python-is-python3 procps hostname lsof curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --user-group --shell /bin/bash atlas
COPY --from=build /src/distro/target/apache-atlas-2.4.0-server.tar.gz /tmp/atlas.tgz
RUN mkdir -p /opt/atlas \
    && tar -xzf /tmp/atlas.tgz --strip-components=1 -C /opt/atlas \
    && rm /tmp/atlas.tgz \
    && chown -R atlas:atlas /opt/atlas
USER atlas
WORKDIR /opt/atlas
