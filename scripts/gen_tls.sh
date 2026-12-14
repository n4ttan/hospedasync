#!/usr/bin/env bash
# Emita na máquina do operador. Para AWS, informe os três IPs privados pelo ambiente.
set -euo pipefail
umask 077
root="$(cd "$(dirname "$0")/.." && pwd)"
out="${TLS_DIR:-$root/deploy/tls/material}"
mkdir -p "$out"
chmod 700 "$out"
if [[ ! -e "$out/ca-key.pem" && ! -e "$out/ca.pem" ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 730 \
    -keyout "$out/ca-key.pem" -out "$out/ca.pem" -subj '/CN=HospedaSync demo CA' \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign'
fi
openssl x509 -in "$out/ca.pem" -checkend 86400 -noout
test -s "$out/ca-key.pem"
tmp="$(mktemp -d "$out/.issue.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
for name in edge api-gateway redis-lock rabbitmq postgres-db postgres-replica worker-01 worker-02 worker-03; do
  case "$name" in
    edge) extra_ip="${1:-}";;
    api-gateway|redis-lock|rabbitmq) extra_ip="${EDGE_IP:-}";;
    worker-01|worker-02|postgres-db) extra_ip="${WA_IP:-}";;
    *) extra_ip="${WB_IP:-}";;
  esac
  san="DNS:$name,DNS:localhost,IP:127.0.0.1"
  [[ -z "$extra_ip" ]] || san+=",IP:$extra_ip"
  if [[ "$name" == edge && -n "${2:-}" ]]; then san+=",DNS:$2"; fi
  dst="$out/$name"
  mkdir -p "$dst"
  if [[ -s "$dst/key.pem" && -f "$dst/san" && "$(cat "$dst/san")" == "$san" ]] &&
     openssl verify -CAfile "$out/ca.pem" "$dst/cert.pem" >/dev/null 2>&1 &&
     openssl x509 -in "$dst/cert.pem" -checkend 604800 -noout >/dev/null; then continue; fi
  openssl req -new -newkey rsa:2048 -nodes -keyout "$tmp/key" -out "$tmp/csr" -subj "/CN=$name"
  printf 'subjectAltName=%s\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n' "$san" > "$tmp/ext"
  openssl x509 -req -in "$tmp/csr" -CA "$out/ca.pem" -CAkey "$out/ca-key.pem" \
    -set_serial "0x$(openssl rand -hex 16)" -days 90 -sha256 -extfile "$tmp/ext" -out "$tmp/cert"
  install -m 600 "$tmp/key" "$dst/key.pem"
  install -m 644 "$tmp/cert" "$dst/cert.pem"
  install -m 644 "$out/ca.pem" "$dst/ca.pem"
  printf '%s\n' "$san" > "$dst/san"
done
