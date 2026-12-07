# Roteiro de falas: HospedaSync

Deck: `docs/apresentacao/hospedasync-slides.html` (abrir no navegador; setas avançam, `F` tela cheia, `E` edita o texto, `Esc` sai da edição).
Tempo: cerca de 8 min de slides e 6 min de demo ao vivo. Cada slide pede 25 a 40 s. Falem curto; o slide já mostra o resto.

Fio condutor (pitch): **dado real, falha de verdade, recuperação medida.**

---

## RAFAEL (slides 1 a 6, ~3 min)

**1. Título** — Nattan abre: "Somos Rafael, Nattan e Felipe. Esse é o HospedaSync: preço de hotel ao vivo, num sistema que não cai." Passa a palavra ao Rafael.

**2. Arquitetura**
- "Nove contêineres. O painel entra pelo Nginx, com TLS, e chega ao gateway."
- "O gateway publica jobs na fila RabbitMQ; os três workers consomem e buscam o preço na Xotelo."
- "Redis guarda as travas. Postgres tem primário e réplica."
- Frase de segurança: "REST no caminho síncrono, fila no assíncrono."

**3. Divisor (Nomeação e descoberta)** — "Minha parte: como cada peça se chama e como as peças se encontram."

**4. Esquema de nomes**
- "Todo nome diz o que a coisa é: `worker-03` é um nó, `job-…` é uma cotação, `sweep-…` é uma varredura."
- "A trava do hotel é `lock:hospedasync:` mais o `hotel_key`, o ID do hotel no TripAdvisor."

**5. Três escolhas**
- "O ID da eleição vem do nome do nó: `worker-03` já é o ID 3. Ninguém precisa distribuir IDs."
- "A trava usa o `hotel_key`, não o nome. Dois nomes do mesmo hotel caem na mesma trava."
- "O prefixo evita colisão com outras chaves e filas."

**6. Descoberta de serviços**
- "O worker manda um heartbeat assinado a cada 5 s para o registry, no gateway."
- "15 s sem sinal e o nó sai da lista. Assinado com HMAC: nó falso não entra."
- "Limite honesto: o registry fica em memória. Se o gateway reinicia, a lista zera até os heartbeats voltarem."
- Se perguntarem: `GET /registry/nodes` mostra a lista viva.

Passa a palavra: "Nattan, agora a parte de coordenar e sobreviver."

---

## NATTAN (slides 7 a 13, depois a demo no 16, ~4 min)

**7. Divisor** — "Minha parte: como o trabalho se divide, quem manda e o que acontece quando algo cai."

**8. Dois caminhos de coleta**
- "Síncrono: `POST /jobs/dispatch`. O gateway trava o hotel, escolhe um worker, tenta até 3 se falhar e responde na hora."
- "Assíncrono: `POST /sweeps`. Um job por hotel e data na fila; os 3 workers consomem em paralelo; o gateway grava sem duplicar."
- "Fonte fora do ar? Devolvemos a última cotação, marcada `DEGRADED`."

**9. Eleição e Lamport**
- "Eleição Bully: manda o maior ID vivo. Se o worker-03 cai, o worker-02 assume. Na AWS, de 5 a 8 s."
- "Relógio de Lamport: `L = max(L, recebido) + 1`. Ordena eventos de nós diferentes sem relógio comum."
- Se perguntarem do limite: "Bully não tem quórum; numa partição de rede podem surgir dois líderes."

**10. Exclusão mútua**
- "Dois pedidos para o mesmo hotel: um passa (200), o outro recebe 409."
- "`SET ... NX EX 15` cria a trava e o prazo numa operação só. Só o dono solta, por script Lua."
- "Vamos mostrar isso ao vivo."

**11. Caos**
- "Derrubamos worker, líder, RabbitMQ, Redis, a fonte de preço e o Postgres, de propósito, nas 3 máquinas da AWS."
- "Seis de seis passaram. Nada se perdeu, nada duplicou."
- **Dizer a verdade do asterisco:** "O experimento 6 reprovou na primeira rodada: o teste achou um defeito real (erro 500 com o banco fora). Corrigimos e repetimos; passou." Isso é ponto a favor, não fraqueza.

