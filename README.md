# HospedaSync

Plataforma de descoberta geográfica mundial de acomodações e monitoramento de tarifas. A busca de lugares usa OpenStreetMap; cotações reais da Xotelo continuam limitadas ao catálogo de hotéis correspondidos no Rio e são coletadas pelos workers coordenados. O histórico fica em PostgreSQL com réplica e o painel é autenticado.

Trabalho da disciplina de Sistemas Distribuídos. Documentação de apoio:

| Documento | Conteúdo |
|---|---|
| `docs/relatorio/arquitetura.md` | Estilo arquitetural, diagramas (componentes, fluxos, eleição, replicação), tabela de comunicação e esquema de nomes |
| `docs/relatorio/matriz-requisitos.md` | Cada requisito do enunciado, o código que o atende, como comprovar e o status (com as lacunas) |
| `docs/relatorio/roteiro-apresentacao.md` | Roteiro da defesa oral e perguntas prováveis |
| `docs/notas/` | Decisões e evidências por tema (coordenação, mensageria, replicação, falhas, fonte de dados) |
| `docs/seguranca/` | [Auditoria local de Security Groups](docs/seguranca/auditoria-security-groups.md), [checklist AWS manual](docs/seguranca/checklist-aws-manual.md), [rotação de credenciais](docs/seguranca/rotacao-credenciais.md), [validação TLS](docs/seguranca/validacao-tls.md), matriz de autorização e modelo de ameaças |
| `docs/felipe/` | Experimento de consistência e resultados |

---

## Visão geral

O sistema segue o estilo de **microsserviços com API Gateway e pool de workers**, com **fluxo orientado a eventos** pela fila RabbitMQ.

* **Nginx (`deploy/nginx/nginx.conf`):** única porta pública (80 redireciona para 443). Termina TLS, aplica limite de requisições e cabeçalhos de segurança.
* **API Gateway (`api-gateway/`):** FastAPI. Autentica (JWT), autoriza por papel, resolve o hotel no catálogo, despacha cotações síncronas com lock e failover entre workers, publica varreduras na fila, consome os resultados e grava no PostgreSQL. Serve o painel (`api-gateway/static/index.html`).
* **Workers (`workers/`, `worker-01` a `worker-03`):** consultam a Xotelo, consomem jobs da fila, disputam locks por hotel, elegem um líder (Bully) e o líder agenda varreduras periódicas.
* **RabbitMQ:** filas de jobs, resultados e dead-letter; exchange fanout para eventos do cluster.
* **Redis:** locks por hotel (`SET NX EX`), contadores de varredura e cache compartilhado de cotações.
* **PostgreSQL 15:** primário e réplica por streaming replication. Leitura forte no primário e eventual na réplica.

### Fonte de dados real

As cotações vêm da API **Xotelo** (`https://data.xotelo.com/api`), com base nos dados do TripAdvisor. O catálogo atual de hotéis correspondidos fica em `api-gateway/data/hotels_rio.json` e é carregado no banco na primeira subida (`api-gateway/hotels.py`); cada registro tem um `hotel_key`. A busca usa Nominatim para geocodificação e combina acomodações do OpenStreetMap com hotéis cadastrados no catálogo Xotelo que estejam dentro do raio escolhido. Se o Overpass estiver indisponível, os hotéis cadastrados no raio continuam sendo exibidos. Os resultados têm links de busca por nome e coordenadas no Google Maps; abrir esses links não exige chave de API. As fotos dos resultados geográficos vêm somente do Google Places, quando há uma correspondência única e próxima; sem uma fonte verificável, a interface informa que a fotografia está indisponível. Não se fabricam fotos, avaliações, disponibilidade ou preços quando a fonte não os fornece.

As tarifas retornadas pela Xotelo são preços observados por agência de reserva; elas não confirmam disponibilidade nem total final. O catálogo de hotéis de referência é mantido em `api-gateway/data/hotels_rio.json`, e cada registro usa o `hotel_key` do TripAdvisor.

**Limitações importantes:** os dados do OpenStreetMap são comunitários e a cobertura varia por local e categoria; os serviços públicos Nominatim/Overpass têm limites e podem ficar indisponíveis. O vínculo com Xotelo só é exposto quando nome e coordenadas correspondem estritamente ao catálogo existente (até 300 m); esse catálogo cobre principalmente o Rio. A consulta síncrona `/jobs/dispatch` permanece restrita a analistas/administradores. Não há integração autorizada de tarifa com Expedia, Decolar ou Hoteis.com nesta busca. A integração atual também não envia quantidade de hóspedes/quartos ao Xotelo; confirme condições e disponibilidade no fornecedor antes de reservar.

