# CA de Demonstração e TLS Interno — Confiar e Remover

A stack usa uma CA local de demonstração gerada por `scripts/gen_tls.sh` em `deploy/tls/material/ca.pem` (não versionada no Git). O Nginx publica apenas `80` (redirecionando para `443`) e `443` com TLS 1.2/1.3 e certificado válido para `localhost` e `127.0.0.1` (`deploy/tls/material/edge/`).

Todos os enlaces internos com dados ou credenciais também usam TLS com verificação pela CA do projeto (`deploy/tls/material/ca.pem`):
- Nginx → `api-gateway` (`https://api-gateway:8000`, `proxy_ssl_verify on`)
- `api-gateway` ↔ `worker-01..03` e entre workers (`https://worker-0X:800X` com `SSL_CERT_FILE`)
- `api-gateway` e workers → `rabbitmq` (`amqps://rabbitmq:5672/`)
- `api-gateway` e workers → `redis-lock` (`rediss://redis-lock:6379/0`)
- `api-gateway` → `postgres-db` e `postgres-replica`, além da replicação WAL (`sslmode=verify-full`)

## 1. Gerar certificados

Local (`localhost`):
```bash
bash scripts/gen_tls.sh
```

AWS (informando os IPs privados e opcionalmente IP público/DNS):
```bash
EDGE_IP=<edge-priv> WA_IP=<wa-priv> WB_IP=<wb-priv> bash scripts/gen_tls.sh <PUBLIC_IP> [DNS]
```

## 2. Confiar na CA de demonstração

### curl (sem instalar no sistema)
```bash
curl --disable --cacert deploy/tls/material/ca.pem https://localhost/health
```

### Ubuntu / Debian (sistema + `curl`)
```bash
sudo cp deploy/tls/material/ca.pem /usr/local/share/ca-certificates/hospedasync-demo-ca.crt
sudo update-ca-certificates
```

### Chrome / Chromium / Edge (Linux — banco NSS do usuário)
```bash
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n "HospedaSync demo CA" -i deploy/tls/material/ca.pem
```

### macOS (Keychain)
```bash
sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain deploy/tls/material/ca.pem
```

### Windows (PowerShell como Administrador)
```powershell
Import-Certificate -FilePath .\deploy\tls\material\ca.pem -CertStoreLocation Cert:\LocalMachine\Root
```

## 3. Remover a confiança após a apresentação

### Ubuntu / Debian
```bash
sudo rm -f /usr/local/share/ca-certificates/hospedasync-demo-ca.crt
sudo update-ca-certificates --fresh
```

### Chrome / Chromium / Edge (Linux)
```bash
certutil -d sql:$HOME/.pki/nssdb -D -n "HospedaSync demo CA"
```

### macOS
```bash
sudo security delete-certificate -c "HospedaSync demo CA" /Library/Keychains/System.keychain
```

### Windows (PowerShell como Administrador)
```powershell
Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $_.Subject -like "*HospedaSync demo CA*" } | Remove-Item
```
