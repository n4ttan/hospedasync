#!/bin/sh
# Make the mounted key readable only by its service user, regardless of host UID.
set -eu
user="$1"
shift
mkdir -p /run/hospeda-tls
cp /tls/key.pem /run/hospeda-tls/key.pem
chown "$user" /run/hospeda-tls/key.pem
chmod 600 /run/hospeda-tls/key.pem
cp /tls/ca.pem /tls/cert.pem /run/hospeda-tls/
chmod 644 /run/hospeda-tls/ca.pem /run/hospeda-tls/cert.pem
exec "$@"