Se a Xotelo ou todos os workers ficarem indisponíveis, o gateway devolve a última cotação gravada, marcada `source=cache`, `stale=true` e `gateway_status=DEGRADED` (`api-gateway/main.py:444-456`).

### Busca geográfica mundial

O painel permite pesquisar localidades globais ou coordenadas, selecionar o centro no mapa Leaflet, ajustar o raio de 1 a 100 km e filtrar categorias. O gateway calcula a distância Haversine, combina os resultados do Overpass aos registros Xotelo próximos e evita duplicar registros quando uma correspondência é verificada. Quando o Overpass falha, os registros cadastrados dentro do raio continuam disponíveis; se não houver nenhum, a API informa indisponibilidade em vez de declarar zero resultados. Lista e marcadores são sincronizados e cada hotel pode ser aberto no Google Maps usando seu nome e coordenadas. Há ordenação por preço real, distância, avaliação e avaliação/preço (quando ambos existem). A localização do dispositivo é uma ação separada, mediante permissão explícita.

Cada resultado separa identificação geográfica, retorno de tarifas Xotelo e disponibilidade: uma listagem OSM não confirma preço nem reserva. A API Xotelo atual não confirma disponibilidade nem total final e não recebe número de hóspedes/quartos; estes dados são apresentados como não confirmados, nunca estimados.

#### Fotografias do Google Places

A integração é opcional. Para ativá-la, habilite **Places API (New)** e o faturamento aplicável no Google Cloud, gere uma chave restrita à API e configure `GOOGLE_PLACES_API_KEY` no `.env` local (ou no gerenciador de segredos do ambiente de implantação). O `docker-compose.yml` injeta essa variável apenas no API Gateway; a chave nunca é enviada ao navegador. Recrie somente o gateway para aplicar uma alteração de variável: `docker compose up -d --build api-gateway`.

O gateway procura o estabelecimento pelo nome e endereço e só aceita uma correspondência com nome normalizado idêntico, coordenadas a até 150 m e, quando há endereço dos dois lados, sobreposição mínima de endereço. Ambiguidade, fotos ausentes, links de origem inválidos ou falhas do provedor resultam em espaço reservado, nunca em foto de outro local. As fotos são carregadas sob demanda; cada navegação da galeria obtém uma referência atual diretamente do Places API e o servidor não persiste nem devolve ao navegador o nome temporário da foto. A resposta é marcada `Cache-Control: no-store`; a imagem permanece apenas em memória durante a exibição. Os cartões incluem a atribuição **Google Maps**, o link da foto de origem, as atribuições de autores retornadas e o link de denúncia quando disponível.

Sem chave configurada, a busca e o restante da aplicação continuam funcionando, mas os cartões mostram que as fotos do Google Places não estão configuradas. Para validar as fotos reais, configure uma chave ativa no Google Cloud e busque um estabelecimento cujo nome e coordenadas correspondam ao cadastro Google Maps.

### Configurações e localização do dispositivo

A aba **Configurações** reúne a permissão de geolocalização, orientações para Chrome, Edge, Opera, Firefox e Safari, notificações, idioma/região, moeda, tema, raio padrão e preferências de privacidade. A localização nunca é solicitada automaticamente: o usuário inicia a captura ou o acompanhamento explicitamente; o acompanhamento usa `watchPosition` e pode ser interrompido. Coordenadas ficam somente na sessão do navegador. A busca próxima as envia à API autenticada apenas quando solicitada; a busca manual por destino não depende de GPS e não é substituída pela posição física.

Preferências da interface são salvas no `localStorage` sob uma chave separada por usuário neste navegador; não são sincronizadas entre dispositivos nem enviadas ao perfil do servidor. Senhas, tokens e coordenadas não são gravados por esse mecanismo. A permissão real continua sob controle do navegador e precisa ser alterada nas configurações do site se estiver bloqueada. O seletor de idioma afeta metadados e formatos localizados disponíveis; os textos da interface existente permanecem em português até que traduções sejam incorporadas. A moeda escolhida é enviada em novas consultas quando suportada pela fonte, sem conversão automática.

