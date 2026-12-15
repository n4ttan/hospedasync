# TLS com Let's Encrypt na AWS (opcional)

Não aceite avisos de certificado no navegador ou em clientes. Para demonstração com a CA do projeto, use `scripts/gen_tls.sh` e configure a confiança conforme [tls-ca-local.md](tls-ca-local.md). Para um domínio público, use Let's Encrypt:

1. **Subdominio gratis**: crie uma conta em DuckDNS (ou No-IP), registre `meuapp.duckdns.org`
   apontando para o IP publico (Elastic IP) da EC2.
2. **Security Group** da EC2: liberar 80 e 443 de `0.0.0.0/0`; 22 apenas do seu IP. Nao exponha
   5432, 6379, 5672, 15672, 8000 nem as portas dos workers.
3. **Emitir o certificado** (nginx ainda parado, porta 80 livre):
   ```bash
   sudo apt install -y certbot
   sudo certbot certonly --standalone -d meuapp.duckdns.org -m voce@email.com --agree-tos -n
   ```
4. **Instalar no diretório realmente montado pelo compose AWS** (`deploy/tls/material/edge`):
   ```bash
   sudo install -m 644 /etc/letsencrypt/live/meuapp.duckdns.org/fullchain.pem deploy/tls/material/edge/cert.pem
   sudo install -m 600 /etc/letsencrypt/live/meuapp.duckdns.org/privkey.pem deploy/tls/material/edge/key.pem
   ```
   Preserve `deploy/tls/material/edge/ca.pem`: ele valida o certificado upstream do API Gateway e não deve ser substituído pela cadeia pública. Nunca copie `privkey.pem` aos clientes nem versione a chave privada.
5. Suba/recarregue o compose; configure `TLS_CA_FILE` do cliente para o bundle público de CAs confiáveis do sistema (por exemplo `/etc/ssl/certs/ca-certificates.crt` em Debian/Ubuntu). Teste `curl --disable --fail --show-error --cacert "$TLS_CA_FILE" -I https://meuapp.duckdns.org/health` e `curl --disable -I http://meuapp.duckdns.org/health` (deve redirecionar para HTTPS).
6. **Renovacao** (validade 90 dias): cron semanal
   atualize `cert.pem` e `key.pem` pelos caminhos acima, valide permissões/cadeia e faça reload controlado do Nginx. Não sobrescreva a CA privada/interna.
   Se a porta 80 estiver ocupada pelo Nginx, use `--webroot -w /var/www/certbot` (o nginx.conf serve `/.well-known/acme-challenge/`; monte esse diretório no container).
