# Auditoria local dos Security Groups

## Escopo e limites

`bash deploy/aws/provision.sh --validate-security-groups` valida o template local e suas regras declaradas sem chamar AWS, consultar credenciais ou alterar recursos. `APROVADO` neste modo significa somente que o template local corresponde à política descrita abaixo; não significa que grupos existentes na conta estejam seguros.

Para auditar grupos existentes sem permitir que o script consulte a AWS, exporte previamente um snapshot JSON de leitura e passe-o ao validador. O snapshot pode ficar desatualizado, e a ferramenta não verifica associações dos grupos às instâncias, ACLs de rede, rotas ou regras de saída. A validação normal do provisionamento consulta, em modo somente leitura, os grupos nomeados na VPC escolhida antes de criar recursos e volta a auditá-los após aplicar regras esperadas.

O auditor nunca remove regras. Regras adicionais, amplas ou incompatíveis reprovam a execução; o proprietário deve revisar e corrigir as permissões manualmente. A ferramenta não confirma o estado atual da conta AWS.

## Política do template

As regras são TCP e restritas às origens previstas na topologia de `deploy/aws/compose.*.yml`.

| Grupo | Porta(s) | Origem permitida |
|---|---:|---|
| EDGE | 80, 443 | `0.0.0.0/0` (IPv4 público) |
| EDGE | 22 | Um único IPv4 administrativo `/32` (`MY_IP`) |
| EDGE | 8000, 5672, 6379 | Security Group WORKERS |
| WORKERS | 22 | O mesmo IPv4 administrativo `/32` |
| WORKERS | 8001–8003, 5432 | Security Groups EDGE e WORKERS |

O template não configura IPv6; qualquer regra IPv6 de ingresso, inclusive `::/0`, é inesperada e reprovada. São rejeitados protocolos diferentes de TCP, portas sem limites, intervalos ampliados, prefix lists, referências a grupos desconhecidos, portas internas expostas por CIDR público e qualquer regra adicional. `MY_IP` precisa ser um IPv4 individual em `/32`; intervalos administrativos mais amplos não são aceitos.

## Executar o modo local

```bash
bash deploy/aws/provision.sh --validate-security-groups
docker compose --env-file deploy/aws/env.aws.example \
  -f deploy/aws/compose.edge.yml config -q
docker compose --env-file deploy/aws/env.aws.example \
  -f deploy/aws/compose.workers-a.yml config -q
docker compose --env-file deploy/aws/env.aws.example \
  -f deploy/aws/compose.workers-b.yml config -q
```

O comando retorna `APROVADO`, `REPROVADO` ou `ERRO` e não precisa de AWS CLI nem de credenciais. O provisionamento normal realiza um preflight somente de leitura contra os Security Groups existentes antes de criar qualquer recurso; se a consulta falhar ou encontrar regra extra, o processo termina sem criar chaves, grupos ou instâncias.

## Validar snapshot offline

Capture um snapshot em uma sessão AWS autorizada e armazene-o localmente. Este comando de captura é uma consulta somente de leitura executada pelo operador, não pelo modo local do validador:

```bash
aws ec2 describe-security-groups \
  --filters "Name=vpc-id,Values=$VPC_ID" \
            "Name=group-name,Values=hospeda-edge-sg,hospeda-workers-sg" \
  --output json > security-groups.json

MY_IP=198.51.100.27/32 bash deploy/aws/provision.sh \
  --validate-security-groups --snapshot security-groups.json \
  --admin-cidr 198.51.100.27/32 --vpc-id "$VPC_ID"
```

Use o IPv4 administrativo que deve estar permitido para SSH e um snapshot correspondente à região/VPC analisada. Não publique o snapshot: ele revela metadados e endereços da rede. Uma consulta falha, JSON inválido, grupo ausente, grupos em VPCs diferentes ou `MY_IP` inválido retorna `ERRO` ou `REPROVADO`, nunca aprovação.

## Verificações locais reproduzíveis

Execute na raiz do repositório, sem credenciais AWS:

```bash
bash -n deploy/aws/provision.sh deploy/aws/user-data.sh \
  scripts/_tls.sh scripts/_auth.sh scripts/aws_demo.sh \
  scripts/aws_chaos.sh scripts/chaos_demo.sh
python -m pytest --confcutdir=tests/security -q tests/security/test_security_group_policy.py
bash tests/test_tls_validation.sh
bash deploy/aws/provision.sh --validate-security-groups
```

Busca estática por opções TLS inseguras e revisão de nomes de arquivos rastreados (não leia nem imprima conteúdos de `.env`):

```bash
if rg -n 'CURL_INSECURE|--insecure|curl[^\n]*-[[:alpha:]]*k' scripts deploy README.md docs; then
  echo "REPROVADO: revisar as ocorrências acima"
  exit 1
else
  echo "APROVADO: nenhum modo TLS inseguro encontrado"
fi

git ls-files | grep -Ei '(^|/)\.env($|\.|/)|\.(key|pem|p12|pfx)$' || \
  echo "Nenhum arquivo de ambiente ou chave/certificado privado rastreado"
git check-ignore -v .env deploy/tls/material/ca-key.pem
```

Os testes da aplicação também devem ser executados após resolver conflitos de merge preexistentes; a suíte isolada acima evita importar módulos alheios à auditoria.

## Endereços públicos, SSH e grupos associados

O template associa IP público às três EC2 e restringe SSH a `MY_IP`; os IPs públicos dos workers não autorizam tráfego de aplicação por si só, pois as portas internas só aceitam referências aos Security Groups previstos. Ainda assim, IP público aumenta a superfície de exposição e o egress padrão do Security Group não é auditado por este verificador. Considere workers em sub-redes privadas com NAT e acesso administrativo por AWS Systems Manager Session Manager ou bastion endurecido, sem ampliar SSH.

`run-instances` informa explicitamente um único Security Group por instância. O auditor local, porém, não descobre outros Security Groups que possam estar associados manualmente depois, nem examina instâncias preexistentes. Confirme no console/CLI as associações reais, regras de todos os grupos, ACLs, rotas, endereços públicos e interfaces de rede antes de declarar uma implantação segura.