| Endpoint | Acesso | Função |
|---|---|---|
| `GET /api/places/geocode?q=` | autenticado | Localidades via Nominatim; coordenadas numéricas também são aceitas |
| `GET /api/hotels/within?lat=&lon=&radius_km=&categories=` | autenticado | Acomodações OpenStreetMap dentro do raio; repita `categories` para selecionar mais de uma categoria |
| `GET /api/places/photo?name=&lat=&lon=&address=&index=` | autenticado | Fotografia atual do Places, apenas após correspondência estrita; respostas não são armazenadas |

O filtro usa as etiquetas disponíveis no OSM; por exemplo, casas de temporada podem estar agrupadas em `holiday_home`, e casas de praia não são inferidas sem uma etiqueta confiável. Uma busca vazia ou indisponibilidade do provedor não é substituída por resultados fictícios.

### Dois caminhos de coleta

1. **Síncrono:** `POST /jobs/dispatch`. O gateway pega o lock do hotel, escolhe um worker, tenta até 3 em caso de falha e responde na mesma chamada.
2. **Assíncrono:** `POST /sweeps` (ou o líder, a cada `SWEEP_INTERVAL_SECONDS`). Publica um job por hotel e data na fila; os workers processam em paralelo e o gateway grava os resultados de forma idempotente.

---

## Stack tecnológica

| Bloco | Tecnologia |
|---|---|
| Linguagem e framework | Python 3.11, FastAPI, Uvicorn, SQLAlchemy |
| Comunicação síncrona | REST/JSON com `httpx` assíncrono |
| Mensageria | RabbitMQ 3.13 com `aio-pika` (fila durável, DLX, fanout) |
| Lock e cache | Redis 7 (`SET NX EX` e script Lua) |
| Banco | PostgreSQL 15 com streaming replication |
| Coordenação | Eleição Bully, relógio de Lamport (`shared/lamport.py`) |
| Segurança | Nginx com TLS, JWT (PyJWT), Argon2, HMAC-SHA256 entre nós |
| Virtualização | Docker e Docker Compose |
| Nuvem | AWS EC2 (planejada; ver "Implantação em nuvem") |

---

## Como executar

Requisitos: Docker com o plugin Compose, `openssl`, `curl` e `python3`.

```bash
bash scripts/gen_env.sh              # cria .env com segredos aleatórios (não sobrescreve)
bash scripts/gen_tls.sh              # CA local + certificados de cada serviço em deploy/tls/material/ (fora do git)
docker compose up --build -d
docker compose ps                    # aguarde todos "healthy" (cerca de 30 s)
```

Acesso:

* **https://localhost** (porta 443): painel e API pelo Nginx. O certificado é assinado pela CA local do projeto: importe `deploy/tls/material/ca.pem` no navegador (guia em `docs/seguranca/tls-ca-local.md`). Para chamadas dos scripts, configure `TLS_CA_FILE=deploy/tls/material/ca.pem`; clientes devem validar o certificado e o hostname. `http://localhost` redireciona para HTTPS.
* **http://localhost:8000**: gateway direto, publicado **somente em loopback** (`127.0.0.1`), para scripts e diagnóstico. Os workers (8001 a 8003), Postgres (5432, 5433), Redis (6379) e RabbitMQ (5672, 15672) também só escutam em `127.0.0.1`.
* **Login:** usuário e senha do `.env` (`ADMIN_USER`, padrão `admin`, e `ADMIN_PASSWORD`). Para ver a senha: `grep ADMIN_ .env`.

Obter um token para usar com `curl`:

```bash
set -a; . ./.env; set +a
export TLS_CA_FILE="$PWD/deploy/tls/material/ca.pem"
TOKEN=$(curl --disable --fail --show-error --silent --cacert "$TLS_CA_FILE" -X POST https://localhost/auth/login -H 'Content-Type: application/json' \
  -d "{\"username\":\"$ADMIN_USER\",\"password\":\"$ADMIN_PASSWORD\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" https://localhost/health
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" -H "Authorization: Bearer $TOKEN" "https://localhost/hotels?q=copacabana&limit=3"
```

Cotação síncrona:

```bash
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" -X POST https://localhost/jobs/dispatch -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"hotel_name":"Copacabana Palace","checkin_date":"2026-12-18","checkout_date":"2026-12-20"}'
```

