# Módulo de dados — Premier League 2026/27

## Estado desta etapa

Fundação isolada em branch própria. Não está ligada ao FastAPI principal, não altera o frontend, não cria rotas públicas e não é executada no startup.

## Fonte e limites

- Provedor: Football API (https://footballapi.org/documentation).
- Competição: `premier-league`.
- Temporada gratuita: 2026/27 (ano inicial 2026).
- Chave: variável de ambiente `FOOTBALL_API_KEY`.
- Autenticação: cabeçalho `X-API-Key`; nunca enviar a chave na URL.
- Plano gratuito: 50 chamadas/dia e 10 chamadas/minuto.
- O endpoint `/v1/results` filtrado entre `2026-07-01` e `2027-06-30` inclui `club_figures.home/away` com xG, finalizações, finalizações no alvo, escanteios, faltas, cartões e posse.
- O endpoint de classificação é `/v1/competitions/premier-league/seasons/2026/table`.
- Próximos jogos: `/v1/fixtures?competition=premier-league&per_page=1000`.

## Consumo previsto

Uma execução normal faz três chamadas (classificação, resultados, fixtures), com paginação por cursor ou número de página limitada a cinco páginas por lista. A execução é manual e opt-in; nenhuma rotina agendada foi criada.

## Armazenamento isolado

O SQL cria somente:
- `football_pl_matches`: partidas, placares, status e figuras de cada lado.
- `football_pl_table_snapshots`: snapshots diários da classificação.
- `football_pl_sync_runs`: resumo de cada sincronização.

Todas as tabelas têm prefixo `football_pl_`. Nenhuma tabela NBA é lida, alterada ou apagada.

## Configuração

No ambiente de execução isolado, configurar:
- `FOOTBALL_API_KEY`: chave pessoal do Football API.
- `DATABASE_URL`: conexão PostgreSQL destinada ao ambiente de teste, não produção.

Não adicionar a chave ao GitHub, código, logs ou mensagens.

## Execução segura

Somente depois de configurar variáveis no ambiente de teste:

```bash
python scripts/sync_premier_league.py --dry-run
python scripts/sync_premier_league.py
```

O `--dry-run` consulta a API e mostra apenas contagens, sem gravar no banco. A execução sem `--dry-run` cria as tabelas isoladas e faz upsert dos dados.

## Fora do escopo

- Nenhuma alteração em `app/main.py`.
- Nenhuma integração no startup do site.
- Nenhuma mudança em Render, Neon, variáveis de ambiente ou produção.
- Nenhum agendamento automático.
- Nenhum dado de outras ligas.
