# Auxiliar (use com `source`): faz login no Gateway e injeta o JWT em todo `curl` do script.
# Precisa de GW (URL do gateway) e, para HTTPS, TLS_CA_FILE.
_HS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$_HS_ROOT/scripts/_tls.sh"
_hs_prepare_tls "${GW:-}" || return $?
_env() { [ -n "${!1:-}" ] && { printf '%s' "${!1}"; return; }; grep -E "^$1=" "$_HS_ROOT/.env" 2>/dev/null | cut -d= -f2-; }
_hs_token() {
  [ -n "${TOKEN:-}" ] && return 0
  local user password response
  user=$(_env ADMIN_USER)
  password=$(_env ADMIN_PASSWORD)
  [ -n "$user" ] && [ -n "$password" ] || return 0
  response=$(_hs_curl --fail --show-error --silent -X POST "$GW/auth/login" -H 'Content-Type: application/json' \
    -d "{\"username\":\"$user\",\"password\":\"$password\"}") || return $?
  TOKEN=$(printf '%s' "$response" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' 2>/dev/null) || {
    printf 'Erro: resposta inválida do endpoint de autenticação.\n' >&2
    return 1
  }
  if [ -z "$TOKEN" ]; then
    printf 'Erro: o endpoint de autenticação não retornou um token.\n' >&2
    return 1
  fi
}
curl() {
  _hs_token || return $?
  _hs_curl -H "Authorization: Bearer ${TOKEN:-}" "$@"
}
