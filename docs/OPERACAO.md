# Operação

## 1. Ambiente local

`.\dev.ps1` gera os segredos em `infrastructure/secrets/mvp/`, que é ignorada pelo Git. Depois sobe Postgres, migrações e API, e cria as contas `admin.demo`, `lider.demo` e `contador.demo` quando o banco está vazio. O projeto Compose se chama `naap-monitor-mvp`. Para rodar comandos manuais com a mesma stack:

```powershell
$c = 'compose','-p','naap-monitor-mvp','-f','infrastructure/compose.yaml','-f','infrastructure/compose.mvp.yaml'
docker @c ps -a
docker @c logs portfolio-migrations
docker @c run --rm --no-deps accounts-admin --help
```

| Sintoma | Causa provável |
| --- | --- |
| `docker: not found` ou erro de pipe | O Docker Desktop está fechado ou em modo Windows. |
| A migração termina com erro depois de trocar os segredos | O volume antigo foi criado com outras senhas. Rode `.\dev.ps1 reset`. |
| O login funciona e a carteira aparece vazia | A conta não tem atribuição. Use o admin, em Pessoas. |
| A tela mostra "interface não compilada" (503) | A imagem foi gerada sem o frontend. Rode `.\dev.ps1` de novo para refazer o build. |
| Licitações dá erro | O PNCP está fora do ar ou a rede bloqueia `pncp.gov.br`. O cache continua disponível. |

Testes: `pwsh -File infrastructure/auth/verify.ps1` roda a suíte HTTP completa em uma stack descartável. `python -m unittest discover -s infrastructure/homolog` testa o empacotamento.

## 2. Acessar o servidor de homologação

A homologação fica em `tinaap@192.168.15.5`, na porta `8011`, publicada só em `127.0.0.1`. Abrir `http://192.168.15.5:8011` não funciona por desenho. Use um túnel:

```powershell
ssh -N -L 8011:127.0.0.1:8011 tinaap@192.168.15.5
# deixe aberto e acesse http://127.0.0.1:8011/
```

Se o próprio SSH falha, confira nesta ordem:

1. Você está na rede da NAAP ou na VPN? O IP `192.168.15.5` é privado.
2. `Test-NetConnection 192.168.15.5 -Port 22` deve mostrar `TcpTestSucceeded: True`. Se não mostrar, o problema é o firewall ou a VM está desligada. Confira pelo console do Proxmox.
3. Se aparecer "Permission denied (publickey)", sua chave não está em `~/.ssh/authorized_keys` do usuário `tinaap`. Adicione pelo console.
4. Se aparecer "REMOTE HOST IDENTIFICATION HAS CHANGED", a VM foi recriada. Confirme a nova impressão digital pelo console e rode `ssh-keygen -R 192.168.15.5`.
5. Se o túnel abre e a página não carrega, rode no servidor `curl -s http://127.0.0.1:8011/api/saude`. Se não vier `{"status":"ok"}`, veja `~/naap-monitor-homolog/stack/compose.sh ps -a` e os logs de `portfolio-migrations`.

O menu de Gestão (administrador geral) só existe quando `NAAP_PUBLIC_ORIGIN` está vazio, que é o caso da homologação acessada por túnel.

### 2.1 Endereço público pelo Cloudflare Tunnel (monitor.dcnaap.com.br)

O `cloudflared` roda como serviço no próprio servidor e encaminha `https://monitor.dcnaap.com.br` para `http://127.0.0.1:8011`. A aplicação só aceita esse nome quando ele está em `NAAP_TUNNEL_ORIGIN`. Sem isso, a resposta é "Invalid host header".

```bash
# no servidor, uma vez; vale a partir do próximo deploy
echo 'NAAP_TUNNEL_ORIGIN=https://monitor.dcnaap.com.br' >> ~/naap-monitor-homolog/stack/homolog.env
```

Pelo endereço do túnel entram contadores e líderes, com cookie `Secure`. O administrador geral e a Gestão só funcionam por ali com o Cloudflare Access ativo e configurado na aplicação (§2.2), que também passa a exigir o código do Access de todos. Sem isso, pelo Cloudflare o login do administrador geral é recusado, `/api/gestao` responde 404 e a Gestão fica só pelo túnel SSH (`http://127.0.0.1:8011`). Os e-mails de notificação passam a ter link para esse endereço.

Limites da aplicação (2026-12-18): pelo túnel, cada IP (o `Cf-Connecting-IP` do Cloudflare) pode errar a senha 20 vezes em 10 minutos; depois disso o login daquele IP responde 429 até a janela passar, mesmo com a senha certa (`NAAP_LOGIN_IP_FAILURES` muda o número). Também tem no máximo 2 logins em andamento por IP, para uma enxurrada não travar quem entra de outro lugar. Conexões de endereço interno (túnel SSH, Nginx da produção) ficam só com o limite por usuário, de 5 erros por minuto, para um atacante não trancar o login de todos. O corpo das requisições vai até 2 MB. As rotas de envio de arquivo têm limite maior: backup até 50 MB, arquivos de balanço e relatório BF até 20 MB, modelo de nota e anexo de sugestão até 5 MB. Acima disso a resposta é 413.

Não use `NAAP_PUBLIC_ORIGIN` na homologação. Ele é o modo de produção: desliga a Gestão de vez, exige HTTPS em todas as origens (o acesso pelo túnel SSH deixa de logar) e o deploy (`update-admin.sh`) recusa o arquivo.

Desde 2026-12-15 o Cloudflare Access está ativo em `monitor.dcnaap.com.br` (aplicação Self-hosted, política Allow "E-mails Certificados", login por One-time PIN): ninguém chega à tela de login sem antes confirmar um e-mail autorizado. Se o Access for removido no painel, o endereço volta a ficar aberto, protegido só pelo login, a menos que as variáveis do §2.2 estejam no `homolog.env` (aí a aplicação recusa tudo com 403).

### 2.2 Cloudflare Access (Zero Trust)

Com o Access ativo, quem abre `https://monitor.dcnaap.com.br` primeiro confirma o e-mail com um código enviado pela Cloudflare, e só depois vê a tela de login. A aplicação confere isso por conta própria (`backend/mvp/access.py`): com `NAAP_ACCESS_TEAM_DOMAIN` e `NAAP_ACCESS_AUD` definidos, toda requisição pelo endereço do túnel sem token válido do Access (cabeçalho `Cf-Access-Jwt-Assertion`, assinatura da equipe, audiência da aplicação, dentro da validade) recebe 403. Se o Access for desligado por engano no painel, o sistema fica fechado em vez de aberto. O túnel SSH (`http://127.0.0.1:8011`) não passa por essa conferência. O administrador geral e a Gestão pelo túnel exigem ainda o e-mail do token em `NAAP_ACCESS_ADMIN_EMAILS`. A senha continua obrigatória para todos.

