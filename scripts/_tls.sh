#!/usr/bin/env bash

_HS_CURL_TLS=()

_hs_prepare_tls() {
  local url="${1:-}"
  _HS_CURL_TLS=()
  case "$url" in
    https://*)
      if [ -z "${TLS_CA_FILE:-}" ]; then
        printf 'Erro: TLS_CA_FILE deve apontar para uma CA confiável para chamadas HTTPS.\n' >&2
        return 2
      fi
      if [ ! -f "$TLS_CA_FILE" ] || [ ! -r "$TLS_CA_FILE" ]; then
        printf 'Erro: TLS_CA_FILE não existe ou não pode ser lido: %s\n' "$TLS_CA_FILE" >&2
        return 2
      fi
      _HS_CURL_TLS=(--cacert "$TLS_CA_FILE")
      ;;
    http://*) ;;
    *)
      printf 'Erro: URL do gateway deve começar com http:// ou https://.\n' >&2
      return 2
      ;;
  esac
}

_hs_curl() {
  local arg url="${GW:-${GATEWAY_URL:-}}"
  for arg in "$@"; do
    case "$arg" in
      http://*|https://*) url="$arg" ;;
    esac
  done
  _hs_prepare_tls "$url" || return $?
  command curl --disable "${_HS_CURL_TLS[@]}" "$@"
}
