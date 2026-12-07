#!/bin/sh
# Trust both the deployment CA and external HTTPS providers.
set -eu
cat /etc/ssl/certs/ca-certificates.crt /tls/ca.pem > /tmp/hospeda-trust.pem
export SSL_CERT_FILE=/tmp/hospeda-trust.pem
exec uvicorn main:app --host 0.0.0.0 --port "${PORT:-8000}" \
  --ssl-certfile /tls/cert.pem --ssl-keyfile /tls/key.pem
