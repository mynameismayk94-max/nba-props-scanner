"""GA4 Measurement Protocol purchase outbox for confirmed Asaas payments.

Only pseudonymous GA client/session identifiers and billing facts are sent.
No email, CPF, phone number, or customer profile data is included.
"""
from __future__ import annotations

import logging
import os
from decimal import Decimal, InvalidOperation
from typing import Any

import requests

logger = logging.getLogger(__name__)
GA4_COLLECT_URL = "https://www.google-analytics.com/mp/collect"


def enqueue_purchase_event(
    cursor,
    *,
    payment_id: str,
    user_id: int,
    amount: Any,
    client_id: str | None,
    session_id: str | None,
    is_first_payment: bool,
) -> bool:
    """Persist one purchase per Asaas charge; delivery happens after commit."""
    if not payment_id:
        return False
    try:
        value = Decimal(str(amount))
        if not value.is_finite() or value <= 0:
            return False
    except (InvalidOperation, TypeError, ValueError):
        return False

    # A missing browser identifier must not silently become PII. Such a payment
    # remains recorded by billing, but is not sent to GA4 until identifiers exist.
    if not client_id:
        logger.warning("GA4 purchase skipped: no client_id for confirmed payment.")
        return False

    cursor.execute(
        """
        INSERT INTO app_ga4_purchase_events
            (provider_payment_id, user_id, client_id, session_id, amount, status)
        VALUES (%s, %s, %s, %s, %s, 'pending')
        ON CONFLICT (provider_payment_id) DO NOTHING
        """,
        (
            payment_id,
            int(user_id),
            str(client_id)[:128],
            str(session_id)[:64] if is_first_payment and session_id else None,
            value,
        ),
    )
    return cursor.rowcount == 1


def process_pending_ga4_purchase_events(connection, limit: int = 25) -> dict[str, int | bool]:
    """Send a bounded batch. Call only after the billing transaction has committed."""
    measurement_id = os.getenv("GA4_MEASUREMENT_ID", "").strip()
    api_secret = os.getenv("GA4_API_SECRET", "").strip()
    if not measurement_id or not api_secret:
        return {"enabled": False, "sent_count": 0, "failed_count": 0}

    limit = max(1, min(int(limit), 100))
    sent_count = 0
    failed_count = 0
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, provider_payment_id, client_id, session_id, amount
            FROM app_ga4_purchase_events
            WHERE status = 'pending'
              AND next_attempt_at <= NOW()
            ORDER BY created_at, id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (limit,),
        )
        rows = cursor.fetchall()

        for event_id, payment_id, client_id, session_id, amount in rows:
            params = {
                "transaction_id": str(payment_id),
                "value": float(amount),
                "currency": "BRL",
                "items": [{
                    "item_id": "nba_props_monthly",
                    "item_name": "NBA Props Analytics - Plano mensal",
                    "price": float(amount),
                    "quantity": 1,
                }],
            }
            if session_id:
                params["session_id"] = int(session_id) if str(session_id).isdigit() else str(session_id)
                params["engagement_time_msec"] = 1

            try:
                response = requests.post(
                    GA4_COLLECT_URL,
                    params={"measurement_id": measurement_id, "api_secret": api_secret},
                    json={
                        "client_id": str(client_id),
                        "events": [{"name": "purchase", "params": params}],
                    },
                    timeout=8,
                )
                if 200 <= response.status_code < 300:
                    cursor.execute(
                        """
                        UPDATE app_ga4_purchase_events
                        SET status = 'sent', sent_at = NOW(),
                            attempts = attempts + 1, last_error = NULL
                        WHERE id = %s AND status = 'pending'
                        """,
                        (event_id,),
                    )
                    sent_count += 1
                else:
                    raise RuntimeError(f"GA4 HTTP {response.status_code}")
            except Exception as exc:
                cursor.execute(
                    """
                    UPDATE app_ga4_purchase_events
                    SET attempts = attempts + 1,
                        next_attempt_at = NOW() + LEAST(
                            INTERVAL '6 hours',
                            INTERVAL '1 minute' * POWER(
                                2::double precision, LEAST(attempts, 8)::double precision
                            )
                        ),
                        last_error = %s
                    WHERE id = %s AND status = 'pending'
                    """,
                    (f"{type(exc).__name__}: GA4 delivery failed", event_id),
                )
                failed_count += 1

    return {"enabled": True, "sent_count": sent_count, "failed_count": failed_count}