Varredura assíncrona e progresso:

```bash
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" -X POST https://localhost/sweeps -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"top_n":5,"date_offsets":[21,28]}'
curl --disable --fail --show-error --cacert "$TLS_CA_FILE" -H "Authorization: Bearer $TOKEN" https://localhost/sweeps/<sweep_id>
```

Para parar: `docker compose down` (mantém os volumes). `docker compose down -v` apaga os dados, inclusive a réplica.

### Variáveis do `.env`

`POSTGRES_PASSWORD`, `REPLICATOR_PASSWORD`, `REDIS_PASSWORD`, `RABBITMQ_USER`, `RABBITMQ_PASS`, `JWT_SECRET`, `JWT_TTL_MINUTES`, `SERVICE_SECRET`, `ADMIN_USER`, `ADMIN_PASSWORD`, `SWEEP_INTERVAL_SECONDS`. O compose recusa subir sem os obrigatórios. O `.env` não é versionado (`.gitignore`); `.env.example` mostra o formato com valores falsos.

---

## Mapa de pastas

```
api-gateway/          Gateway FastAPI
  main.py               rotas, dispatch com lock e failover, histórico, coordenação, métricas
  auth.py               login JWT, papéis, limite de tentativas, HMAC de serviço
  sweeps.py             POST /sweeps e consumidor idempotente de resultados
  hotels.py             catálogo (seed e refresh pela Xotelo)
  database.py           modelos, primário e réplica, roteamento de consistência
  data/hotels_rio.json  catálogo de 100 hotéis
  static/index.html     painel web
workers/              Worker FastAPI
  main.py               /scrape, heartbeat assinado, tarefas de background
  election.py           Bully, Lamport, /election /coordinator /leader /events
  consumer.py           consumo da fila com lock por hotel
  scheduler.py          varredura periódica (só o líder) e fanout de eventos
  scraper.py            cliente Xotelo: retry, circuit breaker, semáforo, cache
shared/               código comum aos dois serviços
  distlock.py  lamport.py  mq.py  resilience.py  servicetoken.py
deploy/
  nginx/nginx.conf      TLS, rate limit, cabeçalhos
  postgres/             criação do usuário replicador e entrypoint da réplica
scripts/              demonstrações, experimentos e utilitários (ver abaixo)
tests/                testes automatizados (pytest)
docs/                 relatório, notas, segurança
docker-compose.yml    9 serviços, rede hospeda-net, volumes, healthchecks
```

---

## Testes automatizados

Os testes usam um Redis próprio na porta **6380** (separado do Redis da aplicação) e SQLite em memória. Os testes que dependem de Redis são ignorados (skip) se ele não responder.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt -r api-gateway/requirements.txt -r workers/requirements.txt
docker run -d --name redis-teste -p 6380:6379 redis:7-alpine   # ou: redis-server --port 6380
pytest -q
```

A configuração está em `pytest.ini` e `tests/conftest.py` (`REDIS_URL` padrão `redis://localhost:6380/0`). A suíte cobre lock, eleição, dispatch com exclusão mútua e failover, varreduras idempotentes, consumidor da fila, scraper, circuit breaker, autenticação, autorização e roteamento de consistência.

---

## Scripts de demonstração

Todos fazem login sozinhos (`scripts/_auth.sh`, com `ADMIN_USER` e `ADMIN_PASSWORD` do `.env`). Usam `GATEWAY_URL` (padrão `http://localhost:8000`). Os que derrubam contêineres devem ser rodados apenas em ambiente de demonstração.

| Script | O que mostra | Derruba contêineres |
|---|---|---|
| `scripts/demo_coordenacao.sh` | Líder atual, queda do líder e reeleição, dois jobs simultâneos no mesmo hotel (200 e 409), retorno do worker de maior ID | Sim (worker-03) |
| `scripts/demo_fila_falha.sh` | Varredura de 15 jobs pela fila que termina mesmo com a queda do líder e de outro worker, sem duplicar resultados | Sim |
| `scripts/consistency_experiment.sh` | Leitura obsoleta, latência de escrita e comportamento com a réplica parada, nos modos assíncrono e forte. Precisa de `PYTHON` com `psycopg2`. Gera `docs/felipe/resultados_consistencia.md` | Sim (para a réplica temporariamente) |
| `scripts/chaos_demo.sh` | 6 experimentos de falha (worker, líder, RabbitMQ, Redis, Xotelo, Postgres). `SAVE=1` grava `docs/relatorio/evidencias/chaos_<data>.md` | Sim |

