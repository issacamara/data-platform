#!/bin/sh
# Create the demo HTTPS key pair in the current directory, or renew it within 30 days of expiry.
# Usage: ensure-cert.sh DNS_NAME. Files are rewritten in place because the container bind-mounts them.
set -eu
dns=${1:?specify the DNS name}
if openssl x509 -in server.pem -noout -checkend 2592000 >/dev/null 2>&1; then exit 0; fi
umask 077
openssl req -x509 -newkey rsa:3072 -nodes -days 90 -subj '/CN=dp-trino' \
  -addext "subjectAltName=DNS:localhost,DNS:dp-trino,DNS:$dns" \
  -keyout server.key -out server.crt
cat server.key server.crt > server.pem
chmod 0444 server.pem server.crt
echo 'Created Trino certificate'
