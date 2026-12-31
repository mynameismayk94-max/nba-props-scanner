"""Sincronização manual e isolada da Premier League 2026/27.

Requer FOOTBALL_API_KEY e FOOTBALL_DATABASE_URL no ambiente para gravar. Não é chamado pelo
startup do FastAPI, não agenda tarefas e não altera tabelas da NBA.
Cada execução faz normalmente três consultas: tabela, resultados e fixtures.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.football_data import FootballApiClient, FootballApiError

SCHEMA_PATH = ROOT / "database" / "football_premier_league_schema.sql"
BR_TIMEZONE = ZoneInfo("America/Sao_Paulo")
EXPECTED_NEON_BRANCH_ID = "br-frosty-scene-beeor7ue"


def _as_int(value):
    return int(value) if value is not None else None


def _upsert_match(cursor, match: dict) -> bool:
    match_id = match.get("match_id")
    if not match_id:
        return False

    figures = match.get("club_figures") or {}
    home_figures = figures.get("home")
    away_figures = figures.get("away")
    cursor.execute(
        """
        INSERT INTO football_pl_matches (
            match_id, season_start_year, kickoff_utc, match_status,
            home_club_id, home_club_name, away_club_id, away_club_name,
            home_goals, away_goals, stats_status, home_figures, away_figures,
            raw_payload, updated_at
        ) VALUES (
            %(match_id)s, %(season_start_year)s, %(kickoff_utc)s, %(match_status)s,
            %(home_club_id)s, %(home_club_name)s, %(away_club_id)s, %(away_club_name)s,
            %(home_goals)s, %(away_goals)s, %(stats_status)s, %(home_figures)s,
            %(away_figures)s, %(raw_payload)s, NOW()
        )
        ON CONFLICT (match_id) DO UPDATE SET
            season_start_year = COALESCE(EXCLUDED.season_start_year, football_pl_matches.season_start_year),
            kickoff_utc = COALESCE(EXCLUDED.kickoff_utc, football_pl_matches.kickoff_utc),
            match_status = EXCLUDED.match_status,
            home_club_id = COALESCE(EXCLUDED.home_club_id, football_pl_matches.home_club_id),
            home_club_name = COALESCE(EXCLUDED.home_club_name, football_pl_matches.home_club_name),
            away_club_id = COALESCE(EXCLUDED.away_club_id, football_pl_matches.away_club_id),
            away_club_name = COALESCE(EXCLUDED.away_club_name, football_pl_matches.away_club_name),
            home_goals = COALESCE(EXCLUDED.home_goals, football_pl_matches.home_goals),
            away_goals = COALESCE(EXCLUDED.away_goals, football_pl_matches.away_goals),
            stats_status = COALESCE(EXCLUDED.stats_status, football_pl_matches.stats_status),
            home_figures = COALESCE(EXCLUDED.home_figures, football_pl_matches.home_figures),
            away_figures = COALESCE(EXCLUDED.away_figures, football_pl_matches.away_figures),
            raw_payload = football_pl_matches.raw_payload || EXCLUDED.raw_payload,
            updated_at = NOW()
        """,
        {
            "match_id": match_id,
            "season_start_year": _as_int(match.get("season_start_year")),
            "kickoff_utc": match.get("kickoff_utc"),
            "match_status": match.get("match_status") or "unknown",
            "home_club_id": match.get("home_club_id"),
            "home_club_name": match.get("home_club_name"),
            "away_club_id": match.get("away_club_id"),
            "away_club_name": match.get("away_club_name"),
            "home_goals": _as_int(match.get("home_goals")),
            "away_goals": _as_int(match.get("away_goals")),
            "stats_status": match.get("stats_status"),
            "home_figures": Jsonb(home_figures) if isinstance(home_figures, dict) else None,
            "away_figures": Jsonb(away_figures) if isinstance(away_figures, dict) else None,
            "raw_payload": Jsonb(match),
        },
    )
    return True


def _upsert_table(cursor, rows: list[dict], snapshot_date) -> int:
    saved = 0
    for row in rows:
        club_id = row.get("club_id")
        club_name = row.get("club_name")
        if not club_id or not club_name:
            continue
        cursor.execute(
            """
            INSERT INTO football_pl_table_snapshots (
                snapshot_date, club_id, club_name, position, played, won,
                drawn, lost, goals_for, goals_against, goal_difference,
                points, form, raw_payload
            ) VALUES (
                %(snapshot_date)s, %(club_id)s, %(club_name)s, %(position)s,
                %(played)s, %(won)s, %(drawn)s, %(lost)s, %(goals_for)s,
                %(goals_against)s, %(goal_difference)s, %(points)s, %(form)s,
                %(raw_payload)s
            )
            ON CONFLICT (snapshot_date, club_id) DO UPDATE SET
                club_name = EXCLUDED.club_name,
                position = EXCLUDED.position,
                played = EXCLUDED.played,
                won = EXCLUDED.won,
                drawn = EXCLUDED.drawn,
                lost = EXCLUDED.lost,
                goals_for = EXCLUDED.goals_for,
                goals_against = EXCLUDED.goals_against,
                goal_difference = EXCLUDED.goal_difference,
                points = EXCLUDED.points,
                form = EXCLUDED.form,
                raw_payload = EXCLUDED.raw_payload,
                captured_at = NOW()
            """,
            {
                "snapshot_date": snapshot_date,
                "club_id": club_id,
                "club_name": club_name,
                "position": _as_int(row.get("position")),
                "played": _as_int(row.get("played")),
                "won": _as_int(row.get("won")),
                "drawn": _as_int(row.get("drawn")),
                "lost": _as_int(row.get("lost")),
                "goals_for": _as_int(row.get("goals_for")),
                "goals_against": _as_int(row.get("goals_against")),
                "goal_difference": _as_int(row.get("goal_difference")),
                "points": _as_int(row.get("points")),
                "form": row.get("form"),
                "raw_payload": Jsonb(row),
            },
        )
        saved += 1
    return saved


def sync(dry_run: bool = False) -> dict:
    database_url = os.getenv("FOOTBALL_DATABASE_URL", "").strip()
    if not dry_run and not database_url:
        raise RuntimeError("FOOTBALL_DATABASE_URL não configurada; DATABASE_URL genérica não é aceita.")
    client = FootballApiClient()
    table = client.get_table()
    results = client.get_results()
    fixtures = client.get_fixtures()

    table_valid = sum(1 for row in table if row.get("club_id") and row.get("club_name"))
    results_with_id = sum(1 for match in results if match.get("match_id"))
    fixtures_with_id = sum(1 for match in fixtures if match.get("match_id"))
    results_with_figures = sum(
        1 for match in results
        if isinstance((match.get("club_figures") or {}).get("home"), dict)
        and isinstance((match.get("club_figures") or {}).get("away"), dict)
    )
    summary = {
        "season": "2026/27",
        "table_rows": len(table),
        "table_rows_with_required_ids": table_valid,
        "results": len(results),
        "results_with_match_id": results_with_id,
        "results_with_home_away_figures": results_with_figures,
        "fixtures": len(fixtures),
        "fixtures_with_match_id": fixtures_with_id,
        "api_calls": client.request_count,
        "dry_run": dry_run,
    }
    if dry_run:
        summary["structure_valid"] = (
            bool(table) and table_valid == len(table)
            and bool(results) and results_with_id == len(results)
            and bool(fixtures) and fixtures_with_id == len(fixtures)
        )
        return summary

    snapshot_date = datetime.now(BR_TIMEZONE).date()
    with psycopg.connect(database_url, connect_timeout=10) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SHOW neon.branch_id")
            actual_branch_id = cursor.fetchone()[0]
            if actual_branch_id != EXPECTED_NEON_BRANCH_ID:
                raise RuntimeError(
                    "Banco de destino recusado: a sincronização só pode gravar "
                    f"na branch Neon {EXPECTED_NEON_BRANCH_ID}; branch detectada: {actual_branch_id}."
                )
            schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
            for statement in schema_sql.split(";"):
                if statement.strip():
                    cursor.execute(statement)
            for match in results:
                _upsert_match(cursor, match)
            for match in fixtures:
                _upsert_match(cursor, match)
            _upsert_table(cursor, table, snapshot_date)
            cursor.execute(
                """
                INSERT INTO football_pl_sync_runs (
                    finished_at, status, api_calls, results_received,
                    fixtures_received, table_rows_received
                ) VALUES (NOW(), 'success', %s, %s, %s, %s)
                """,
                (client.request_count, len(results), len(fixtures), len(table)),
            )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Sincroniza dados da Premier League 2026/27.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Consulta a API e mostra contagens, sem conectar ou gravar no banco.",
    )
    args = parser.parse_args()
    try:
        result = sync(dry_run=args.dry_run)
    except (FootballApiError, RuntimeError, psycopg.Error) as exc:
        print(f"SYNC_ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
