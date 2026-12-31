"""Consultas analíticas read-only para a Premier League 2026/27.

Este módulo usa exclusivamente FOOTBALL_DATABASE_URL e tabelas football_pl_*.
Não importa nem depende do DATABASE_URL principal da aplicação.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row


FINISHED_TEAM_MATCHES_SQL = """
WITH finished AS (
    SELECT *
    FROM football_pl_matches
    WHERE match_status = 'finished'
      AND home_goals IS NOT NULL
      AND away_goals IS NOT NULL
),
team_matches AS (
    SELECT
        home_club_id AS club_id,
        home_club_name AS club_name,
        away_club_name AS opponent_name,
        kickoff_utc,
        TRUE AS is_home,
        home_goals AS goals_for,
        away_goals AS goals_against,
        CASE
            WHEN home_goals > away_goals THEN 'W'
            WHEN home_goals = away_goals THEN 'D'
            ELSE 'L'
        END AS result,
        NULLIF(home_figures->>'corners', '')::numeric AS corners,
        NULLIF(home_figures->>'shots', '')::numeric AS shots,
        NULLIF(home_figures->>'shots_on_target', '')::numeric AS shots_on_target,
        NULLIF(home_figures->>'fouls', '')::numeric AS fouls,
        NULLIF(home_figures->>'yellow_cards', '')::numeric AS yellow_cards,
        NULLIF(home_figures->>'red_cards', '')::numeric AS red_cards,
        NULLIF(home_figures->>'xg', '')::numeric AS xg
    FROM finished
    UNION ALL
    SELECT
        away_club_id,
        away_club_name,
        home_club_name,
        kickoff_utc,
        FALSE,
        away_goals,
        home_goals,
        CASE
            WHEN away_goals > home_goals THEN 'W'
            WHEN away_goals = home_goals THEN 'D'
            ELSE 'L'
        END,
        NULLIF(away_figures->>'corners', '')::numeric,
        NULLIF(away_figures->>'shots', '')::numeric,
        NULLIF(away_figures->>'shots_on_target', '')::numeric,
        NULLIF(away_figures->>'fouls', '')::numeric,
        NULLIF(away_figures->>'yellow_cards', '')::numeric,
        NULLIF(away_figures->>'red_cards', '')::numeric,
        NULLIF(away_figures->>'xg', '')::numeric
    FROM finished
),
aggregated AS (
    SELECT
        club_id,
        MAX(club_name) AS club_name,
        COUNT(*) AS played,
        COUNT(*) FILTER (WHERE result = 'W') AS won,
        COUNT(*) FILTER (WHERE result = 'D') AS drawn,
        COUNT(*) FILTER (WHERE result = 'L') AS lost,
        SUM(goals_for) AS goals_for,
        SUM(goals_against) AS goals_against,
        SUM(goals_for - goals_against) AS goal_difference,
        SUM((result = 'W')::int * 3 + (result = 'D')::int) AS points,
        COUNT(*) FILTER (WHERE is_home) AS home_played,
        COUNT(*) FILTER (WHERE NOT is_home) AS away_played,
        COUNT(*) FILTER (WHERE is_home AND result = 'W') AS home_won,
        COUNT(*) FILTER (WHERE is_home AND result = 'D') AS home_drawn,
        COUNT(*) FILTER (WHERE is_home AND result = 'L') AS home_lost,
        COUNT(*) FILTER (WHERE NOT is_home AND result = 'W') AS away_won,
        COUNT(*) FILTER (WHERE NOT is_home AND result = 'D') AS away_drawn,
        COUNT(*) FILTER (WHERE NOT is_home AND result = 'L') AS away_lost,
        ROUND(AVG(corners), 2) AS corners_avg,
        ROUND(AVG(shots), 2) AS shots_avg,
        ROUND(AVG(shots_on_target), 2) AS shots_on_target_avg,
        ROUND(AVG(fouls), 2) AS fouls_avg,
        ROUND(AVG(yellow_cards), 2) AS yellow_cards_avg,
        ROUND(AVG(red_cards), 2) AS red_cards_avg,
        ROUND(AVG(xg), 2) AS xg_avg,
        ROUND(AVG(goals_for) FILTER (WHERE is_home), 2) AS home_goals_for_avg,
        ROUND(AVG(goals_for) FILTER (WHERE NOT is_home), 2) AS away_goals_for_avg,
        ROUND(AVG(goals_against) FILTER (WHERE is_home), 2) AS home_goals_against_avg,
        ROUND(AVG(goals_against) FILTER (WHERE NOT is_home), 2) AS away_goals_against_avg,
        ROUND(AVG(corners) FILTER (WHERE is_home), 2) AS home_corners_avg,
        ROUND(AVG(corners) FILTER (WHERE NOT is_home), 2) AS away_corners_avg,
        ROUND(AVG(shots) FILTER (WHERE is_home), 2) AS home_shots_avg,
        ROUND(AVG(shots) FILTER (WHERE NOT is_home), 2) AS away_shots_avg,
        ROUND(AVG(shots_on_target) FILTER (WHERE is_home), 2) AS home_shots_on_target_avg,
        ROUND(AVG(shots_on_target) FILTER (WHERE NOT is_home), 2) AS away_shots_on_target_avg,
        ROUND(AVG(fouls) FILTER (WHERE is_home), 2) AS home_fouls_avg,
        ROUND(AVG(fouls) FILTER (WHERE NOT is_home), 2) AS away_fouls_avg,
        ROUND(AVG(yellow_cards) FILTER (WHERE is_home), 2) AS home_yellow_cards_avg,
        ROUND(AVG(yellow_cards) FILTER (WHERE NOT is_home), 2) AS away_yellow_cards_avg,
        ROUND(AVG(red_cards) FILTER (WHERE is_home), 2) AS home_red_cards_avg,
        ROUND(AVG(red_cards) FILTER (WHERE NOT is_home), 2) AS away_red_cards_avg,
        ROUND(AVG(xg) FILTER (WHERE is_home), 2) AS home_xg_avg,
        ROUND(AVG(xg) FILTER (WHERE NOT is_home), 2) AS away_xg_avg,
        MAX(kickoff_utc) AS last_match_at
    FROM team_matches
    GROUP BY club_id
)
"""


def _database_url() -> str:
    value = os.getenv("FOOTBALL_DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("FOOTBALL_DATABASE_URL não configurada.")
    return value


def _json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    try:
        with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                rows = cursor.fetchall()
    except psycopg.Error:
        raise RuntimeError("Banco isolado da Premier League indisponível no momento.") from None
    return [_json_value(dict(row)) for row in rows]


def get_latest_table() -> dict:
    rows = _fetch_all(
        """
        WITH latest AS (
            SELECT MAX(snapshot_date) AS snapshot_date
            FROM football_pl_table_snapshots
        )
        SELECT t.snapshot_date, t.club_id, t.club_name, t.position,
               t.played, t.won, t.drawn, t.lost, t.goals_for,
               t.goals_against, t.goal_difference, t.points, t.form
        FROM football_pl_table_snapshots t
        JOIN latest l ON l.snapshot_date = t.snapshot_date
        ORDER BY t.position NULLS LAST, t.club_name
        """
    )
    return {
        "competition": "Premier League",
        "season": "2026/27",
        "snapshot_date": rows[0]["snapshot_date"] if rows else None,
        "teams": rows,
    }


def get_team_overview() -> list[dict]:
    return _fetch_all(
        FINISHED_TEAM_MATCHES_SQL
        + """
        SELECT a.*, t.position AS table_position, t.form AS table_form
        FROM aggregated a
        LEFT JOIN LATERAL (
            SELECT position, form
            FROM football_pl_table_snapshots
            WHERE club_id = a.club_id
            ORDER BY snapshot_date DESC
            LIMIT 1
        ) t ON TRUE
        ORDER BY t.position NULLS LAST, a.points DESC, a.goal_difference DESC, a.club_name
        """
    )


def get_team_detail(club_id: str, recent_limit: int = 10) -> dict | None:
    summaries = _fetch_all(
        FINISHED_TEAM_MATCHES_SQL
        + """
        SELECT a.*, t.position AS table_position, t.form AS table_form
        FROM aggregated a
        LEFT JOIN LATERAL (
            SELECT position, form
            FROM football_pl_table_snapshots
            WHERE club_id = a.club_id
            ORDER BY snapshot_date DESC
            LIMIT 1
        ) t ON TRUE
        WHERE a.club_id = %s
        """,
        (club_id,),
    )
    if not summaries:
        return None

    recent = _fetch_all(
        """
        SELECT match_id, kickoff_utc, match_status,
               home_club_id, home_club_name, away_club_id, away_club_name,
               home_goals, away_goals,
               home_figures, away_figures,
               CASE
                   WHEN home_club_id = %s AND home_goals > away_goals THEN 'W'
                   WHEN away_club_id = %s AND away_goals > home_goals THEN 'W'
                   WHEN home_goals = away_goals THEN 'D'
                   ELSE 'L'
               END AS team_result,
               CASE WHEN home_club_id = %s THEN 'home' ELSE 'away' END AS venue
        FROM football_pl_matches
        WHERE match_status = 'finished'
          AND (home_club_id = %s OR away_club_id = %s)
        ORDER BY kickoff_utc DESC
        LIMIT %s
        """,
        (club_id, club_id, club_id, club_id, club_id, recent_limit),
    )
    return {
        "team": summaries[0],
        "recent_matches": recent,
        "recent_matches_limit": recent_limit,
    }