1. Cloudflare Zero Trust > Integrations > Identity providers > Add new identity provider > **One-time PIN** (não vem ligado por padrão).
2. Zero Trust > Access controls > Applications > Create new application > **Self-hosted and private** > Add public hostname: nome "NAAP Monitor", domínio `monitor.dcnaap.com.br` (caminho vazio, vale para o site inteiro), duração da sessão de 24 horas.
3. Política **Allow**, regra Include > Emails com o e-mail de cada contador, líder e administrador (ou "Emails ending in" `@naap.com.br`, se todos usam esse domínio). Quem não estiver na lista não recebe o código.
4. Em Access controls > Applications > (a aplicação) > Edit > Additional settings, copie o **Application Audience (AUD) Tag**. O nome da equipe aparece em Zero Trust > Settings > Team name and domain (o domínio é `<equipe>.cloudflareaccess.com`).
5. No `cloudflared`, não defina `httpHostHeader`, porque a aplicação precisa receber o nome original.
6. No servidor, acrescente ao `homolog.env` (valores de exemplo):

   ```bash
   cat >> ~/naap-monitor-homolog/stack/homolog.env <<'EOF'
   NAAP_ACCESS_TEAM_DOMAIN=<equipe>.cloudflareaccess.com
   NAAP_ACCESS_AUD=<AUD Tag>
   NAAP_ACCESS_ADMIN_EMAILS=seu.email@naap.com.br
   EOF
   ```

   Defina domínio e AUD juntos (só um deles impede a aplicação de subir). Vários administradores: separe os e-mails por vírgula. Sem `NAAP_ACCESS_ADMIN_EMAILS`, contadores entram pelo Access e a Gestão continua só por SSH. Administrador com e-mail fora da lista que acerta a senha vê "O acesso de administração não está liberado para você neste endereço. Entre em contato com o administrador do sistema."; senha errada continua com "Usuário ou senha inválidos", para não revelar quem é administrador. A tentativa aparece em Logs técnicos > Acessos como Bloqueado.
7. Faça o deploy (as variáveis já são repassadas pelo `compose.mvp.yaml`). Entre em `https://monitor.dcnaap.com.br`: deve aparecer a tela da Cloudflare pedindo o e-mail. Uma aba anônima sem o código deve ficar nessa tela; `/cdn-cgi/access/get-identity` mostra o e-mail validado.

Se alguém autorizado receber "Acesso negado: entre pelo Cloudflare Access", `docker logs` do serviço `mvp` mostra "Token do Cloudflare Access recusado" com o motivo (audiência, emissor ou validade). O servidor precisa de saída HTTPS para `<equipe>.cloudflareaccess.com`, de onde vêm as chaves públicas (guardadas por uma hora).

Para dar acesso a alguém novo: inclua o e-mail na política "E-mails Certificados" (Access controls > Policies) **e** crie a conta no sistema (Gestão > Pessoas e acessos). Para tirar o acesso: remova o e-mail da política e desative a conta. A sessão do Access dura 24 horas, então quem já entrou pode continuar até ela expirar. Para cortar na hora, abra a pessoa na lista de usuários do Zero Trust e use **Revoke session**.

## 3. Atualizar a homologação

**Manual**, a partir do seu PC (PowerShell 7), na raiz do projeto:

```powershell
pwsh -File .\infrastructure\homolog\update-admin.ps1 -Server tinaap@192.168.15.5
```

O script empacota os arquivos da aplicação, inclusive os ainda não commitados. No servidor, ele faz backup lógico do banco, aplica as migrações e troca o contêiner. Se a saúde falhar, volta para a imagem anterior.

**Automática (CI/CD).** O workflow `.github/workflows/homolog.yml` testa cada push na `main`, compila o frontend, empacota com `package.sh` e, se `NAAP_DIRECT_DEPLOY=true`, roda `reconcile.py` no runner self-hosted do servidor. O reconciliador só aceita arquivos da lista em `reconcile.py` e recusa o pacote se o `Dockerfile`, o `Dockerfile.dockerignore` ou os arquivos de Compose forem diferentes dos que estão instalados no servidor.

> Esta versão mudou o `Dockerfile` e moveu o `.dockerignore` para `backend/mvp/Dockerfile.dockerignore` para compilar a nova SPA. Antes do próximo deploy automático, reinstale a configuração confiável com `pwsh -File .\infrastructure\homolog\setup-runner.ps1`. O mesmo vale sempre que `infrastructure/compose*.yaml` mudar (a versão das notificações adicionou a pasta `notifications` ao serviço `mvp`). Se usar o modo periódico, reenvie o instalador do CD.

**Primeiro administrador** em banco novo, uma única vez, no servidor:

```bash
"$HOME/naap-monitor-homolog/stack/compose.sh" run --rm --no-deps accounts-admin bootstrap-admin nome.sobrenome 'Nome Completo'
```

Os demais usuários, grupos, lideranças e administradores são criados pela interface, em Gestão.

**Estrutura das equipes em lote:** em Gestão > Mapa de grupos > Importar estrutura, cole uma linha por grupo (`Grupo A: Laura, Matheus e Fabio Henrique (líder)`). A prévia mostra o que será criado; nada é apagado, e grupos ou pessoas que já existem (mesmo nome no mesmo grupo) são mantidos, só ganhando a liderança se marcada. As contas novas recebem senha inicial aleatória, exibida uma única vez para ser copiada e entregue por canal seguro.

**Contratação individual:** em Gestão > Mapa de grupos, use **Novo grupo** ou **Nova pessoa** (nome, grupo, papel de contador ou contador-líder; usuário e senha provisória são sugeridos e mostrados uma vez ao final). Pessoas e acessos também cadastra pessoas no grupo selecionado. Prefeituras e entidades ficam em Gestão > Clientes.

**Editar grupos, mudar pessoas de grupo e passar carteiras:** no Mapa de grupos, o lápis do grupo abre **Editar grupo** (renomear, sem repetir o nome de outro grupo; escolher a cor do grupo, uma de 8, que é a mesma no mapa e no organograma para todos os perfis; excluir só aparece com o grupo vazio, digitando o nome). Ao abrir uma pessoa no mapa, ou no cartão dela em Pessoas e acessos, há **Mudar de grupo** e **Passar carteira**. Passar carteira entrega os clientes escolhidos a outra pessoa ativa do mesmo grupo (vale também para conta desativada, no caso de desligamento). Mudar de grupo deixa a carteira no grupo de origem (com quem for escolhido ou sem responsável) e leva a pessoa, como contador ou líder. Quem assume recebe só os clientes: análises, notas, anotações, sugestões e tarefas são de cada perfil e vão junto com quem muda de grupo; os clientes citados nesses documentos aparecem arquivados no grupo novo. As rotinas pessoais vão junto, o sino deixa de mostrar os avisos do grupo antigo e as anotações de clientes que ficaram para trás aparecem em Minha carteira, em "Anotações de clientes que saíram da sua carteira", só para leitura (o mesmo vale para quem passou a carteira adiante). A liderança de cada grupo vê a carteira completa do próprio grupo.

