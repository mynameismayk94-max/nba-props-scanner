# Módulo de dados — Premier League 2026/27

## Estado desta etapa

A ingestão e a auditoria estrutural foram concluídas na branch Neon isolada `staging-premier-league`. A camada analítica e o router FastAPI estão preparados nesta branch Git, mas **ainda não foram montados em `app/main.py` nem publicados**.

## Fonte e limites

- Provedor: Football API (https://footballapi.org/documentation).
- Competição: `premier-league`; temporada 2026/27.
- Chave: `FOOTBALL_API_KEY`, enviada somente no cabeçalho `X-API-Key`.
- Plano gratuito: 50 chamadas/dia e 10 chamadas/minuto.
- A ingestão é manual e opt-in; nenhuma rotina agendada foi criada.

## Armazenamento isolado

As tabelas têm prefixo `football_pl_`:
- `football_pl_matches`: partidas, placares e figuras de cada lado.
- `football_pl_table_snapshots`: snapshots da classificação.
- `football_pl_sync_runs`: resumo das sincronizações.

A camada analítica usa exclusivamente `FOOTBALL_DATABASE_URL`; não usa `DATABASE_URL` da aplicação NBA.

## API preparada

O router em `app/football_routes.py` define:

- `GET /api/football/premier-league/table`: classificação mais recente.
- `GET /api/football/premier-league/teams`: visão geral dos clubes, campanha e médias estatísticas.
- `GET /api/football/premier-league/teams/{club_id}?recent=10`: desempenho do clube e últimos jogos (limite 1–20).

A camada de consultas está em `app/football_analytics.py`. Os cálculos são feitos no PostgreSQL e incluem campanha geral, casa/fora, gols, escanteios, finalizações, faltas, cartões e xG. Métricas ausentes permanecem nulas; não são convertidas em zero.

## Ativação futura

Antes de disponibilizar as rotas, será necessário configurar `FOOTBALL_DATABASE_URL` no serviço de staging apropriado e montar o router em `app/main.py` por uma alteração separada e autorizada. Isso não foi feito nesta etapa para manter a aplicação NBA intocada.
