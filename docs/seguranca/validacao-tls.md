# Validação TLS nos clientes HospedaSync

Os scripts que chamam um gateway HTTPS exigem `TLS_CA_FILE`. O arquivo deve existir, ser legível e conter a CA confiável (ou o certificado autoassinado usado como âncora de confiança). `curl --cacert` mantém a validação da cadeia e do hostname/IP da URL; erros de certificado fazem a chamada falhar. Os scripts também iniciam o curl sem ler configurações locais do `.curlrc`, para impedir que opções locais alterem a política de TLS.

## Configuração do cliente

Para a CA de demonstração local:

```bash
bash scripts/gen_tls.sh
export TLS_CA_FILE="$PWD/deploy/tls/material/ca.pem"
export GATEWAY_URL=https://localhost
test -r "$TLS_CA_FILE"
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" "$GATEWAY_URL/health"
```

Para um gateway com certificado público, configure `TLS_CA_FILE` para o bundle de CAs confiáveis do sistema operacional, por exemplo `/etc/ssl/certs/ca-certificates.crt` em Debian/Ubuntu. Não use um caminho inexistente ou o certificado do servidor quando a cadeia for assinada por uma CA pública.

Para o certificado da CA de demonstração AWS, a URL deve corresponder ao IP ou DNS presente no SAN do certificado de EDGE. Configure `TLS_CA_FILE` com `deploy/tls/material/ca.pem`, o certificado público da CA. Nunca distribua `ca-key.pem` ou chaves privadas de serviço.

Os scripts não solicitam permissões de localização nem têm relação com o armazenamento das chaves TLS. Não copie a chave privada do servidor para o computador cliente.

## Verificações do certificado

Verifique período de validade e SAN do certificado instalado no servidor:

```bash
openssl x509 -in deploy/tls/material/edge/cert.pem -noout -dates -ext subjectAltName
openssl x509 -in deploy/tls/material/edge/cert.pem -checkend 0 -noout
```

Confirme o endpoint usando o hostname/IP real que consta no SAN:

```bash
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" "https://<hostname-ou-ip>/health"
```

Uma CA ausente/inacessível gera erro de configuração antes da chamada. Uma CA incorreta, certificado expirado ou hostname incompatível resulta em erro de validação TLS pelo curl. Não ignore esses erros; corrija a cadeia, o SAN, a validade ou o caminho da CA.

## Distribuição segura da CA

- Compartilhe somente o certificado público da CA ou o certificado autoassinado público exigido pelo cliente.
- Distribua-o por um canal confiável e compare sua impressão digital por um canal independente.
- Mantenha `ca-key.pem` e `privkey.pem` restritos ao host/procedimento que emite ou termina TLS; nunca os versione, coloque em imagem de container ou envie aos clientes.
- Ao substituir/rotacionar a CA, atualize a confiança nos clientes por canal autenticado e valide o endpoint antes de remover a confiança antiga.

Detalhes sobre a CA de demonstração local estão em [tls-ca-local.md](tls-ca-local.md); o uso de certificado público está em [tls-letsencrypt.md](tls-letsencrypt.md).
