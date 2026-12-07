#!/bin/sh
# Replica hot standby: na primeira subida faz pg_basebackup -R do primario (com slot e TLS verificado).
set -e
PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PRIMARY_HOST="${PRIMARY_HOST:-postgres-db}"
SLOT="${REPLICA_SLOT:-replica_slot}"
export PGPASSWORD="${REPLICATOR_PASSWORD:-replicatorpassword}"

TLS_FLAGS=""
if [ -s /tls/cert.pem ] && [ -s /tls/key.pem ] && [ -s /tls/ca.pem ]; then
  mkdir -p /run/hospeda-tls
  cp /tls/key.pem /run/hospeda-tls/key.pem
  chown postgres:postgres /run/hospeda-tls/key.pem
  chmod 600 /run/hospeda-tls/key.pem
  cp /tls/ca.pem /tls/cert.pem /run/hospeda-tls/
  chmod 644 /run/hospeda-tls/ca.pem /run/hospeda-tls/cert.pem
  export PGSSLMODE=verify-full
  export PGSSLROOTCERT=/run/hospeda-tls/ca.pem
  TLS_FLAGS="-c ssl=on -c ssl_cert_file=/run/hospeda-tls/cert.pem -c ssl_key_file=/run/hospeda-tls/key.pem -c ssl_ca_file=/run/hospeda-tls/ca.pem -c hba_file=/etc/postgresql/pg_hba.conf"
fi

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  echo "[replica] PGDATA vazio: pg_basebackup de $PRIMARY_HOST"
  mkdir -p "$PGDATA" && chown postgres:postgres "$PGDATA" && chmod 700 "$PGDATA"
  CONN_OPTS="host=$PRIMARY_HOST user=replicator"
  if [ -n "$TLS_FLAGS" ]; then
    CONN_OPTS="$CONN_OPTS sslmode=verify-full sslrootcert=/run/hospeda-tls/ca.pem"
  fi
  su-exec postgres pg_basebackup -d "$CONN_OPTS" -D "$PGDATA" \
    -R -X stream -S "$SLOT" -C --no-password -P || {
      echo "[replica] slot ja existe, tentando sem -C"
      rm -rf "$PGDATA"/* "$PGDATA"/.[!.]* 2>/dev/null || true
      su-exec postgres pg_basebackup -d "$CONN_OPTS" -D "$PGDATA" \
        -R -X stream -S "$SLOT" --no-password -P
    }
fi
exec docker-entrypoint.sh postgres -c hot_standby=on $TLS_FLAGS