**Excluir uma pessoa:** em Pessoas e acessos, desative a conta (ícone de bloqueio) e depois use a lixeira no cartão dela, digitando o usuário e a sua senha de administrador para confirmar (a senha é conferida no servidor; 5 erros seguidos bloqueiam por um minuto). Some a conta e os dados dela (carteira, anotações, avisos publicados, solicitações, alertas, canais e o histórico de ações dela); fica só o registro `account.deleted` da administração. O mesmo usuário pode ser cadastrado de novo. Cópias de segurança feitas antes da exclusão ainda contêm a conta.

**Comunicados do sistema:** em Avisos > Publicar aviso, escolha Manutenção programada, Novidade ou Atualização do sistema. Vai para todos os contadores e líderes (sino, mural e painel inicial) e para os canais externos de quem recebe avisos. Publique a manutenção antes de rodar um deploy que derrube o sistema.

**Avisos arquivados:** arquivar tira o aviso do mural, mas ele continua no banco. Em Avisos > Arquivados (só administrador geral) dá para restaurar, excluir um aviso ou usar Excluir todos. A exclusão apaga também os alertas do sino gerados pelo aviso e não tem volta; cópias de segurança anteriores ainda o contêm.

**Senhas:** só o administrador geral define senha de contador e líder: no cadastro individual, na importação ou no painel Acesso de Pessoas e acessos. Em cada um, a opção "Alterar senha ao logar" (marcada por padrão) decide se a senha é provisória; se for, no próximo login a pessoa só entra no sistema depois de criar a própria senha. A regra vale no servidor: até a troca, a API só aceita conferir a sessão, trocar a senha e sair (o resto responde 403 com `X-NAAP-Password-Change: 1`). Fora dessa troca obrigatória, contador e líder não trocam a senha (a API responde 403); Meu perfil mostra "Definida pela administração". A redefinição pela CLI (`reset-password`) é sempre provisória. O administrador geral também troca a própria senha em Meu perfil (senha atual obrigatória; as outras sessões dele são encerradas). Novos administradores são criados em Gestão > Administradores. Mínimo de 8 caracteres para todos.

**Esqueceu a senha / reenviar acessos:** em Pessoas e acessos, o ícone de chave da pessoa abre o painel de acesso: nova senha (ou gerar uma forte), confirmação, medidor de força e a opção "Alterar senha ao logar". A redefinição encerra as sessões abertas da pessoa. Para refazer os acessos de uma equipe inteira sem apagar nada, use Importar estrutura com a opção "Gerar nova senha provisória para quem já está cadastrado".

## 4. Produção (piloto)

1. Use um checkout fixo da revisão aprovada. Rode `python3 infrastructure/mvp/prepare-production.py --stack naap-monitor-piloto --port 8010 --public-origin https://SEU-DOMINIO`. O script gera `.env.production` e os três segredos fora do repositório.
2. Suba com `docker compose --env-file <arquivo> -p naap-monitor-piloto -f infrastructure/compose.yaml -f infrastructure/compose.mvp.yaml -f infrastructure/compose.production.yaml up -d --build --wait mvp`.
3. Publique por Nginx, a partir de `infrastructure/production/nginx.conf.example`. O exemplo começa com `deny all`, limita `POST /api/sessao` e preserva o `Host`. Com origem pública, o cookie passa a ser `__Host-naap_session` com `Secure`, e a Gestão web fica desligada. Contas e grupos passam a ser criados pela CLI `accounts-admin`.
4. Valide com `pwsh -File .\infrastructure\auth\verify-homolog-login.ps1 -BaseUrl https://SEU-DOMINIO/`.

Para usar o Portainer, gere a stack com `docker compose ... config --format json | python3 infrastructure/auth/render-portainer.py` e cole no editor de stacks.

## 5. Backup e restauração

### 5.1 Pelo sistema (Gestão > Cópias de segurança)

Tela do administrador geral em `/gestao/backup` (migração 0018, `backend/mvp/backup.py` e `infrastructure/auth/backup.sql`).

- **O que entra.** Todas as tabelas de `naap_portfolio` e `naap_auth`: grupos, pessoas e senhas (hash), carteiras, municípios, entidades, atribuições, anotações, avisos, solicitações, alertas, preferências, canais, ferramentas, registros do monitor PNCP e auditoria. Ficam de fora sessões, a fila de entrega de notificações, o cache `naap_mvp` e os arquivos de credenciais dos canais (`notifications/*.json`, que vivem no `NAAP_SECRET_DIR`).
- **Automática.** Uma por dia, depois do horário escolhido na tela (padrão 02:00, horário de Brasília), guardando as últimas 14. O agendador roda dentro da API a cada 10 minutos (`NAAP_BACKUP_SCHEDULER=0` desliga). Manuais e arquivos enviados ficam até alguém excluir. Cópias "Antes de restaurar" guardam as 5 últimas.
- **Onde ficam.** Na tabela `naap_auth.backup`, no próprio banco. Isso cobre erro humano e dados estragados, mas não a perda do servidor. Para isso, o PC copia cada cópia sozinho para o OneDrive (§5.3). O arquivo tem dados pessoais e hashes de senha.
- **Restaurar.** Botão Restaurar, digitar `RESTAURAR`. Tudo roda numa transação: o sistema guarda uma cópia do estado atual, apaga e recarrega as tabelas na ordem das chaves, sem disparar gatilhos de alerta. Se algum dado violar uma restrição, nada muda. Todas as sessões caem, menos a do administrador que restaurou (se a conta dele existir na cópia).
- **Migrar de servidor.** No servidor antigo, Fazer cópia agora e Baixar. No novo, suba a mesma versão do código (as migrações criam o banco vazio), crie o primeiro administrador com `bootstrap-admin`, entre em Cópias de segurança, Enviar arquivo e confirme a restauração; depois entre com a conta de administrador do servidor antigo. A cópia só restaura em banco com a mesma versão de migração (mostrada na tela); se a versão for diferente, atualize o destino antes. Copie também a pasta `notifications/` do `NAAP_SECRET_DIR`.

### 5.2 Dump completo pelo servidor

```bash
naap_compose exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/secrets/postgres_password)"
  pg_dump -w -h 127.0.0.1 -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > naap.dump
sha256sum naap.dump > SHA256SUMS
```

- Guarde o dump em disco criptografado e fora do Git, porque ele contém credenciais e sessões.
- Para restaurar, primeiro rode `portfolio-migrations` em um banco de bootstrap, para criar os papéis. Depois rode `createdb --template=template0` e `pg_restore --exit-on-error --single-transaction` em um banco vazio. Compare as versões em `naap_portfolio.schema_migration` e as contagens de grupos, contas e atribuições. Apague `naap_auth.session` e `naap_auth.general_session` no banco restaurado e aponte `POSTGRES_DB` para ele.
- Voltar para uma imagem anterior não desfaz migrações. Se precisar reverter dados, use um backup restaurado e conferido.

