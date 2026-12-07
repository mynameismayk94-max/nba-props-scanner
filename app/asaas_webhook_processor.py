"""Idempotent Asaas webhook queue processor."""
from __future__ import annotations

from typing import Any

from app.asaas_client import AsaasClient
from app.asaas_reconciliation import reconcile_asaas_event


def process_pending_webhook_events(connection, limit: int = 25) -> dict[str, Any]:
    """Process a bounded batch while locking rows against concurrent workers."""
    limit = max(1, min(int(limit), 100))
    counts = {"processed": 0, "review": 0, "failed": 0}
    access_granted_count = 0
    financial_payment_confirmed_count = 0
    client = None
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, event_type, payload
                FROM app_asaas_webhook_events
                WHERE processing_status = 'pending'
                ORDER BY received_at, id
                LIMIT %s
                FOR UPDATE SKIP LOCKED
                """,
                (limit,),
            )
            rows = cursor.fetchall()

            for event_row_id, event_type, payload in rows:
                status = "review"
                error = None
                try:
                    if not isinstance(payload, dict):
                        raise ValueError("Invalid stored webhook payload.")

                    if event_type.startswith(("PAYMENT_", "SUBSCRIPTION_")):
                        if client is None:
                            client = AsaasClient()

                    outcome = reconcile_asaas_event(
                        cursor, event_type, payload, client
                    )
                    status = outcome.get("status", "review")
                    if status not in counts:
                        status = "review"
                    if status == "review":
                        error = "Evento sem vínculo local seguro ou fora das regras comerciais."
                    if status == "processed" and outcome.get("access_granted"):
                        access_granted_count += 1
                    if status == "processed" and event_type.startswith("PAYMENT_"):
                        payment = payload.get("payment")
                        if isinstance(payment, dict):
                            # The provider API is queried by the reconciler; only the
                            # confirmed/received payment path can create an entitlement.
                            if event_type in {"PAYMENT_CONFIRMED", "PAYMENT_RECEIVED"}:
                                financial_payment_confirmed_count += 1
                except Exception:
                    status = "failed"
                    error = "Falha na conciliação com o provedor; evento preservado para revisão."

                cursor.execute(
                    """
                    UPDATE app_asaas_webhook_events
                    SET processing_status = %s,
                        attempts = attempts + 1,
                        processed_at = CASE WHEN %s = 'processed' THEN NOW() ELSE NULL END,
                        last_error = %s
                    WHERE id = %s AND processing_status = 'pending'
                    """,
                    (status, status, error, event_row_id),
                )
                counts[status] += 1
    finally:
        if client is not None:
            client.close()

    return {
        "ok": True,
        "processed_count": counts["processed"],
        "review_count": counts["review"],
        "failed_count": counts["failed"],
        "examined_count": sum(counts.values()),
        "access_granted_count": access_granted_count,
        "financial_payment_confirmed_count": financial_payment_confirmed_count,
    }