Outros utilitários: `scripts/gen_env.sh`, `scripts/gen_selfsigned_cert.sh [IP] [DNS]`.

---

## Comunicação entre serviços

Resumo; o detalhe (origem, destino, protocolo, formato, autenticação) está em `docs/relatorio/arquitetura.md`.

* Cliente para Nginx: HTTPS. Nginx para gateway, gateway para workers, RabbitMQ (`amqps://`), Redis (`rediss://`) e PostgreSQL com replicação (`sslmode=verify-full`): TLS verificado pela CA do projeto.
* Gateway para worker: REST (`POST /scrape`, `httpx`, timeout de 15 s) com o cabeçalho `X-Lamport`.
* Worker para gateway: heartbeat a cada 5 s em `POST /registry/register`, assinado com HMAC. O worker some do registry após 15 s sem heartbeat.
* Worker para worker: `POST /election`, `POST /coordinator`, `GET /health`.
* Gateway e workers para RabbitMQ: AMQP. Jobs em `hospeda.scrape.jobs`, resultados em `hospeda.scrape.results`, rejeitados em `hospeda.scrape.dead`, eventos em fanout `hospeda.cluster.events`.

### Endpoints principais do gateway

| Método e caminho | Acesso | Função |
|---|---|---|
| `GET /health` | público | Estado do gateway, Redis e RabbitMQ |
| `POST /auth/login` | público | Emite o JWT |
| `GET /api/places/geocode?q=`, `GET /api/hotels/within` | autenticado | Busca geográfica mundial via OpenStreetMap |
| `GET /api/hotels/search` | autenticado | Compatibilidade com busca por região |
| `GET /hotels?q=` | analyst | Busca no catálogo |
| `POST /jobs/dispatch` | analyst | Cotação síncrona (`409` se o hotel está em processamento; `404` sem tarifas; `503` sem worker e sem cache) |
| `POST /sweeps`, `GET /sweeps/{id}` | analyst | Varredura assíncrona e progresso |
| `GET /history?consistency=strong\|eventual` | analyst | Histórico; headers `X-Consistency`, `X-Served-By`, `X-Replication-Lag-Ms` |
| `GET /consistency/status` | analyst | Lag e estado da réplica |
| `GET /registry/nodes` | analyst | Workers vivos |
| `GET /locks`, `GET /coordination/status`, `GET /coordination/events`, `GET /metrics`, `POST /hotels/refresh`, `POST /auth/users` | admin | Diagnóstico, eventos em ordem de Lamport, métricas, administração |
| `POST /registry/register`, `GET /internal/hotels` | serviço (HMAC) | Heartbeat dos workers; catálogo para o agendador |

Matriz completa: `docs/seguranca/matriz-autorizacao.md`.

### Falhas na comunicação síncrona

O dispatch tenta até `MAX_DISPATCH_ATTEMPTS` (3) workers; cada worker tem um circuit breaker no gateway (3 falhas abrem, recuperação em 20 s). Se nenhum responde, usa o cache do banco; sem cache, responde `503` (`api-gateway/main.py:404-456`).

---

## Segurança

* **Cifra em trânsito:** TLS 1.2/1.3 no Nginx, redirecionamento de 80 para 443, HSTS, CSP e demais cabeçalhos (`deploy/nginx/nginx.conf`). Os enlaces internos (Nginx→gateway, gateway↔workers, RabbitMQ, Redis, PostgreSQL e replicação) também usam TLS verificado pela CA do projeto (`scripts/gen_tls.sh`, `docs/seguranca/tls-ca-local.md`).
* **Autenticação de usuários:** login em `POST /auth/login`; senha guardada com Argon2; JWT HS256 de 30 min (`JWT_TTL_MINUTES`); no máximo 5 falhas por minuto por IP e usuário, e 5 requisições por minuto no login no Nginx.
* **Autorização:** papéis `traveler`, `analyst` e `admin` por rota (o cadastro público `POST /auth/register` sempre cria `traveler`, mesmo se o corpo pedir `admin`); JWT com `iss` e `aud` validados; o papel é lido do banco a cada requisição (`api-gateway/auth.py:119-145`).
* **Autenticação entre nós:** o registro de worker e a consulta do catálogo pelo agendador (`GET /internal/hotels`) exigem assinatura HMAC-SHA256 de identidade, recurso e horário, com janela de 60 s (`shared/servicetoken.py`).
* **Segredos:** gerados por `scripts/gen_env.sh`, ficam no `.env` (fora do git). Redis, RabbitMQ e Postgres exigem senha.
* **Exposição de rede:** apenas as portas 80 e 443 são públicas.
* **Limites conhecidos:** as rotas `/scrape`, `/election` e `/coordinator` dos workers não têm autenticação; o TLS interno verifica o servidor, mas não há mTLS (cliente sem certificado); o segredo do JWT é único e não há revogação de token individual. Detalhe em `docs/seguranca/matriz-autorizacao.md`.

