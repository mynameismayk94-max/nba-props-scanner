# Camada de entrada Cloudflare — NBA Props Analytics

## Objetivo

Entregar uma tela de espera estática na borda quando o usuário abre a aplicação em `/`, sem aguardar o Render acordar. O Worker consulta `/health` na origem e, quando estiver pronta, libera a navegação para o mesmo backend.

## Arquitetura

- Domínio público: `nbapropsanalytics.com.br`
- Origem atual: `https://nba-props-scanner.onrender.com`
- Apenas a navegação HTML GET de `/` recebe tratamento especial.
- Na primeira visita sem cookie temporário, o Worker testa `/health` por até 1,5 segundo: se o Render já estiver pronto, entrega a página diretamente; se estiver lento/indisponível, mostra a tela de espera.
- `/__npa_wake` é atendido pelo Worker e consulta `/health` na origem.
- APIs, arquivos estáticos, autenticação, cobrança, sitemap e páginas públicas continuam sendo encaminhados à aplicação atual.
- O cookie temporário `npa_origin_ready` dura 10 segundos; o cookie de sessão `nba_session` continua sendo gerenciado pelo FastAPI.
- O Worker não altera autenticação, banco de dados, trial, pagamentos ou dados de clientes.

## Validação isolada (antes de atualizar o Worker de produção)

O Worker atualmente associado às rotas do domínio não deve ser atualizado durante o teste, porque uma nova publicação nele também altera o comportamento de produção.

Para validar sem tocar no domínio:
1. Criar um segundo Worker com o nome `nba-props-analytics-edge-test`.
2. Publicar nele o conteúdo de `worker.js`.
3. Não adicionar nenhuma rota de domínio a esse Worker de teste.
4. Testar somente o endereço `workers.dev` desse Worker isolado.
5. Manter o Worker original `nba-props-analytics-edge` e suas rotas exatamente como estão.

O arquivo `wrangler.test.toml` contém essa identidade isolada para um deploy via Wrangler, sem rotas. A validação pelo painel pode usar o mesmo nome e o mesmo código. A suíte automatizada cobre o caminho de origem pronta, origem indisponível, endpoint de despertar e encaminhamento de rotas públicas.

## Etapa 1 — publicar sem tocar no domínio

O arquivo `wrangler.toml` mantém `workers_dev = true` e NÃO declara rotas de domínio. Isso é intencional: o primeiro deploy deve ficar restrito ao endereço `workers.dev`.

1. No Cloudflare, abra **Workers & Pages** e crie um Worker chamado `nba-props-analytics-edge`.
2. Use o conteúdo de `worker.js` como código do Worker e publique.
3. Abra o endereço `workers.dev` gerado.
4. Confirme que aparece a tela NBA Props Analytics e que o texto muda para abertura da plataforma quando o endpoint `/__npa_wake` recebe resposta saudável da origem.
5. Teste somente navegação pública GET nessa etapa. **Não teste cadastro, redefinição de senha, login, checkout, pagamentos ou qualquer ação que grave dados**, pois o Worker encaminha essas chamadas à produção do Render.

## Etapa 2 — validação antes da rota de produção

Antes de vincular o Worker ao domínio, confirmar:
- a zona `nbapropsanalytics.com.br` está Active;
- os registros DNS de e-mail (MX, TXT, SPF, DKIM, DMARC, MailMoose, Brevo e Asaas) continuam DNS only e corretos;
- os registros web do domínio raiz e www estão proxied;
- o site e o fluxo de e-mail continuam funcionando;
- o Worker em `workers.dev` passou nos testes públicos.

## Etapa 3 — ativar as rotas do domínio

Somente depois da validação acima, adicionar no painel do Worker as duas rotas:
- `nbapropsanalytics.com.br/*`
- `www.nbapropsanalytics.com.br/*`

Depois da ativação, testar imediatamente o domínio principal, login com uma conta existente, Pesquisa, Auditoria, Contexto NBA, recuperação de senha e navegação de retorno dos e-mails. Não iniciar pagamentos reais nem criar novas contas de teste sem autorização.

## Limitações conhecidas

- Publicar apenas em `workers.dev` não intercepta o domínio principal.
- Na primeira visita sem cookie, o teste de saúde tem limite de 1,5 segundo para não segurar a navegação; se exceder esse tempo, a tela estática aparece e o navegador continua consultando `/__npa_wake`.
- A tela de espera não deve aparecer quando `/health` responde dentro desse limite. Se a inicialização do Render levar mais de 1,5 segundo, ela aparece enquanto o serviço acorda.
- As páginas SEO fora de `/` continuam sendo servidas pela origem; não recebem a tela de espera.
- Se a origem não responder, a tela continua aguardando; erros de proxy em outras rotas retornam uma mensagem genérica de indisponibilidade.
