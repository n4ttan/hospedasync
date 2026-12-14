# Slides da apresentação (2026-11-09)

Responsável: Nattan. Arquivos em `docs/apresentacao/`: `hospedasync-slides.html` (17 slides) e `roteiro-falas.md` (falas por pessoa, ordem da demo, checklist).

## Decisões
* Gerado com a skill `frontend-slides` (zarazhangrui/frontend-slides, instalada em `~/.claude/skills/frontend-slides`). Estilo único, sem rodada de previews: paleta do painel (fundo `#0d1117`, azul `#58a6ff`, verde `#3fb950`, âmbar `#d29922`, vermelho `#f85149`).
* Ordem e dono de cada bloco: Rafael (slides 1 a 7: pitch, arquitetura, nomeação e descoberta de serviços), Nattan (8 a 14: coleta, Bully e Lamport, lock, caos, segurança, AWS), Felipe (15: consistência da réplica, parte básica), Nattan de volta (16 a 18: limitações, demo ao vivo, fechamento).
* Cor por pessoa: Rafael azul, Nattan verde, Felipe âmbar.
* Tempo previsto: cerca de 8 min de slides e 6 min de demo ao vivo.
* A demo ao vivo tem 6 passos, com quem fala em cada um (tabela em `roteiro-falas.md`); comandos em `docs/relatorio/roteiro-apresentacao.md`.

## Números usados (todos de evidências do repositório)
* Caos na AWS 6 de 6 PASS (`docs/relatorio/evidencias/chaos_aws_2026-11-09.md`). Recuperação: 3, 1, 50, 76 e 42 s nos experimentos 1 a 5.
* Experimento 6 (Postgres fora) reprovou na 1ª rodada por defeito de sonda e por um defeito real (500 com o primário fora); corrigido e repetido com PASS. O slide mostra "PASS na repetição*".
* Reeleição na AWS: 5 a 8 s (`evidencias/aws_demo_2026-11-09.md`).
* Consistência (N=50, máquina de desenvolvimento, não repetido na AWS): 98% de leituras obsoletas no assíncrono contra 0% no forte; escrita 0,80 ms contra 1,47 ms.
* AWS: 3 EC2 t3.small em us-east-1 (`hospeda-edge`, `hospeda-workers-a`, `hospeda-workers-b`), cerca de US$ 0,06 por hora.

## Pendências
* A tabela de `chaos_aws_2026-11-09.md` ainda mostra o experimento 6 como FAIL (1ª rodada); o texto abaixo dela diz PASS na repetição. Atualizar a tabela.
* `docs/relatorio/roteiro-apresentacao.md`, pergunta 10, diz que a versão atual não foi implantada na AWS; já foi.
* Ensaio da demo ao vivo na AWS com os três (`deploy/aws/start-all.sh`, regenerar o certificado com o IP novo).