### 5.3 Cópia fora do servidor: OneDrive pelo PC

Uma tarefa agendada do Windows roda `infrastructure/homolog/backup-drive.ps1` às 09:00 e às 15:00 (se o PC estiver desligado, roda assim que ligar). O script entra no servidor por SSH, pega cada cópia nova de `naap_auth.backup` (automáticas, manuais e "Antes de restaurar"; as enviadas por arquivo ficam de fora) e grava o mesmo `.json.gz` do botão Baixar na pasta `NAAP-Monitor-Backups` do OneDrive da empresa (por exemplo `C:\Users\<você>\OneDrive - NAAP\NAAP-Monitor-Backups`). O OneDrive envia a pasta para a nuvem da Microsoft 365. Na pasta ficam 90 dias de cópias, nunca menos que as 14 mais recentes.

Limites: só copia com o PC ligado e você logado. Como o servidor guarda 14 cópias automáticas, o PC pode ficar até duas semanas desligado sem perder nenhuma. Os arquivos vão sem criptografia extra e têm dados pessoais e hashes de senha: deixe a pasta sem compartilhamento.

**Instalação (uma vez, no PC).**

1. Confira que o **OneDrive** do Windows está conectado com a conta Microsoft 365 da NAAP (ícone de nuvem na barra de tarefas).
2. **Entrar no servidor sem senha.** Teste no PowerShell: `ssh -o BatchMode=yes tinaap@192.168.15.5 true`. Se não der erro, pule este passo. Se der erro, crie uma chave e envie ao servidor (a senha do servidor é pedida só desta vez):

   ```powershell
   ssh-keygen -t ed25519        # Enter em todas as perguntas, sem frase-senha
   type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh tinaap@192.168.15.5 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
   ```

3. Na raiz do projeto:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\infrastructure\homolog\backup-drive.ps1 -Instalar
   ```

   Cria a tarefa "NAAP Monitor - backup no OneDrive" e já copia o que existe (devem aparecer linhas `Copiado: naap-monitor-backup-...`). O script acha o OneDrive da empresa sozinho; para outra pasta, acrescente `-Pasta "C:\caminho\NAAP-Monitor-Backups"`. A tarefa usa o script da pasta do projeto: se mover a pasta, rode o `-Instalar` de novo.

**Acompanhar.** O registro fica em `%LOCALAPPDATA%\NAAP\backup-drive.log` (uma linha por arquivo e um resumo `Fim: copiados=... falhas=...`). Para copiar agora: `Start-ScheduledTask 'NAAP Monitor - backup no OneDrive'`. Uma cópia que falha é tentada de novo na próxima execução. Arquivos apagados pela retenção ainda ficam um tempo na lixeira do OneDrive.

**Restaurar.** Pegue o arquivo na pasta do OneDrive e envie em Gestão > Backup e restauração > Enviar arquivo (§5.1). O `vNN` do nome é a versão de migração: o sistema de destino precisa estar na mesma.

## 6. Coleta do PNCP sob demanda

```bash
naap_compose run --rm --no-deps accounts-admin monitoring <UUID_GRUPO> <CNPJ> enable
naap_compose run --rm --no-deps collector <UUID_GRUPO> <CNPJ> 2026-12-01 2026-12-01 6 --max-pages 3
```

Para retomar uma coleta, repita os mesmos filtros. `--replay` reprocessa uma janela que já terminou, e a deduplicação continua valendo.

### 6.1 Conferência de IBGE e CNPJ dos clientes

Os formulários de cliente (Minha carteira e Gestão > Clientes) só aceitam municípios da tabela do IBGE embutida na API (`backend/mvp/municipios.py`, 5.571 municípios) e conferem cada CNPJ antes de gravar: dígitos verificadores, consulta à Receita pela BrasilAPI e, se ela falhar, ao PNCP. O CNPJ de outro município é recusado.

- O servidor precisa de saída HTTPS para `brasilapi.com.br` e `pncp.gov.br`. Para conferir: `curl -s https://brasilapi.com.br/api/cnpj/v1/<CNPJ> | head -c 300`.
- Cada consulta fica 30 dias em `naap_auth.cnpj_directory`. Para forçar nova consulta de um CNPJ: `DELETE FROM naap_auth.cnpj_directory WHERE cnpj = '<CNPJ>';`.
- Se as duas fontes estiverem fora do ar, o cadastro da entidade responde "tente de novo em instantes" e nada é gravado.
- Atualizar a tabela de municípios (novo município criado por lei) é trocar `municipios.py` e fazer deploy.

### 6.2 Cliente que deixou de ser atendido

Em Gestão > Clientes, o ícone de arquivo no cartão do município (ou na linha da entidade) mostra quem perde o cliente na carteira e arquiva. Na aba Arquivados ficam os botões Reativar e excluir (lixeira). A exclusão pede o nome do cliente e a senha do administrador e não tem volta pela tela: só restaurando um backup anterior, que traz de volta o sistema inteiro daquele momento. Se não houver backup recente, gere um antes.

Conferir pelo banco o que está arquivado:

```sql
SELECT t.name, m.name, m.archived_at FROM naap_portfolio.municipality m JOIN naap_portfolio.tenant t USING (tenant_id) WHERE m.archived_at IS NOT NULL;
SELECT action, resource_key, occurred_at FROM naap_portfolio.audit_event WHERE action LIKE 'client.%' ORDER BY occurred_at DESC LIMIT 20;
```

### 6.3 Ficha de pontos de atenção

A ficha (`/licitacoes/ficha/...`) consulta o PNCP na hora em que é aberta (`/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}`, `/itens` e `/arquivos`). Se o PNCP não responder, a página mostra o que veio do monitor e marca os pontos dependentes como "não conferido", com botão para tentar de novo. O link da ficha no e-mail usa `NAAP_TUNNEL_ORIGIN` (ou `NAAP_PUBLIC_ORIGIN`); sem eles o e-mail sai só com o link do PNCP.

## 7. Notificações (e-mail, Telegram, Slack, WhatsApp)

O monitor roda dentro da API e não precisa de comando: a cada 20 minutos consulta o PNCP para as carteiras e gera os alertas. Cada contador escolhe em **Meu perfil** o que acompanhar e por quais canais receber, informando **o próprio endereço** (pode ser pessoal). O sino do topo sempre mostra os alertas. O servidor só guarda a credencial do **remetente** de cada canal, um JSON por canal na pasta `notifications/` dos segredos:

- homologação: `/home/tinaap/naap-monitor-homolog/stack/secrets/notifications/` (vem de `NAAP_SECRET_DIR` em `homolog.env`);
- local: `infrastructure/secrets/mvp/notifications/` (criada pelo `dev.ps1`, fora do Git).

Sem o arquivo, o canal aparece como "Indisponível". Os arquivos são lidos a cada envio: trocar uma credencial não exige reiniciar. Nunca commite esses arquivos.

### 7.1 Primeira instalação (feita em 2026-12-11)

