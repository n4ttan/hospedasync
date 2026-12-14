# Matriz de autorizacao

| Endpoint | Acesso |
|---|---|
| GET `/`, GET `/login`, GET `/health`, `/static/*`, POST `/auth/login`, POST `/auth/register` | publico (cadastro publico sempre cria `traveler`) |
| GET `/auth/me`, GET `/api/hotels/search`, GET `/api/places/geocode`, GET `/api/hotels/within`, GET `/api/nearby` | qualquer usuario autenticado (`traveler`, `analyst`, `admin`) |
| GET `/hotels`, GET `/history`, POST `/jobs/dispatch`, POST `/sweeps`, GET `/sweeps/{id}`, GET `/registry/nodes`, GET `/api/system/status` | analyst (`admin` tambem) |
| GET `/locks`, GET `/locks/{hotel}`, GET `/coordination/*`, POST `/hotels/refresh`, POST `/auth/users`, GET `/metrics` | admin |
| POST `/registry/register`, GET `/internal/hotels` | servico (HMAC `X-Service-*` com `SERVICE_SECRET`) |

## Modelo de ameacas (resumo)
- **TLS na borda e enlaces internos**: Nginx termina HTTPS (TLS 1.2/1.3) como única entrada publicada e reencaminha via HTTPS verificado ao gateway. Gateway–workers, workers entre si, RabbitMQ (`amqps://`), Redis (`rediss://`) e PostgreSQL + replicação (`sslmode=verify-full`) usam TLS validado pela CA do projeto (`deploy/tls/material/ca.pem`). Veja [tls-ca-local.md](tls-ca-local.md).
- **JWT**: autentica e autoriza usuarios (HS256, `iss`/`aud` validados, 30 min, papel lido do banco); nao ha revogacao por token (apenas expiracao/desativacao do usuario) e o segredo unico compromete todos os tokens.
- **HMAC de servico**: impede registro falso de workers e adulteracao de endpoint/worker_id; janela de 60 s permite replay dentro dela.
- **Rede privada / Security Groups**: so 80/443 publicos; protegem portas internas, mas nao contra um host interno comprometido.
- **Rate limit** (nginx + 5 falhas/min no app): mitiga forca bruta; contadores em memoria sao por processo e nao protegem contra ataque distribuido.
- Fora de escopo: WAF, auditoria centralizada, rotacao automatica de segredos, mTLS (certificado de cliente por servico).

## Autenticação entre serviços

Toda chamada interna carrega `X-Service-Id`, `X-Timestamp` e `X-Service-Signature`
(HMAC-SHA256 com `SERVICE_SECRET`, em `shared/servicetoken.py`). Nas chamadas de rota, o MAC cobre
`id|MÉTODO|path|timestamp`; assim, uma assinatura capturada de `/leader` não vale para `/coordinator`
nem para outro método. Tolerância de relógio de 60 s. Falha fechada: `SERVICE_SECRET` vazio
faz o receptor recusar tudo (401) e o emissor não assina.

| Chamador | Rota (destino) | Mecanismo |
|---|---|---|
| Worker | `POST /registry/register` (gateway) | HMAC (id + endpoint + timestamp) |
| Worker (scheduler) | `GET /internal/hotels` (gateway) | HMAC (id + `internal:hotels` + timestamp) |
| Gateway (`api-gateway`) | `POST /scrape` (worker) | HMAC de requisição (`require_peer`) |
| Gateway (`api-gateway`) | `GET /leader`, `GET /events` (worker) | HMAC de requisição (`require_peer`) |
| Worker (`WORKER_ID`) | `POST /election`, `POST /coordinator` (outro worker) | HMAC de requisição (`require_peer`) |
| Docker healthcheck / monitor de líder | `GET /health` (worker) | Público, sem assinatura (só estado básico) |

### Limite honesto

Todos os enlaces internos com credenciais ou dados agora usam TLS com verificação de certificado do servidor pela CA do projeto (`deploy/tls/material/ca.pem`), garantindo confidencialidade em trânsito contra escuta passiva. A assinatura HMAC continua garantindo **autenticidade e integridade** da chamada de serviço, com tolerância de 60 s (replay possível nessa janela) e segredo compartilhado entre os nós; como próximo passo, pode-se evoluir para mTLS com certificado distinto por serviço e segredos rotacionados.