Na AWS, `EDGE_IP=… WA_IP=… WB_IP=… bash scripts/gen_tls.sh <IP_PUBLICO>` emite os certificados (o IP público muda se as EC2 forem paradas). Certificado público (Let's Encrypt): `docs/seguranca/tls-letsencrypt.md`.

---

## Tolerância a falhas

Detecção: heartbeat (5 s / 15 s), health do líder (3 s, 2 falhas), healthchecks do compose. Recuperação: reeleição Bully, reentrega da fila com ack tardio, `restart: unless-stopped`, retry com backoff, circuit breaker, fallback para cache e gravação idempotente. Detalhe e lacunas: `docs/notas/2026-11-09-tolerancia-a-falhas.md` e `docs/relatorio/matriz-requisitos.md`.

Lacunas assumidas: Redis, RabbitMQ e gateway em instância única; PostgreSQL sem failover automático; DLQ sem consumidor; Bully sem quórum.

---

## Replicação e consistência

O gateway é o escritor único do primário. A réplica assíncrona atende leituras `eventual`; o painel usa `strong` (primário). Experimento com N=50: 49/50 leituras obsoletas no modo assíncrono, 0/50 no forte (`remote_apply`), com escrita média de 0,80 ms contra 1,47 ms (`docs/felipe/resultados_consistencia.md`). Análise CAP e PACELC: `docs/notas/2026-11-09-replicacao-consistencia.md`. A promoção da réplica é manual.

---

## Coordenação (eleição de líder e exclusão mútua)

Implementada em `workers/election.py` (eleição), `shared/distlock.py` (lock distribuído) e `shared/lamport.py` (relógio lógico).

### O que cada mecanismo resolve

* **Eleição de líder (Bully):** os três workers concordam sobre qual deles é o coordenador. Se o líder cai, os demais detectam a queda e elegem outro sem intervenção manual. O líder é o agendador das varreduras periódicas.
* **Exclusão mútua (lock no Redis):** impede que duas requisições, síncronas ou vindas da fila, processem o mesmo hotel ao mesmo tempo, mesmo em workers diferentes.
* **Relógio de Lamport:** ordena os eventos de todos os nós. `GET /coordination/events` junta os logs ordenados por Lamport.

### Como funciona o Bully

* **IDs:** o ID numérico é o número no fim de `WORKER_ID` (`worker-01` vira 1, `worker-03` vira 3). Sem esse sufixo, usa o hostname de `SELF_URL`. Quanto maior o ID, maior a prioridade.
* **Pares conhecidos:** cada worker recebe os demais em `PEER_WORKERS` (formato `url` ou `id=url`).
* **Início da eleição:** 3 s após subir, cada worker inicia uma eleição. Envia `POST /election` apenas aos pares de ID maior. Se algum responde `OK`, esse par assume a eleição. Se nenhum responde, o worker se proclama líder.
* **`POST /coordinator`:** o novo líder avisa todos os pares com `leader_id`, `term` e `lamport`.
* **`GET /leader`:** cada worker informa em quem ele acredita (`leader_id`) e se ele próprio é o líder (`am_i_leader`).
* **Detecção de queda:** a cada 3 s, cada worker que não é líder consulta `GET /health` do líder. Após 2 falhas consecutivas (timeout de 2 s por tentativa), inicia nova eleição.
* **Term por timestamp:** o `term` é `time.time()` no momento da eleição. Um contador reiniciaria a cada restart do processo, e um líder que acabou de voltar seria descartado como obsoleto.

### Como funciona o lock

* **Aquisição:** `SET lock:hospedasync:<hotel_key> <dono> NX EX <ttl>`. A chave só é criada se não existir (NX) e expira sozinha (EX): 30 s no dispatch síncrono (`api-gateway/main.py:392`) e 60 s no consumidor da fila (`workers/consumer.py:11`).
* **Conflito:** no dispatch, `409` sem chamar nenhum worker. No consumidor, o job é republicado com o cabeçalho `x-lock-conflicts`, até 30 vezes.
* **Liberação atômica:** script Lua compara o valor guardado com o dono e só então faz `DEL`. Um job lento não apaga um lock que já expirou e foi readquirido por outro.
* **Dono do lock:** `job_id` no dispatch; `worker-NN:job_id` no consumidor.

### Limitações

* **O líder não despacha trabalho síncrono.** Ele agenda as varreduras, mas o gateway escolhe o worker do `/jobs/dispatch` por sorteio entre os registrados. A eleição não influencia esse roteamento.
* **Redis de instância única.** Sem Redlock nem réplicas: se o Redis cair, o dispatch deixa de funcionar e os jobs da fila são republicados com backoff até 10 vezes, sem ir para a DLQ.
* **TTL fixo.** Um job que ultrapasse o TTL perde a exclusão antes de terminar.
* **Sem quórum no Bully.** Numa partição de rede, cada lado pode eleger seu próprio líder. A gravação idempotente evita dano nos dados, mas a varredura periódica pode rodar em duplicidade.

### Endpoints de coordenação

| Serviço | Método e caminho | Função |
|---|---|---|
| Worker | `POST /election` | Recebe pedido de eleição; responde `OK` se o ID for maior que o do candidato |
| Worker | `POST /coordinator` | Recebe o anúncio do novo líder (`leader_id`, `term`) |
| Worker | `GET /leader`, `GET /events` | Líder em que o nó acredita; eventos locais com Lamport |
| Gateway | `GET /locks`, `GET /locks/{hotel}` | Locks ativos (admin) |
| Gateway | `GET /coordination/status` | Visão de cada worker sobre o líder, `consensus` e locks ativos (admin) |
| Gateway | `GET /coordination/events` | Eventos de todos os nós em ordem de Lamport (admin) |

### Roteiro de demonstração

Com o sistema no ar, aguarde cerca de 10 s para a primeira eleição. O script `scripts/demo_coordenacao.sh` automatiza os passos abaixo (os `curl` precisam de `Authorization: Bearer $TOKEN` com usuário admin).

1. Ver o líder. Esperado: `leader_id` 3 e `consensus` true.
   ```bash
   curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/coordination/status
   ```
2. Derrubar o líder: `docker stop hospeda_worker_03`.
3. Em 10 a 15 s, o worker-02 assume (`leader_id` 2). Consultar de novo o passo 1 e `curl -s http://localhost:8002/leader`.
4. Disparar dois jobs simultâneos no mesmo hotel. Um retorna `200` e o outro `409`. Repita se os dois passarem (a cotação leva alguns segundos, então o conflito é provável).
   ```bash
   BODY='{"hotel_name":"Copacabana Palace","checkin_date":"2026-12-20","checkout_date":"2026-12-23"}'
   for i in 1 2; do
     curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:8000/jobs/dispatch \
       -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d "$BODY" &
   done; wait
   ```
5. Religar: `docker start hospeda_worker_03`. Em cerca de 5 s ele volta a ser o líder.

---

## Implantação em nuvem (AWS)

Estado real: implantada e verificada em 3 EC2 t3.small em us-east-1 (edge: Nginx, gateway, RabbitMQ e Redis; workers-a: Postgres primário e worker-01/02; workers-b: réplica e worker-03), com TLS interno pela CA do projeto. Passo a passo, Security Groups (22 só do IP do operador; 80/443 públicos; portas internas só entre os SGs) e verificação em `deploy/aws/README.md`. Os 6 experimentos de caos passaram na AWS em 06/12/2026 (`docs/relatorio/evidencias/chaos_aws_2026-12-06.md`; `scripts/aws_chaos.sh`).

As EC2 ficam desligadas fora de ensaio (`deploy/aws/stop-all.sh`, `start-all.sh`). Sem Elastic IP, o IP público muda ao religar: regenere os certificados com `scripts/gen_tls.sh` e reenvie ao edge. Não há Terraform nem CloudFormation; o provisionamento é `deploy/aws/provision.sh`.