1. No PC, antes do push que muda `infrastructure/compose*.yaml`: `pwsh -File .\infrastructure\homolog\setup-runner.ps1` (o CD recusa o pacote se o Compose diferir do instalado).
2. No servidor, crie a pasta **antes** do deploy (se o Docker criar, ela fica como root):

```bash
SEC="$(grep -h '^NAAP_SECRET_DIR=' ~/naap-monitor-homolog/stack/homolog.env | cut -d= -f2)"
echo "$SEC"                       # precisa mostrar um caminho
install -d -m 0755 "$SEC/notifications"
```

Se o deploy já tiver criado a pasta como root: `sudo chown tinaap: "$SEC/notifications" && chmod 0755 "$SEC/notifications"` e `~/naap-monitor-homolog/stack/compose.sh restart mvp`.

### 7.2 E-mail pelo Brevo (canal em uso)

Escolhido por não exigir aprovação de empresa. Plano grátis: 300 e-mails por dia. O Gmail com senha de app foi descartado porque o Google bloqueou a criação da senha ("confirmar identidade").

1. Crie a conta em brevo.com com o e-mail remetente e confirme o link recebido. O remetente precisa estar confirmado no Brevo. Com remetente @gmail.com a Brevo troca o endereço exibido por `...@NNNN.brevosend.com`; para usar `@naap.com.br`, siga a §7.2.1.
2. No Brevo: menu do usuário > **SMTP e API** > aba **SMTP**. Anote o **Login** (`...@smtp-brevo.com`) e clique em **Gerar nova chave SMTP** (começa com `xsmtpsib-`; a `xkeysib-` da aba Chaves de API **não** serve).
3. No servidor (não há `nano`; o `cat` abaixo cria ou sobrescreve o arquivo):

```bash
cat > "$SEC/notifications/email.json" <<'EOF'
{
  "host": "smtp-relay.brevo.com",
  "port": 587,
  "security": "starttls",
  "username": "LOGIN@smtp-brevo.com",
  "password": "xsmtpsib-CHAVE",
  "sender": "NAAP Monitor <remetente@confirmado.no.brevo>"
}
EOF
chmod 0644 "$SEC/notifications/email.json"   # o contêiner roda como uid 10001; a pasta de cima é privada
python3 -m json.tool "$SEC/notifications/email.json" >/dev/null && echo OK
```

O `sender` precisa do e-mail entre `< >`. Outros provedores: Gmail `smtp.gmail.com` com senha de app; Microsoft 365 `smtp.office365.com` com SMTP autenticado habilitado na caixa; porta 465 usa `"security": "ssl"`.

#### 7.2.1 Remetente com domínio próprio (naap.com.br no Cloudflare)

Com um remetente `@gmail.com`, a Brevo não pode assinar o e-mail em nome do Gmail (DMARC). Por isso ela troca o endereço por `...@NNNN.brevosend.com` e põe o Gmail como "responder para". Para aparecer `NAAP Monitor <alertas@naap.com.br>`, autentique o domínio na Brevo. O login da conta Brevo (Gmail), o `username` e a chave SMTP do `email.json` **não mudam**. Só o campo `sender` muda.

Pré-requisito: acesso ao Cloudflare com permissão de editar o DNS da zona `naap.com.br`. **Não altere os registros MX nem o SPF já existentes**, porque eles atendem às caixas de e-mail atuais do domínio. A Brevo não pede SPF para envio em IP compartilhado.

**1. Conferir o DMARC atual (Cloudflare)**

Em dash.cloudflare.com, abra a conta, depois a zona **naap.com.br** e depois **DNS > Registros**. Na busca, digite `_dmarc`.
- Se não houver registro, crie o da Brevo no passo 3.
- Se já houver um registro, **não crie outro**, porque o domínio só pode ter um DMARC. Edite o existente e acrescente `; rua=mailto:rua@dmarc.brevo.com` no fim, se ainda não houver um `rua=`.

**2. Adicionar o domínio (Brevo)**

Abra o menu da conta (canto superior direito) e vá em **Remetentes, domínios e IPs > Domínios > Adicionar um domínio**. Informe `naap.com.br`. A Brevo lista 3 ou 4 registros, cada um com botões **Copiar nome** e **Copiar valor**. Se ela oferecer configuração automática com login no Cloudflare, pode usar, e depois confira os registros como no passo 3. Para fazer à mão, escolha a opção manual.

**3. Criar os registros (Cloudflare > DNS > Registros > Adicionar registro)**

Copie nome e valor **exatamente** da tela da Brevo. A tabela abaixo mostra o formato; os valores reais são da sua conta.

| Registro Brevo | Tipo | Nome (campo do Cloudflare) | Conteúdo / Destino | Proxy |
|---|---|---|---|---|
| Código Brevo | TXT | `@` (ou `naap.com.br`) | `brevo-code:xxxxxxxx...` | (não se aplica) |
| DKIM 1 | CNAME | `brevo1._domainkey` | `b1.naap-com-br.dkim.brevo.com` | **Somente DNS** (nuvem cinza) |
| DKIM 2 | CNAME | `brevo2._domainkey` | `b2.naap-com-br.dkim.brevo.com` | **Somente DNS** (nuvem cinza) |
| DMARC | TXT | `_dmarc` | `v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com` | (não se aplica) |

Cuidados específicos do Cloudflare:
- **Proxy desligado** nos CNAME. Com a nuvem laranja (Proxied), o Cloudflare responde com IPs próprios e a Brevo não encontra o DKIM.
- **Nome curto.** O Cloudflare completa com `.naap.com.br` sozinho. Se colar o nome completo copiado da Brevo (`brevo1._domainkey.naap.com.br`), ele também aceita e mostra a forma curta. Nunca deixe `naap.com.br.naap.com.br`.
- **CNAME flattening.** Em **DNS > Configurações**, se estiver "Achatar todos os CNAMEs" (Flatten all CNAMEs), mude para achatar só o apex. Senão os CNAME do DKIM viram respostas A/TXT e a autenticação falha.
- **TTL** pode ficar em Automático.
- Se a Brevo mostrar o DKIM como **um TXT** (`mail._domainkey`, valor `k=rsa;p=...`) em vez de dois CNAME, cole o valor inteiro num registro TXT. O Cloudflare aceita valores longos sem precisar dividir.
- Já existe TXT no `@` (SPF, Google etc.)? Tudo bem: o código Brevo é **mais um** TXT no `@`, não substitui nenhum.

**4. Conferir a propagação (PowerShell no PC)**

```powershell
Resolve-DnsName naap.com.br -Type TXT -Server 1.1.1.1 | Select-Object -ExpandProperty Strings   # deve listar brevo-code:...
Resolve-DnsName brevo1._domainkey.naap.com.br -Type CNAME -Server 1.1.1.1                         # NameHost = b1....dkim.brevo.com
Resolve-DnsName brevo2._domainkey.naap.com.br -Type CNAME -Server 1.1.1.1
Resolve-DnsName _dmarc.naap.com.br -Type TXT -Server 1.1.1.1 | Select-Object -ExpandProperty Strings  # um único v=DMARC1
```

