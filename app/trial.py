"""Seven-day trial eligibility and lifecycle, isolated from paid billing."""
from __future__ import annotations

from datetime import datetime, timezone
from math import ceil


def initialize_trial_tables(connection) -> None:
    """Create trial-owned state without modifying billing or entitlement records."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_user_trials (
                user_id BIGINT PRIMARY KEY
                    REFERENCES app_users(id) ON DELETE CASCADE,
                eligible_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                started_at TIMESTAMPTZ,
                expires_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                CONSTRAINT ck_app_user_trials_dates CHECK (
                    (started_at IS NULL AND expires_at IS NULL)
                    OR (started_at IS NOT NULL AND expires_at IS NOT NULL)
                )
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_user_trials_active
            ON app_user_trials (user_id, expires_at)
            """
        )


def grant_trial_eligibility(connection, user_id: int) -> None:
    """Grant eligibility only at the moment a genuinely new account is created."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO app_user_trials (user_id)
            VALUES (%s)
            ON CONFLICT (user_id) DO NOTHING
            """,
            (int(user_id),),
        )


def start_trial_for_user(connection, user_id: int) -> None:
    """Start once, on the first successful login after email verification."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_user_trials
            SET started_at = NOW(),
                expires_at = NOW() + INTERVAL '7 days'
            WHERE user_id = %s
              AND started_at IS NULL
              AND expires_at IS NULL
            """,
            (int(user_id),),
        )


def get_trial_status(connection, user_id: int) -> dict:
    """Return eligibility and countdown without exposing personal information."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                started_at,
                expires_at,
                (started_at IS NOT NULL AND expires_at > NOW()) AS active,
                (started_at IS NOT NULL AND expires_at <= NOW()) AS expired,
                CASE
                    WHEN started_at IS NOT NULL AND expires_at > NOW()
                    THEN GREATEST(
                        CEIL(EXTRACT(EPOCH FROM (expires_at - NOW())) / 86400),
                        0
                    )::INTEGER
                    ELSE 0
                END AS days_remaining
            FROM app_user_trials
            WHERE user_id = %s
            """,
            (int(user_id),),
        )
        row = cursor.fetchone()
    if not row:
        return {
            "eligible": False, "active": False, "expired": False,
            "started_at": None, "expires_at": None, "days_remaining": 0,
        }
    return {
        "eligible": True,
        "active": bool(row[2]),
        "expired": bool(row[3]),
        "started_at": row[0].isoformat() if row[0] else None,
        "expires_at": row[1].isoformat() if row[1] else None,
        "days_remaining": int(row[4] or 0),
    }
