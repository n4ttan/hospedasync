# Rotação de credenciais HospedaSync

Não inclua valores secretos em tickets, logs, relatórios, comandos compartilhados ou repositórios. Trate credenciais anteriormente compartilhadas como comprometidas. Este guia descreve operações para o proprietário; nenhuma conta externa ou segredo foi alterado nesta sessão.

## Preparação

1. Identifique cada consumidor e planeje uma janela de atualização coordenada.
2. Gere valores aleatórios novos em um gerenciador de segredos aprovado; não reutilize nem registre o valor em texto claro.
3. Atualize primeiro o armazenamento seguro e os consumidores em uma janela controlada. Verifique saúde e autenticação sem imprimir configurações.
4. Revogue o valor antigo, registre a rotação e monitore falhas de autenticação.

## Segredos da aplicação

- **JWT secret:** substituí-lo invalida os tokens assinados anteriormente. Atualize o Gateway, reinicie-o e faça novos logins.
- **Service secret HMAC:** atualize Gateway e todos os workers de forma coordenada; instâncias com valores diferentes deixarão de autenticar chamadas entre serviços.
- **Senha administrativa:** atualize pelo mecanismo de administração suportado pela aplicação e confirme login com a nova credencial. Não compartilhe a senha em comandos ou histórico de shell.
- **PostgreSQL e replicação:** altere as credenciais no banco e coordene a atualização do compose/secrets para primário, réplica e serviços consumidores. Verifique a replicação após a mudança.
- **Redis e RabbitMQ:** altere credenciais no serviço e nos clientes correspondentes, reinicie gradualmente e valide healthchecks/conectividade autenticada.
- **Chaves SSH:** revogue chaves antigas, crie novo par e atualize os mecanismos administrativos autorizados; prefira SSM Session Manager quando disponível.
- **CA privada e certificados de serviço:** se a chave da CA for exposta, gere uma nova CA, emita certificados com SANs corretos, distribua a nova CA por canal autenticado, atualize todos os serviços/clientes e remova a confiança antiga após a migração.
- **Certificado público Nginx:** renove a cadeia e a chave privada no host autorizado, confirme SAN/validade e reload controlado. Nunca envie a chave privada aos clientes.

## Armazenamento e confirmação local

- Mantenha `.env` e `.env.aws` fora do Git e com acesso restrito; prefira Secrets Manager/Parameter Store com IAM mínimo em ambientes AWS.
- Não leia valores para confirmar a rotação. Verifique somente nomes de arquivo, permissões, estado do serviço e autenticação por resultado booleano/status.
- Confirme que `.gitignore` e `.dockerignore` excluem arquivos de ambiente, certificados e chaves privadas; verifique caminhos rastreados com `git ls-files` sem exibir conteúdos.
- Depois da rotação, remova cópias temporárias por um procedimento de descarte seguro compatível com o armazenamento utilizado.

## Dependências externas

A rotação de chaves de API externas, credenciais AWS, tokens de repositório, e-mail e DNS deve ser feita pelos respectivos proprietários nos consoles/serviços oficiais. Este projeto não tenta alterar contas externas automaticamente.