No Cloudflare costuma levar poucos minutos. Se o CNAME aparecer como registro A, o proxy ou o flattening ainda está ativo.

**5. Autenticar (Brevo)**

Em **Domínios**, clique em **Autenticar este domínio de e-mail**. Os itens ficam verdes. A Brevo aceita até 48 h de propagação; enquanto isso, repita o clique.

**6. Cadastrar o remetente (Brevo)**

Vá em **Remetentes, domínios e IPs > Remetentes > Adicionar remetente**, com nome `NAAP Monitor` e e-mail `alertas@naap.com.br`. Se a Brevo pedir confirmação, ela manda um código para esse endereço, que então precisa receber e-mail. Nesse caso, use uma caixa existente do domínio ou crie um encaminhamento para ela (por exemplo, **Cloudflare > Email > Email Routing**, que só funciona se o domínio não tiver outro MX; se tiver, crie o alias no provedor de e-mail atual).

**7. Trocar o remetente no servidor e testar**

```bash
SEC=~/naap-monitor-homolog/stack/secrets
cp "$SEC/notifications/email.json" "$SEC/notifications/email.json.bak"
sed -i 's#"sender": *"[^"]*"#"sender": "NAAP Monitor <alertas@naap.com.br>"#' "$SEC/notifications/email.json"
grep sender "$SEC/notifications/email.json"
python3 -m json.tool "$SEC/notifications/email.json" >/dev/null && echo OK
```

A API relê o arquivo a cada envio, então não precisa reiniciar nada. Teste com o `smtp-check.py` (§7.3). No Gmail, abra a mensagem e clique na seta ao lado de "para mim". O esperado é **de:** `alertas@naap.com.br`, **enviado por:** `naap.com.br` e **assinado por:** `naap.com.br`. Para voltar atrás: `mv "$SEC/notifications/email.json.bak" "$SEC/notifications/email.json"`.

| Sintoma | Causa provável |
|---|---|
| Brevo não reconhece o DKIM | Proxy laranja, flattening ligado ou nome duplicado (`.naap.com.br.naap.com.br`) |
| Brevo não reconhece o DMARC | Existem dois registros `_dmarc`; deixe só um |
| E-mail ainda sai como `brevosend.com` | `sender` antigo no `email.json` ou domínio ainda não autenticado (passo 5) |
| SMTP responde "sender not valid" | Remetente não cadastrado ou não confirmado no passo 6 |
| E-mail cai no spam | Aguarde a propagação; depois de algumas semanas sem problema, o DMARC pode subir para `p=quarantine` |

### 7.3 Testar o envio

- **Credencial, sem a API** (`infrastructure/homolog/smtp-check.py`). Do PC, em PowerShell:

  ```powershell
  Get-Content -Raw .\infrastructure\homolog\smtp-check.py |
    ssh tinaap@192.168.15.5 'python3 - ~/naap-monitor-homolog/stack/secrets/notifications/email.json voce@exemplo.com'
  ```

  `ENVIADO` indica que o provedor aceitou; `FALHOU: login ou chave` indica username ou password errados; `remetente recusado` indica sender não confirmado no Brevo.
- **Pela aplicação:** entre como contador ou líder (o admin não tem carteira), **Meu perfil > Onde receber > E-mail**: informe o endereço, ligue, **Salvar notificações** e **Enviar teste** (chega em até 1 minuto; olhe o spam). O canal mostra "Último envio há X" ou o selo **Falhou** com o motivo.
- **No Brevo:** **Transacional > Logs** (ou Real-time) lista cada mensagem com o status (entregue, aberto, bounce, bloqueado) e o uso do limite diário.
- **Na API:** `~/naap-monitor-homolog/stack/compose.sh logs --tail 100 mvp | grep naap.notifier`. Para conferir a montagem da pasta: `~/naap-monitor-homolog/stack/compose.sh exec mvp ls -l /run/naap-notifications`.

### 7.4 Outros canais (opcionais)

| Arquivo | Conteúdo | Como obter |
| --- | --- | --- |
| `telegram.json` | `{"token": "123456:ABC..."}` | @BotFather > `/newbot`. Sem aprovação. Cada contador clica em **Conectar Telegram** no perfil e toca em Iniciar no bot. |
| `slack.json` | `{"token": "xoxb-..."}` | api.slack.com/apps > Create New App > OAuth & Permissions > escopo `chat:write` > Install to Workspace. Cada contador informa o ID de membro (perfil > ⋮ > Copiar ID de membro). |
| `whatsapp.json` | `{"token": "...", "phone_number_id": "...", "template": "naap_alerta", "language": "pt_BR", "api_version": "v23.0"}` | WhatsApp Cloud API da Meta: app do tipo Empresa em developers.facebook.com, token permanente de usuário do sistema e modelo aprovado (Utilidade, corpo `NAAP Monitor: {{1}}`). Exige verificação da empresa pela Meta; adiado. |

Mesmo procedimento dos outros canais: criar com `cat > ... <<'EOF'`, `chmod 0644` e conferir com `json.tool`.

## 8. Análise de balanços com IA (chave da API da Claude)

A ferramenta só analisa com a chave instalada no servidor. Sem ela, a tela avisa "IA não configurada" e nada sai do servidor.

1. Crie a chave em console.anthropic.com > API Keys (de preferência num workspace só do NAAP Monitor, com limite de gasto mensal).
2. Grave em `ia/anthropic_api_key` dentro do `NAAP_SECRET_DIR` (local: `infrastructure/secrets/mvp/ia/`, criada pelo `dev.ps1`):

```bash
SEC=/home/tinaap/naap-monitor-homolog/stack/secrets
install -d -m 0755 "$SEC/ia"
read -rs CHAVE && printf %s "$CHAVE" > "$SEC/ia/anthropic_api_key" && unset CHAVE
chmod 0644 "$SEC/ia/anthropic_api_key"   # o contêiner roda como uid 10001; a pasta de cima é privada
```

A mesma chave atende o **Perguntar** de Rotinas e POPs (cada pergunta é uma chamada, com a base de conhecimento em cache; custa centavos). A API relê o arquivo a cada análise: trocar a chave não exige reinício. Esta versão mudou `infrastructure/compose.mvp.yaml` (pasta `ia` montada em `/run/naap-ia`): rode `pwsh -File .\infrastructure\homolog\setup-runner.ps1` antes do push, como no §3. Para conferir: `~/naap-monitor-homolog/stack/compose.sh logs --tail 100 mvp | grep naap.balance`.

Custo: cada análise faz duas chamadas ao `claude-opus-5-5` (US$ 4 por milhão de tokens de entrada, US$ 20 de saída). As duas mandam o mesmo prefixo (instruções + documentos) e o mesmo esquema de saída, então a segunda lê os documentos do cache, a cerca de 5% do preço, quando começa até 5 minutos depois da primeira. Um PDF de demonstrações de 30 a 60 páginas costuma ficar entre US$ 0,50 e US$ 2,00 por análise. As avaliações dos contadores ficam em `feedback` e `feedback_comment`:

