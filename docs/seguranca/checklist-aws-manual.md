# Checklist manual de segurança AWS

Este checklist é para uma pessoa autorizada inspecionar a conta. Nenhuma verificação abaixo foi executada contra uma conta AWS nesta sessão.

## Security Groups e rede

- [ ] Na região e VPC corretas, confira todos os grupos ligados às três EC2, não somente `hospeda-edge-sg` e `hospeda-workers-sg`.
- [ ] EDGE: 80/443 públicos somente conforme necessário; SSH 22 apenas do IPv4 administrativo `/32`; 8000, 5672 e 6379 somente do grupo WORKERS.
- [ ] WORKERS: SSH 22 apenas do IPv4 administrativo `/32`; 8001–8003 e 5432 somente dos grupos EDGE e WORKERS.
- [ ] Rejeite regras `0.0.0.0/0` ou `::/0` para SSH, portas internas, todos os protocolos, intervalos inesperados, prefix lists e referências a grupos/VPCs desconhecidos.
- [ ] Inspecione ingress IPv4 e IPv6 e regras de egress; confirme que não há grupos adicionais ou regras herdadas ampliando acesso.
- [ ] Verifique as associações reais em cada interface de rede, IPs públicos, sub-redes, tabelas de rota e Network ACLs. O template fornece IP público às três instâncias.
- [ ] Prefira workers em sub-redes privadas e administração por SSM Session Manager com instance profile mínimo; se usar bastion, restrinja origem, monitore acesso e evite SSH público amplo.
- [ ] Confirme que apenas EDGE precisa aceitar tráfego público HTTP/HTTPS; o painel RabbitMQ deve continuar limitado ao loopback/túnel administrativo.

## EC2, identidade e operação

- [ ] Confirme IMDSv2 obrigatório, AMIs atualizadas, volumes criptografados, patches e políticas IAM de menor privilégio.
- [ ] Verifique CloudTrail, alertas de atividade, logs, backups e retenção.
- [ ] Confirme que o instance profile não concede permissões administrativas ou acesso amplo a segredos.
- [ ] Revise a política de egress e o acesso de atualização de pacotes sem abrir portas inbound adicionais.

## Segredos e certificados

- [ ] Confirme que `.env`, `.env.aws`, chaves SSH, `ca-key.pem`, chaves de serviços e `privkey.pem` não estão versionados nem incluídos em imagens/pacotes.
- [ ] Guarde segredos em um gerenciador aprovado, restrinja arquivos locais e distribua apenas o material de certificado estritamente necessário a cada host.
- [ ] Confira validade, cadeia e SAN do certificado de borda para os nomes/IPs usados pelos clientes.
- [ ] Rotacione credenciais potencialmente compartilhadas antes de usar em produção; veja [rotacao-credenciais.md](rotacao-credenciais.md).

## Evidência e limites locais

Registre região, VPC, data/hora, IDs de instâncias/grupos, resultado das verificações e responsável, sem incluir valores de segredos. Compare a configuração observada com [auditoria-security-groups.md](auditoria-security-groups.md) e com um snapshot recente validado offline.

`bash deploy/aws/provision.sh --validate-security-groups` audita somente o template local. O verificador não pode provar localmente as regras atuais da conta, grupos adicionais associados, ACLs/rotas, endereços públicos reais, políticas IAM, estado de SSM, certificados implantados ou alterações feitas após a captura do snapshot. Não declare a AWS segura sem essas verificações autorizadas.
