# Acesso de clientes — NBA Props Analytics

Esta camada é independente das rotinas de Scanner, Contexto NBA e Auditoria. Usuários e sessões ficam nas tabelas `app_users`, `app_user_sessions` e `app_user_tokens`; nenhuma tabela de dados NBA é copiada por cliente.

## Variáveis de ambiente

Configurar primeiro no serviço de **staging**:

| Variável | Finalidade |
|---|---|
| `CUSTOMER_AUTH_REQUIRED` | Exige sessão válida nas APIs e libera a tela de login. Padrão: `false`. |
| `CUSTOMER_REGISTRATION_ENABLED` | Abre o cadastro público. Padrão: `false`. |
| `APP_BASE_URL` | URL pública do serviço que receberá os links de confirmação e recuperação. |
| `SMTP_HOST` | Servidor SMTP. |
| `SMTP_PORT` | Porta SMTP. Padrão: `587`. |
| `SMTP_USERNAME` | Usuário SMTP. |
| `SMTP_PASSWORD` | Senha SMTP. |
| `SMTP_FROM` | Endereço remetente autorizado pelo provedor. |
| `SMTP_STARTTLS` | Usa STARTTLS. Padrão: `true`. |
| `SMTP_USE_SSL` | Usa SMTP sobre SSL direto. Padrão: `false`. |
| `AUTH_COOKIE_SECURE` | Exige HTTPS para o cookie. Padrão: `true`; manter assim no Render. |
| `CORS_ORIGINS` | Origens autorizadas, separadas por vírgula, caso use domínio próprio. |

`DATABASE_URL` e `ADMIN_API_KEY` continuam sendo as configurações já existentes. A chave administrativa permanece separada das contas de clientes.

## Ordem segura de ativação no staging

1. Configurar SMTP, remetente validado e `APP_BASE_URL` apontando para o domínio de staging.
2. Manter `CUSTOMER_AUTH_REQUIRED=false` e `CUSTOMER_REGISTRATION_ENABLED=false`; validar inicialização e rotas sem bloquear a aplicação atual.
3. Habilitar `CUSTOMER_REGISTRATION_ENABLED=true` e testar cadastro, recebimento do e-mail e confirmação do link.
4. Testar login, sessão, logout, recuperação de senha, expiração e uso único dos links.
5. Habilitar `CUSTOMER_AUTH_REQUIRED=true` e verificar que chamadas sem sessão recebem 401, enquanto uma conta autenticada consegue consultar os módulos.
6. Confirmar que rotinas internas continuam funcionando somente com `X-Admin-Key`.
7. Repetir testes mobile e desktop e comparar tempo de resposta do Scanner antes de qualquer promoção.

Não habilitar cadastro sem SMTP funcional. Não habilitar autenticação obrigatória em produção antes da validação completa no staging.

## Segurança e limites atuais

- Senhas são armazenadas com PBKDF2-HMAC-SHA256 e salt individual.
- O cookie de sessão é `HttpOnly`, `SameSite=Lax`, `Secure` por padrão e tem duração de 7 dias.
- O banco guarda somente o hash SHA-256 do token de sessão e dos links de uso único.
- Links de confirmação expiram em 24 horas; links de redefinição expiram em 1 hora.
- A redefinição de senha revoga as sessões ativas do usuário.
- As APIs de aplicação exigem sessão quando `CUSTOMER_AUTH_REQUIRED=true`; chamadas administrativas continuam separadas por `X-Admin-Key`.
- O limitador de tentativas é local ao processo. Antes de escala horizontal/múltiplas instâncias, migrar esse controle para armazenamento compartilhado.
- Ainda não há integração com cobrança/assinatura, gestão de plano, bloqueio automático por inadimplência nem fluxo administrativo completo de criação/desativação de clientes.