```sql
SELECT client_name, fiscal_year, status, feedback, feedback_comment, usage FROM naap_auth.balance_analysis ORDER BY created_at DESC;
```

Sem a chave, a análise continua útil: **Digitar os valores** conclui a análise sem IA (`model = 'regras'`), sem nada sair do servidor. As notas explicativas ficam na ferramenta própria **Notas explicativas** (`/notas`, migração 0028, chave `notas-explicativas` em Ferramentas), que puxa os valores da análise do mesmo cliente e exercício, ou recebe os valores digitados, e não usa IA. Exportam para Word (`.docx`) e imprimem em PDF pelo navegador. Na aba **Modelo do time** (migração 0033), o contador preenche o Word padrão do grupo (campos grifados) a partir do Balanço Financeiro em PDF, lido sem IA; o PDF não fica guardado. Esta versão acrescentou `pypdf` em `backend/mvp/requirements.txt`. O botão **Baixar PDF** (e o lote em PDF) converte o mesmo Word com o LibreOffice sem interface instalado na imagem (`backend/mvp/pdf_export.py`, até 2 conversões ao mesmo tempo, área temporária `tmpfs /tmp` no `compose.mvp.yaml`). Como o Dockerfile e o compose mudaram, rode `pwsh -File .\infrastructure\homolog\setup-runner.ps1` antes do push (§3). Sem o LibreOffice, o PDF responde 503 e o Word continua funcionando. Desde a migração 0037 o relatório também pode ser enviado em Word (.docx, .doc, .odt, .rtf) e o modelo do time em .docx, .doc, .odt, .rtf ou PDF (o PDF não usa o LibreOffice; `pdfminer.six` entrou no `requirements.txt`); esses formatos passam pelo mesmo LibreOffice (sem ele, 503). O relatório de município ou entidade fora da carteira também gera as notas (aparece como "fora da carteira" na lista). A migração 0039 liga a análise de balanços às notas do mesmo cliente e exercício (atalhos, conferências dos dois lados e leitura do BF já enviado na análise) e tira o contador de tokens da tela dos contadores; o limite mensal continua valendo e aparece só na Gestão. Para ver o uso:

```sql
SELECT coalesce(model, '—') AS modo, count(*) FROM naap_auth.balance_analysis WHERE status = 'concluida' GROUP BY 1;
SELECT amounts_source, count(*), sum(jsonb_array_length(notes)) AS notas FROM naap_auth.note_document GROUP BY 1;
SELECT name, statement, jsonb_array_length(fields) AS campos, created_by_name FROM naap_auth.note_template ORDER BY updated_at DESC;
```

### 8.1 Consumo de IA e limite por pessoa (migração 0025)

Cada chamada à IA (análise de balanços e Perguntar de Rotinas e POPs) grava em `naap_auth.ai_usage` os tokens (entrada, saída, leitura e escrita no cache) e o custo estimado em dólar pelo preço público. Em **Gestão > Consumo de IA** (`/gestao/ia`) o administrador vê o consumo do mês por pessoa, o custo, quanto foi lido do cache e o histórico de 6 meses, e ajusta:

- o **limite padrão** (milhões de tokens por pessoa, por mês; começa em 3 milhões, cerca de 5 análises médias);
- o **limite próprio** de uma pessoa (maior, menor ou zero para bloquear), ou a volta ao padrão.

O mês é o do calendário no horário de Brasília. Quem atinge o limite não envia nova análise nem pergunta até o dia 1º ou até a Gestão aumentar o limite; a análise que já estava em andamento termina. Todos os tokens contam, inclusive os lidos do cache. O custo da tela é estimativa: a fatura oficial fica no painel da Anthropic, onde também vale manter um limite de gasto do workspace.

```sql
SELECT a.display_name, u.tool, u.step, u.total_tokens, u.cost_usd, u.created_at
FROM naap_auth.ai_usage AS u JOIN naap_portfolio.account AS a USING (tenant_id, account_id)
ORDER BY u.created_at DESC LIMIT 50;
```

## 9. Perfis e permissões (migração 0029)

Em **Gestão > Perfis e permissões** (`/gestao/permissoes`) a administração liga ou desliga cada função por perfil (contador, contador-líder, diretor financeiro) e abre ajustes por pessoa (Liberar, Bloquear ou Padrão do perfil). O perfil da pessoa muda em **Pessoas e acessos > Perfil**, e o cadastro de nova pessoa já oferece "Diretor financeiro". A chave de cada cartão em **Ferramentas** continua desligando a ferramenta para todos.

**Notificações (migração 0034).** Na mesma tela, a seção **Notificações** libera cada tipo por perfil e por pessoa, e o **Catálogo de notificações** no fim da página explica o que cada uma representa, de onde vem o dado, a frequência e quem recebe por padrão. Quem não tem um tipo liberado não o vê no perfil nem recebe. Padrões iniciais: licitações (nova, alterada, prazo, contrato) só para o diretor financeiro; solicitações, rotinas e avisos da equipe para contador e líder; quem já tinha "Alertas de licitações" liberado por ajuste individual continua com as quatro de licitação. Para dar licitações a um contador: Ajustes por pessoa > Ajustar > Liberar nas notificações que ele precisa.

Atenção no primeiro deploy: contadores e líderes deixam de ver Licitações e de receber alertas de licitação, conforme a reunião de requisitos. Antes de liberar o sistema, cadastre o diretor financeiro (ou mude o perfil dele) e libere Licitações e as notificações de licitação só para os contadores que precisam.

Conferir quem tem o quê:

```sql
SELECT c.username, naap_auth.access_profile_of(c) AS perfil, naap_auth.allowed_features(c.username) AS funcoes
FROM naap_auth.credential AS c
WHERE c.enabled AND NOT c.general_admin AND c.temporary_admin_until IS NULL ORDER BY 1;

SELECT username, feature_key, enabled, updated_by, updated_at FROM naap_auth.account_feature ORDER BY 1, 2;
```

Desde a migração 0031 o diretor financeiro não usa carteira: recebe os alertas e vê no painel as licitações de todos os clientes cadastrados nas carteiras dos grupos. Não é preciso atribuir clientes a ele; para tirar os alertas, bloqueie para ele as notificações de licitação (seção Notificações) em Perfis e permissões.

Desde a migração 0036 os diretores ficam na **Diretoria**, que não é grupo: aparece no topo do Mapa de grupos e não entra nas contagens. Diretores cadastrados antes dentro de um grupo são movidos sozinhos no deploy. Ao mudar o perfil para diretor (Pessoas e acessos > Perfil e cargo) a pessoa vai para a Diretoria; ao voltar para contador ou líder, escolha o grupo de trabalho na mesma janela. A Diretoria não recebe contadores, e a administração não cadastra clientes nela (cada diretor monta a própria carteira em Minha carteira).