**12. Segurança** (uma frase por card)
- "JWT no login; sem token é 401; perfil `analyst` em rota de admin é 403."
- "HMAC entre os nós; nó falso é barrado com 401."
- "TLS no Nginx, HTTP vira 301, HSTS ligado. Segredos só no `.env` local."

**13. AWS**
- "Três EC2 na região us-east-1: edge (entrada), workers-a (worker 01 e 02 e o Postgres primário) e workers-b (worker 03 e a réplica)."
- "Só o edge é público. Custa cerca de US$ 0,06 por hora e fica desligado fora dos ensaios."

> Aqui o Nattan passa a palavra ao Felipe (slides 14 e 15) e retoma na demo (slide 16).

---

## FELIPE (slides 14, 15 e 17, ~2 min)

**14. Consistência e réplica**
- "O Postgres tem um primário e uma réplica que copia os dados."
- "Testamos 50 leituras na réplica logo depois de gravar. No modo assíncrono, 98% vieram desatualizadas. No modo forte, 0%."
- "O custo do modo forte é pequeno: a escrita vai de 0,80 ms para 1,47 ms."
- "Por isso o painel lê do primário (leitura forte). Análises que aceitam um pouco de atraso leem da réplica."
- Frase de fechamento: "É o equilíbrio entre rapidez e dado sempre atualizado."
- Se perguntarem: o experimento foi rodado em máquina de desenvolvimento, N=50 (`docs/felipe/resultados_consistencia.md`).

**15. Limitações** — "Para ser honesto: Redis, RabbitMQ e gateway são instância única; o Postgres não tem failover automático; o Bully não tem quórum; a fila de erros não tem consumidor; o canal interno é HTTP assinado, sem TLS; e a fonte de preço é de terceiro. Sabemos e está no relatório."

> Aqui o Felipe passa a palavra ao Nattan para a demo.

---

## NATTAN de volta (slide 16, demo)


**16. Ao vivo** — lê a ordem e abre o app (roteiro abaixo). Ao fim da demo, passa a palavra ao Felipe para o fechamento.


---

## Demo ao vivo (slide 16), ordem e quem fala

| # | Quem | O que mostrar | Frase de uma linha |
|---|---|---|---|
| 1 | Rafael | Painel logado: líder, saúde do cluster; `GET /registry/nodes` | "Esses são os nós vivos, com o nome de cada um." |
| 2 | Nattan | Cotação de um hotel (dispatch) | "Preço real por agência, vindo da Xotelo." |
| 3 | Nattan | Botão de varredura; progresso sobe até 15/15 | "15 jobs, 3 workers, nenhum duplicado." |
| 4 | Nattan | Derrubar o líder (`docker stop` do worker-03, ou `aws_chaos.sh`); olhar `/coordination/status` | "Caiu o 3; o 2 assumiu em segundos." |
| 5 | Nattan | Dois dispatches ao mesmo tempo no mesmo hotel | "Um 200 e um 409." |
| 6 | Felipe | Histórico no painel; `GET /history?consistency=eventual` e ver `X-Served-By` e `X-Replication-Lag-Ms` | "Aqui veio da réplica, com este atraso." |

**17. Fechamento (Felipe)** — "Dado real, falha de verdade, recuperação medida. Obrigado."

Comandos exatos de cada passo: `docs/relatorio/roteiro-apresentacao.md`, seção 2.

## Antes de entrar (checklist rápido)

- Ligar as EC2 (`deploy/aws/start-all.sh`); o IP público muda: regenerar o certificado (`scripts/gen_selfsigned_cert.sh <IP>`).
- Aquecer o cache com uma cotação (a primeira leva cerca de 4 s). Token expira em 30 min.
- Plano B se a rede bloquear a Xotelo: o dispatch devolve `DEGRADED` com `source=cache`; usar isso como demonstração de degradação controlada.
