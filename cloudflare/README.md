# Camada de entrada Cloudflare — NBA Props Analytics

## Objetivo

Entregar uma tela de espera estática na borda quando alguém abre a página inicial enquanto o Render está acordando. Quando a origem responder em `/health`, o navegador recarrega e abre a aplicação normal.

## Arquitetura

- Domínio público: `nbapropsanalytics.com.br` e `www.nbapropsanalytics.com.br`.
- Origem: `https://nba-props-scanner.onrender.com`.
- O Worker trata todas as navegações HTML GET, incluindo a página inicial e as páginas públicas de conteúdo.
- Se `/health` responder em até 1,5 segundo, o Worker encaminha a página diretamente; caso contrário, exibe a tela de espera.
- A tela consulta `/__npa_wake` até a origem responder.
- APIs, autenticação, cobrança, arquivos estáticos, sitemap e demais páginas continuam sendo encaminhados à aplicação atual.
- O cookie temporário `npa_origin_ready` dura 10 segundos. O cookie de sessão `nba_session` continua sob controle do FastAPI.
- O Worker não altera autenticação, banco de dados, pagamentos ou dados de clientes.

## Configuração de rotas

O arquivo `wrangler.toml` declara explicitamente as duas rotas de produção:

- `nbapropsanalytics.com.br/*`
- `www.nbapropsanalytics.com.br/*`

O arquivo é a fonte de verdade da configuração de deploy. **Atenção:** executar o workflow de publicação aplica o código do Worker e essas rotas à zona Cloudflare. O Wrangler pode criar, atualizar ou remover associações de rotas para corresponder ao arquivo; alterações feitas somente pelo painel podem ser sobrescritas no próximo deploy.

## Publicação automatizada pelo GitHub Actions

O workflow `.github/workflows/deploy-cloudflare-worker.yml` usa `workflow_dispatch`: ele só começa quando alguém o executa manualmente em Actions. Merge do PR, push ou deploy do Render não iniciam essa publicação.

Antes de executar:
1. Revisar e aprovar as alterações deste PR.
2. Criar um API Token da Cloudflare com acesso de edição ao Worker existente e permissão `Workers Routes Write` limitada à zona `nbapropsanalytics.com.br`.
3. Como as rotas usam `zone_name`, o Wrangler também exige escopo de conta para localizar a zona. A documentação oficial explica essa exigência. Se for adotado `zone_id` no lugar, esse requisito de localização por nome deixa de se aplicar.
4. No GitHub, abrir **Settings → Secrets and variables → Actions → New repository secret** e cadastrar:
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`
5. Nunca colocar o token no código, em comentários, issues ou nesta documentação. Não enviar o token pelo chat.
6. Somente após autorização explícita do responsável, abrir **Actions → Deploy Cloudflare Worker → Run workflow**.

O workflow executa os testes automatizados com Node.js antes de instalar o Wrangler e publicar. Se os testes falharem ou os secrets estiverem ausentes, o deploy é interrompido.

## Validação e segurança

- A suíte local de Worker cobre origem pronta, origem indisponível, endpoint de despertar e encaminhamento de rotas não tratadas.
- Os testes automatizados não comprovam que as rotas estão corretamente associadas na zona Cloudflare nem substituem a validação real dos dois hostnames.
- Após uma publicação autorizada, validar primeiro a página pública nos dois endereços e depois os fluxos críticos com uma conta existente.
- Não executar testes de cadastro, redefinição de senha, checkout ou pagamentos reais sem autorização.
- Até a autorização explícita, o workflow permanece manual e não deve ser executado.

## Limitações conhecidas

- Publicar somente em `workers.dev` não intercepta os domínios públicos.
- O limite de 1,5 segundo evita atrasar a navegação quando o Render já está acordado; se a origem estiver iniciando, a tela de espera aparece.
- As páginas SEO também recebem a tela de espera quando o Render está acordando; APIs e arquivos estáticos continuam sendo encaminhados diretamente.
- Se a origem não responder, a tela continua aguardando; falhas de proxy em outras rotas retornam uma mensagem genérica de indisponibilidade.
