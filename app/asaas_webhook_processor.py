"""Conservative, idempotent Asaas webhook queue processor.

Only checkout lifecycle events that cannot grant access are applied automatically.
Payment, subscription and paid-checkout events are held for explicit reconciliation.
"""
from __future__ import annotations

from typing import Any


def process_pending_webhook_events(connection, limit: int = 25) -> dict[str, Any]:
    """Process a bounded batch while locking rows against concurrent workers."""
    limit = max(1, min(int(limit), 100))
    counts = {"processed": 0, "review": 0, "failed": 0}
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, event_type, payload
            FROM app_asaas_webhook_events
            WHERE processing_status = 'pending'
            ORDER BY received_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
            """,
            (limit,),
        )
        rows = cursor.fetchall()

        for event_row_id, event_type, payload in rows:
            status = "review"
            error = None
            try:
                if not isinstance(payload, dict):
                    raise ValueError("Payload armazenado em formato inválido.")

                if event_type == "LOCAL_WEBHOOK_SELF_TEST":
                    status = "processed"

                elif event_type in {
                    "CHECKOUT_CREATED",
                    "CHECKOUT_CANCELED",
                    "CHECKOUT_EXPIRED",
                }:
                    checkout = payload.get("checkout")
                    checkout_id = checkout.get("id") if isinstance(checkout, dict) else None
                    if not isinstance(checkout_id, str) or not checkout_id.strip():
                        raise ValueError("Evento de checkout sem identificador válido.")

                    if event_type == "CHECKOUT_CREATED":
                        cursor.execute(
                            """
                            SELECT 1 FROM app_billing_checkouts
                            WHERE provider_checkout_id = %s
                            LIMIT 1
                            """,
                            (checkout_id,),
                        )
                        if cursor.fetchone() is None:
                            status = "review"
                            error = "Checkout não encontrado no cadastro local."
                        else:
                            status = "processed"
                    else:
                        local_status = (
                            "canceled" if event_type == "CHECKOUT_CANCELED" else "expired"
                        )
                        cursor.execute(
                            """
                            UPDATE app_billing_checkouts
                            SET status = %s, updated_at = NOW()
                            WHERE provider_checkout_id = %s
                              AND status IN ('pending', 'active')
                            """,
                            (local_status, checkout_id),
                        )
                        if cursor.rowcount == 0:
                            cursor.execute(
                                """
                                SELECT status FROM app_billing_checkouts
                                WHERE provider_checkout_id = %s
                                LIMIT 1
                                """,
                                (checkout_id,),
                            )
                            existing = cursor.fetchone()
                            if existing is None:
                                status = "review"
                                error = "Checkout não encontrado no cadastro local."
                            elif existing[0] == local_status:
                                status = "processed"
                            else:
                                status = "review"
                                error = "Estado local divergente; requer conciliação."
                        else:
                            status = "processed"

                elif event_type == "CHECKOUT_PAID":
                    status = "review"
                    error = "Checkout pago requer conciliação de pagamento e assinatura; acesso não liberado."

                elif event_type.startswith("PAYMENT_") or event_type.startswith("SUBSCRIPTION_"):
                    status = "review"
                    error = "Evento financeiro requer conciliação específica; acesso não liberado."

                else:
                    status = "review"
                    error = "Tipo de evento ainda não possui regra de processamento."

            except Exception:
                status = "failed"
                error = "Falha ao validar ou aplicar evento; revisar payload e vínculo local."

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

    return {
        "ok": True,
        "processed_count": counts["processed"],
        "review_count": counts["review"],
        "failed_count": counts["failed"],
        "examined_count": sum(counts.values()),
        "access_granted": False,
        "financial_payment_confirmed": False,
    }
