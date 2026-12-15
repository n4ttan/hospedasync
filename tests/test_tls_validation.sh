#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
SERVER_PID=""
trap 'if [ -n "$SERVER_PID" ]; then kill "$SERVER_PID" 2>/dev/null || true; fi; rm -rf "$TMP"' EXIT

command -v openssl >/dev/null
command -v curl >/dev/null
command -v python3 >/dev/null
source "$ROOT/scripts/_tls.sh"

fail() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$1"; }

openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 2 \
  -keyout "$TMP/ca-a.key" -out "$TMP/ca-a.pem" -subj '/CN=TLS test CA A' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' >/dev/null 2>&1
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 2 \
  -keyout "$TMP/ca-b.key" -out "$TMP/ca-b.pem" -subj '/CN=TLS test CA B' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -keyout "$TMP/server.key" \
  -out "$TMP/server.csr" -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost' >/dev/null 2>&1
printf 'subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' > "$TMP/server.ext"
openssl x509 -req -in "$TMP/server.csr" -CA "$TMP/ca-a.pem" -CAkey "$TMP/ca-a.key" \
  -CAcreateserial -days 2 -sha256 -extfile "$TMP/server.ext" -out "$TMP/server.pem" >/dev/null 2>&1

mkdir "$TMP/newcerts"
: > "$TMP/index.txt"
printf '1000\n' > "$TMP/serial"
cat > "$TMP/ca.cnf" <<EOF
[ ca ]
default_ca = ca_default
[ ca_default ]
dir = $TMP
database = \$dir/index.txt
new_certs_dir = \$dir/newcerts
certificate = \$dir/ca-a.pem
private_key = \$dir/ca-a.key
serial = \$dir/serial
default_md = sha256
policy = policy_any
copy_extensions = copy
unique_subject = no
[ policy_any ]
commonName = supplied
EOF
openssl ca -config "$TMP/ca.cnf" -in "$TMP/server.csr" -out "$TMP/expired.pem" \
  -batch -startdate 20200101000000Z -enddate 20210101000000Z >/dev/null 2>&1

if TLS_CA_FILE= _hs_prepare_tls https://localhost >/dev/null 2>"$TMP/no-ca.err"; then
  fail 'HTTPS sem TLS_CA_FILE foi aceito'
fi
grep -q 'TLS_CA_FILE' "$TMP/no-ca.err" || fail 'mensagem para TLS_CA_FILE ausente não foi clara'
pass 'ausência de TLS_CA_FILE é rejeitada com mensagem'

TLS_CA_FILE="$TMP/does-not-exist.pem"
if _hs_prepare_tls https://localhost >/dev/null 2>"$TMP/missing-ca.err"; then
  fail 'caminho de CA inexistente foi aceito'
fi
pass 'arquivo de CA inexistente é rejeitado'

PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
start_server() {
  local cert="$1" key="$2" accepts="$3"
  openssl s_server -quiet -www -accept "127.0.0.1:$PORT" -cert "$cert" -key "$key" -naccept "$accepts" \
    >"$TMP/server.log" 2>&1 &
  SERVER_PID=$!
  sleep 0.3
}
finish_server() {
  wait "$SERVER_PID" 2>/dev/null || true
  SERVER_PID=""
}

GW="https://localhost:$PORT"
unset TLS_CA_FILE
if _hs_prepare_tls "$GW" 2>"$TMP/preflight.err"; then
  fail 'HTTPS preflight sem CA não falhou'
fi
TLS_CA_FILE="$TMP/ca-a.pem"
start_server "$TMP/server.pem" "$TMP/server.key" 3
_hs_curl --fail --silent "$GW/" >/dev/null 2>"$TMP/trusted.err" || fail 'CA confiável foi rejeitada'
pass 'certificado confiável permite conexão HTTPS'
mkdir "$TMP/curl-home"
printf 'insecure\n' > "$TMP/curl-home/.curlrc"
export CURL_HOME="$TMP/curl-home"
if _hs_curl --fail --silent --cacert "$TMP/ca-b.pem" "$GW/" >/dev/null 2>"$TMP/untrusted.err"; then
  fail 'certificado não confiável foi aceito'
fi
pass 'certificado não confiável é rejeitado'
unset CURL_HOME
if _hs_curl --fail --silent "https://127.0.0.1:$PORT/" >/dev/null 2>"$TMP/hostname.err"; then
  fail 'hostname incompatível foi aceito'
fi
pass 'hostname incompatível é rejeitado'
finish_server

PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
GW="https://localhost:$PORT"
start_server "$TMP/expired.pem" "$TMP/server.key" 1
if _hs_curl --fail --silent "$GW/" >/dev/null 2>"$TMP/expired.err"; then
  fail 'certificado expirado foi aceito'
fi
pass 'certificado expirado é rejeitado'
finish_server

bad_var="$(printf '%s_%s' 'CURL' 'INSECURE')"
bad_option="$(printf '%s%s' '--' 'insecure')"
for file in \
  "$ROOT/scripts/_tls.sh" "$ROOT/scripts/_auth.sh" "$ROOT/scripts/aws_demo.sh" \
  "$ROOT/scripts/aws_chaos.sh" "$ROOT/scripts/chaos_demo.sh" "$ROOT/deploy/aws/provision.sh" \
  "$ROOT/deploy/aws/user-data.sh" "$ROOT/README.md" \
  "$ROOT/deploy/aws/README.md" "$ROOT/docs/seguranca/validacao-tls.md" \
  "$ROOT/docs/relatorio/matriz-requisitos.md" "$ROOT/docs/relatorio/roteiro-apresentacao.md"; do
  if grep -qiE "$bad_var|$bad_option|curl[[:space:]]+-[a-zA-Z]*k" "$file"; then
    fail "modo de TLS inseguro encontrado em $file"
  fi
done
pass 'scripts e instruções não contêm modos TLS inseguros'
