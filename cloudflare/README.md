# Camada de entrada Cloudflare — NBA Props Analytics

## Objetivo

Entregar uma tela de espera estática na borda quando o usuário abre a aplicação em `/`, sem aguardar o Render acordar. O Worker consulta `/health` no serviço atual e, quando estiver pronto, libera a requisição original para o mesmo backend.

## Arquitetura

- Domínio público: `nbapropsanalytics.com.br`
- Origem atual: `https://nba-props-scanner.onrender.com`
- Apenas a navegação HTML de `/` recebe a tela de espera.
- `/__npa_wake` é atendido pelo Worker e consulta a rota `/health` da origem.
- APIs, arquivos estáticos, autenticação, cobrança, sitemap e páginas públicas continuam sendo encaminhados à aplicação atual.
- O cookie temporário `npa_origin_ready` dura 10 segundos e só sinaliza que o health check acabou de responder; o cookie de sessão `nba_session` continua sendo gerenciado pelo FastAPI.

## Teste antes de ativar o domínio

1. Criar o Worker no Cloudflare usando `worker.js` e publicar em um endereço `workers.dev`.
2. Confirmar que o Worker consegue consultar a origem Render.
3. Testar com a origem acordada e após período de inatividade, verificando que a tela aparece imediatamente e permanece até `/health` responder.
4. Testar login, recuperação de senha, retorno de links de e-mail, Pesquisa, Auditoria, Contexto NBA e checkout em ambiente de teste.

## Ativação no domínio

A configuração `wrangler.toml` inclui rotas para o domínio raiz e www, mas elas só devem ser ativadas depois de:
- adicionar a zona ao Cloudflare;
- importar e conferir TODOS os registros DNS atuais, incluindo MX, TXT, SPF, DKIM, DMARC, Brevo/MailMoose e Asaas;
- confirmar que o site e os e-mails continuam apontando corretamente;
- trocar os nameservers no Registro.br para os nameservers atribuídos pelo Cloudflare;
- confirmar que os registros web do domínio estão com proxy ativo.

**Não trocar nameservers nem ativar as rotas antes da conferência dos registros DNS.** A alteração de nameservers é uma mudança de infraestrutura de domínio e pode interromper e-mail se os registros não forem copiados corretamente.

## Limitações conhecidas

- O Worker precisa estar vinculado ao domínio via rota Cloudflare; publicar apenas em `workers.dev` não intercepta o domínio principal.
- A primeira chamada ao `/__npa_wake` pode permanecer pendente enquanto o Render inicializa. A tela estática continua visível no navegador.
- As páginas SEO fora de `/` continuam sendo servidas pela aplicação de origem; não são substituídas pela tela de espera.
- Este Worker não altera autenticação, banco de dados, trial, pagamentos ou dados de clientes.
