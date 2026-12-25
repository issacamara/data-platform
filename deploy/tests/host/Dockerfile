# Stands in for one demo VM in CI: systemd, SSH and its own Docker daemon.
FROM ubuntu:24.04
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
      ca-certificates curl dnsmasq docker-compose-v2 docker.io iproute2 iptables openssh-server openssl python3 sudo systemd systemd-sysv \
    && install -d -m 0755 /opt/platform \
    && install -d -m 0700 /root/.ssh
# Containers cannot reach the outer Docker DNS on 127.0.0.11, so each host forwards it on its bridge address.
RUN printf 'no-resolv\nserver=127.0.0.11\n' > /etc/dnsmasq.d/demo.conf \
    && printf '{"bip":"172.17.0.1/16","dns":["172.17.0.1"]}\n' > /etc/docker/daemon.json
COPY id.pub /root/.ssh/authorized_keys
# Image layers cannot be unpacked on the outer container's own overlay filesystem.
VOLUME /var/lib/docker /var/lib/containerd
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