Desde a migração 0041 o diretor tem **Minha carteira**: adiciona ali prefeituras e entidades que quer acompanhar além dos clientes da empresa. Elas aparecem no painel dele (como "Minha carteira"), em Prazos e contratos, na Situação fiscal e nos alertas dele; outros diretores e os grupos não veem. Remover da carteira só tira o acompanhamento próprio.

**Painel do cliente (migrações 0042 e 0044).** Na carteira, o nome da prefeitura ou da entidade e o botão **Painel do cliente** abrem o painel para todos os perfis. Ele mostra as seções liberadas para a pessoa: **Situação fiscal** (CAUC, mudanças e Siconfi do município) e **Licitações e contratos** (só com Licitações liberada em Perfis e permissões). A tela junta o que o monitor gravou com uma consulta ao PNCP feita na hora; se o PNCP não responder, aparece um aviso e a lista do monitor. Cliente que ninguém acompanha com alertas de licitação ligados não entra no monitor: nesse caso o painel depende só da consulta na hora. No painel, **Desligar alertas** para os alertas de licitação e contrato só daquele cliente (a prefeitura vale para as entidades dela); o cliente continua na carteira e no painel, e a carteira marca "Alertas desligados". Para religar, use **Ligar alertas** no mesmo painel.

## 10. Organograma e presença (migração 0030)

Menu **Organograma** para diretor financeiro, líderes e administração geral (contador só com ajuste em Perfis e permissões). O cargo de cada pessoa é preenchido em **Pessoas e acessos > Perfil e cargo**; sem cargo, aparece o perfil. Online/ausente/offline vem do sinal que o navegador envia a cada minuto: quem fecha a aba fica offline em até 3 minutos, e quem sai do sistema fica offline na hora.

```sql
SELECT username, job_title, naap_auth.presence_of(c) AS presenca, last_seen_at
FROM naap_auth.credential AS c WHERE enabled AND NOT general_admin ORDER BY 1;
```

## 11. Situação fiscal dos municípios (migração 0035)

Menu **Situação fiscal** (contador, líder e diretor; a administração geral não vê, porque não é contador). Mostra, para cada município da carteira (ou de toda a empresa, para o diretor), as exigências do CAUC e as entregas no Siconfi, e avisa no sino e nos canais quando surge uma pendência, quando uma é regularizada ou quando uma comprovação vence em até 15 dias. As duas fontes são dados abertos do Tesouro Nacional, sem custo e sem certificado digital.

**Saída de rede.** O servidor precisa alcançar `www.tesourotransparente.gov.br` (CSV diário do CAUC, cerca de 2 MB) e `apidatalake.tesouro.gov.br` (Siconfi). A primeira coleta acontece 30 s depois da API subir; depois, a cada 3 horas, só baixa o CSV quando o Tesouro publica um novo (dias úteis, de manhã). Para desligar: `NAAP_FISCAL_MONITOR=0` no ambiente do contêiner.

**Conferir no servidor:**

```sql
SELECT source, searched_on, last_ok_at, last_error, last_error_at FROM naap_fiscal.fiscal_source_run;
SELECT count(*), max(searched_on) FROM naap_fiscal.cauc_status;
SELECT ibge, item, kind, searched_on FROM naap_fiscal.cauc_change ORDER BY created_at DESC LIMIT 20;
SELECT username, title, created_at FROM naap_auth.alert WHERE topic = 'fiscal' ORDER BY created_at DESC LIMIT 20;
```

A primeira carga não gera alertas (é a linha de base); os alertas começam no próximo relatório do Tesouro. Se `last_error` mostrar falha de rede, confira a saída do servidor para os dois endereços acima. A tela continua mostrando o último relatório carregado, com a data da pesquisa.

**Permissões.** Em Perfis e permissões: função **Situação fiscal** e notificação **Situação fiscal do município (CAUC)**, ligadas por padrão para os três perfis. Cada pessoa pode desligar a notificação ou escolher os canais em Meu perfil > Notificações.

**Fora desta versão (pago):** caixa postal do e-CAC, situação fiscal na Receita/PGFN e certidões pela API do Integra Contador (Serpro), que exige contrato, e-CNPJ A1 do escritório e autorização de cada município no e-CAC. A CND federal pelo site público tem captcha e não pode ser automatizada.

## 12. Central técnica e logs do administrador (migração 0038)

Ao entrar como administrador geral, a tela inicial é a **Central técnica**: rotinas e coletores (PNCP, envio de notificações, backup agendado, CAUC, Siconfi, fila de balanços) com último sucesso e último erro, entradas no sistema dos últimos 14 dias, notificações por canal, banco, backups, consumo de IA e pontos de atenção. A visão antiga de grupos e pessoas ficou em **Visão da operação**. **Logs técnicos** lista acessos, envios e ações administrativas, agrupados por dia, com busca (usuário, nome, IP, notificação, ação), período (padrão: últimos 7 dias), área ou canal e atalhos por resultado com a contagem de cada um (migração 0040). **Atividade das equipes** tem os mesmos filtros (busca, período, padrão últimos 30 dias, grupo e atalhos por assunto) e a lista de pessoas ao lado com a quantidade de ações de cada uma: clique numa pessoa para ver só o histórico dela (migração 0045).

O registro de entradas e das rotinas internas começa com esta versão: logo após o deploy os painéis mostram "sem registro" até a primeira execução (coleta PNCP em minutos, backup no próximo ciclo). Entradas ficam guardadas 90 dias.

Novo administrador (Gestão > Administradores) recebe senha provisória por padrão ("Alterar senha ao logar"); até trocar em Meu perfil, a Gestão responde 403. O botão **Acesso** redefine a senha de outro administrador; a própria continua em Meu perfil.

Comunicados do administrador só aceitam tipos de sistema (manutenção, indisponibilidade, novidade, atualização, ferramentas) e vão para todos os usuários.

```sql
SELECT job, last_ok_at, last_error, last_error_at, runs_ok, runs_failed FROM naap_auth.job_run;
SELECT occurred_at, username, area, outcome, via, client_ip FROM naap_auth.login_event ORDER BY occurred_at DESC LIMIT 30;
```

## 13. Conciliação Reinf (migração 0048)

Não muda imagem, compose nem segredos: o deploy normal aplica a migração 0048 e liga a ferramenta para contadores e líderes (Ferramentas > `conciliacao-reinf` desliga para todos; Perfis e permissões ajusta por perfil ou pessoa). Limite de envio: 20 MB por arquivo, até 20 mil linhas e 5 mil XMLs por .zip. O arquivo enviado não é guardado; só o resultado da leitura.

```sql
SELECT a.display_name, c.client_name, c.period, c.summary->'counts' AS situacao FROM naap_auth.reinf_check c JOIN naap_portfolio.account a USING (tenant_id, account_id) ORDER BY c.updated_at DESC LIMIT 20;
```
