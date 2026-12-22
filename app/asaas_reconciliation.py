"""Authoritative Asaas reconciliation and paid-plan entitlement rules."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import logging
from typing import Any

from app.ga4_measurement import enqueue_purchase_event

logger = logging.getLogger(__name__)

PLAN_CODE = "nba_props_monthly"
PLAN_AMOUNT = Decimal("34.90")
PAID_PAYMENT_STATUSES = {"CONFIRMED", "RECEIVED"}
REVOKED_PAYMENT_STATUSES = {
    "REFUNDED",
    "PARTIALLY_REFUNDED",
    "CHARGEBACK_REQUESTED",
    "CHARGEBACK_DISPUTE",
    "AWAITING_CHARGEBACK_REVERSAL",
    "RECEIVED_IN_CASH_UNDONE",
}


def _enqueue_purchase_event_best_effort(cursor, **kwargs) -> bool:
    """Keep analytics persistence failures from aborting paid-access reconciliation."""
    cursor.execute("SAVEPOINT ga4_purchase_enqueue")
    try:
        return enqueue_purchase_event(cursor, **kwargs)
    except Exception:
        cursor.execute("ROLLBACK TO SAVEPOINT ga4_purchase_enqueue")
        logger.exception(
            "GA4 purchase enqueue failed; payment reconciliation will continue."
        )
        return False
    finally:
        cursor.execute("RELEASE SAVEPOINT ga4_purchase_enqueue")


def _money(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _provider_subscription_status(value: Any) -> str:
    status = str(value or "").upper()
    if status == "ACTIVE":
        return "active"
    if status == "INACTIVE":
        return "canceled"
    if status == "EXPIRED":
        return "expired"
    return "pending"


def _valid_plan_subscription(subscription: dict[str, Any]) -> bool:
    return (
        _money(subscription.get("value")) == PLAN_AMOUNT
        and str(subscription.get("cycle") or "").upper() == "MONTHLY"
        and str(subscription.get("billingType") or "").upper()
        in {"CREDIT_CARD", "BOLETO"}
    )



def _normalized_payment_billing_type(payment: dict[str, Any], subscription: dict[str, Any]) -> str:
    """Normalize the settlement method only when tied to the exact boleto subscription."""
    payment_type = str(payment.get("billingType") or "").upper()
    subscription_type = str(subscription.get("billingType") or "").upper()
    if payment_type == "RECEIVED_IN_CASH" and subscription_type == "BOLETO":
        return "BOLETO"
    if (
        payment_type == "PIX"
        and subscription_type == "BOLETO"
        and payment.get("subscription") == subscription.get("id")
    ):
        # Asaas can report PIX as the settlement method for a payment attached
        # to a boleto subscription. Keep the recurring plan type as BOLETO;
        # only normalize this exact linked payment for reconciliation.
        return "BOLETO"
    return payment_type

def _matches_expected_provider_subscription(
    subscription: dict[str, Any],
    expected_provider_subscription_id: str,
    local_customer_id: str,
    local_billing_type: str,
    normalized_payment_billing_type: str,
) -> bool:
    """Validate against the resolved provider ID, even if the local link is NULL."""
    local_billing = str(local_billing_type or "").upper()
    return (
        subscription.get("id") == expected_provider_subscription_id
        and subscription.get("customer") == local_customer_id
        and _valid_plan_subscription(subscription)
        and str(subscription.get("billingType") or "").upper() == local_billing
        and normalized_payment_billing_type == local_billing
    )


def _ensure_local_subscription(cursor, subscription: dict[str, Any]) -> tuple[int, int] | None:
    """Return (local_subscription_id, user_id), creating only from a unique local journey."""
    provider_id = subscription.get("id")
    customer_id = subscription.get("customer")
    if not isinstance(provider_id, str) or not provider_id.strip():
        return None
    if not isinstance(customer_id, str) or not customer_id.strip():
        return None
    if not _valid_plan_subscription(subscription):
        return None

    cursor.execute(
        """
        SELECT s.id, s.user_id, bc.provider_customer_id
        FROM app_subscriptions s
        JOIN app_billing_customers bc
          ON bc.user_id = s.user_id AND bc.provider = 'asaas'
        WHERE s.provider_subscription_id = %s
        FOR UPDATE OF s
        """,
        (provider_id,),
    )
    existing = cursor.fetchone()
    if existing:
        if existing[2] != customer_id:
            return None
        return int(existing[0]), int(existing[1])

    external_reference = str(subscription.get("externalReference") or "")
    local_id = None
    if external_reference.startswith("nba-subscription-"):
        suffix = external_reference.removeprefix("nba-subscription-")
        if suffix.isdigit():
            local_id = int(suffix)

    if local_id is not None:
        cursor.execute(
            """
            SELECT s.id, s.user_id, bc.provider_customer_id
            FROM app_subscriptions s
            JOIN app_billing_customers bc
              ON bc.user_id = s.user_id AND bc.provider = 'asaas'
            WHERE s.id = %s AND s.provider_subscription_id IS NULL
            FOR UPDATE OF s
            """,
            (local_id,),
        )
        existing = cursor.fetchone()
        if existing:
            if existing[2] != customer_id:
                return None
            cursor.execute(
                """
                UPDATE app_subscriptions
                SET provider_subscription_id = %s,
                    status = %s,
                    next_due_date = COALESCE(%s::date, next_due_date),
                    updated_at = NOW()
                WHERE id = %s
                """,
                (
                    provider_id,
                    _provider_subscription_status(subscription.get("status")),
                    subscription.get("nextDueDate"),
                    int(existing[0]),
                ),
            )
            return int(existing[0]), int(existing[1])

    cursor.execute(
        """
        SELECT user_id
        FROM app_billing_customers
        WHERE provider = 'asaas' AND provider_customer_id = %s
        """,
        (customer_id,),
    )
    customer = cursor.fetchone()
    if not customer:
        return None
    user_id = int(customer[0])

    cursor.execute(
        """
        SELECT id, analytics_client_id, analytics_session_id
        FROM app_billing_checkouts
        WHERE user_id = %s
          AND status IN ('pending', 'paid')
          AND created_at >= NOW() - INTERVAL '7 days'
        ORDER BY created_at DESC
        LIMIT 2
        FOR UPDATE
        """,
        (user_id,),
    )
    checkouts = cursor.fetchall()
    if len(checkouts) != 1:
        return None
    checkout_id, analytics_client_id, analytics_session_id = checkouts[0]

    cursor.execute(
        """
        INSERT INTO app_subscriptions
            (user_id, provider_subscription_id, plan_code, billing_type,
             amount, cycle, status, next_due_date,
             analytics_client_id, analytics_session_id)
        VALUES (%s, %s, %s, %s, %s, 'MONTHLY', %s, %s::date, %s, %s)
        ON CONFLICT (provider_subscription_id) DO NOTHING
        RETURNING id
        """,
        (
            user_id,
            provider_id,
            PLAN_CODE,
            str(subscription.get("billingType")).upper(),
            PLAN_AMOUNT,
            _provider_subscription_status(subscription.get("status")),
            subscription.get("nextDueDate"),
            analytics_client_id,
            analytics_session_id,
        ),
    )
    inserted = cursor.fetchone()
    if inserted:
        return int(inserted[0]), user_id

    cursor.execute(
        """
        SELECT id, user_id FROM app_subscriptions
        WHERE provider_subscription_id = %s
        """,
        (provider_id,),
    )
    existing = cursor.fetchone()
    return (int(existing[0]), int(existing[1])) if existing else None


def _sync_subscription_event(cursor, event_type: str, payload: dict[str, Any], client) -> str:
    item = payload.get("subscription")
    if not isinstance(item, dict):
        return "review"
    provider_id = item.get("id")
    if not isinstance(provider_id, str) or not provider_id:
        return "review"

    if event_type == "SUBSCRIPTION_DELETED":
        customer_id = item.get("customer")
        if not isinstance(customer_id, str) or not customer_id:
            return "review"
        cursor.execute(
            """
            UPDATE app_subscriptions s
            SET status = 'canceled',
                canceled_at = COALESCE(s.canceled_at, NOW()),
                updated_at = NOW()
            FROM app_billing_customers bc
            WHERE s.provider_subscription_id = %s
              AND bc.user_id = s.user_id
              AND bc.provider = 'asaas'
              AND bc.provider_customer_id = %s
            """,
            (provider_id, customer_id),
        )
        return "processed" if cursor.rowcount else "review"

    current = client.get_subscription(provider_id)
    if current.get("id") != provider_id:
        return "review"
    local = _ensure_local_subscription(cursor, current)
    if not local:
        return "review"
    local_id, user_id = local
    cursor.execute(
        """
        UPDATE app_subscriptions
        SET status = %s,
            next_due_date = COALESCE(%s::date, next_due_date),
            canceled_at = CASE WHEN %s = 'canceled'
                               THEN COALESCE(canceled_at, NOW())
                               ELSE canceled_at END,
            updated_at = NOW()
        WHERE id = %s AND user_id = %s
        """,
        (
            _provider_subscription_status(current.get("status")),
            current.get("nextDueDate"),
            _provider_subscription_status(current.get("status")),
            local_id,
            user_id,
        ),
    )
    return "processed"


def _find_local_subscription_for_payment(cursor, payment: dict[str, Any], client) -> tuple[int, int, dict[str, Any]] | None:
    """Resolve a payment through its pre-existing local payment row, not a broad customer guess."""
    payment_id = payment.get("id")
    customer_id = payment.get("customer")
    if not isinstance(payment_id, str) or not payment_id:
        return None
    cursor.execute(
        """
        SELECT p.subscription_id, p.user_id, p.billing_type, p.amount,
               s.provider_subscription_id, s.amount, s.cycle,
               bc.provider_customer_id
        FROM app_payments p
        JOIN app_subscriptions s
          ON s.id = p.subscription_id AND s.user_id = p.user_id
        JOIN app_billing_customers bc
          ON bc.user_id = p.user_id AND bc.provider = 'asaas'
        WHERE p.provider_payment_id = %s
        FOR UPDATE OF p, s
        """,
        (payment_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None

    local_subscription_id, user_id, local_billing_type, local_amount, provider_subscription_id, subscription_amount, cycle, local_customer_id = row
    if not provider_subscription_id or customer_id != local_customer_id:
        return None
    if _money(payment.get("value")) != PLAN_AMOUNT:
        return None
    if _money(local_amount) != PLAN_AMOUNT or _money(subscription_amount) != PLAN_AMOUNT:
        return None
    if str(cycle or "").upper() != "MONTHLY":
        return None

    event_subscription_id = payment.get("subscription")
    if event_subscription_id and event_subscription_id != provider_subscription_id:
        return None

    subscription = client.get_subscription(str(provider_subscription_id))
    if (
        subscription.get("id") != provider_subscription_id
        or subscription.get("customer") != local_customer_id
        or not _valid_plan_subscription(subscription)
        or str(subscription.get("billingType") or "").upper() != str(local_billing_type or "").upper()
        or _normalized_payment_billing_type(payment, subscription)
        != str(local_billing_type or "").upper()
    ):
        return None
    return int(local_subscription_id), int(user_id), subscription


def _sync_payment_event(cursor, event_type: str, payload: dict[str, Any], client, local_context: tuple[int, int] | None = None) -> tuple[str, bool, bool]:
    item = payload.get("payment")
    if not isinstance(item, dict):
        return "review", False, False
    payment_id = item.get("id")
    if not isinstance(payment_id, str) or not payment_id:
        return "review", False, False

    payment = client.get_payment(payment_id)
    if payment.get("id") != payment_id:
        return "review", False, False
    provider_subscription_id = payment.get("subscription")
    subscription = None
    local = None
    if isinstance(provider_subscription_id, str) and provider_subscription_id:
        subscription = client.get_subscription(provider_subscription_id)
        if (
            subscription.get("id") == provider_subscription_id
            and _valid_plan_subscription(subscription)
            and payment.get("customer") == subscription.get("customer")
            and _money(payment.get("value")) == PLAN_AMOUNT
        ):
            local = _ensure_local_subscription(cursor, subscription)

    # A status refresh is authenticated as the beneficiary and starts from
    # that user's exact local subscription/payment record. Use this explicit
    # ownership context before the generic webhook matching heuristics.
    if not local and local_context:
        expected_user_id, expected_subscription_id = local_context
        cursor.execute(
            """
            SELECT s.id, s.user_id, s.provider_subscription_id,
                   s.billing_type, s.amount, s.cycle, bc.provider_customer_id
            FROM app_subscriptions s
            JOIN app_billing_customers bc
              ON bc.user_id = s.user_id AND bc.provider = 'asaas'
            WHERE s.id = %s AND s.user_id = %s
            FOR UPDATE OF s
            """,
            (expected_subscription_id, expected_user_id),
        )
        local_row = cursor.fetchone()
        if local_row:
            (
                local_id, local_user_id, local_provider_subscription_id,
                local_billing_type, local_amount, local_cycle, local_customer_id,
            ) = local_row
            expected_provider_subscription_id = (
                provider_subscription_id or local_provider_subscription_id
            )
            if (
                expected_provider_subscription_id
                and (
                    local_provider_subscription_id is None
                    or expected_provider_subscription_id == local_provider_subscription_id
                )
                and payment.get("customer") == local_customer_id
                and _money(payment.get("value")) == PLAN_AMOUNT
                and _money(local_amount) == PLAN_AMOUNT
                and str(local_cycle or "").upper() == "MONTHLY"
            ):
                subscription = client.get_subscription(expected_provider_subscription_id)
                normalized_billing = _normalized_payment_billing_type(payment, subscription)
                local_billing = str(local_billing_type or "").upper()
                if _matches_expected_provider_subscription(
                    subscription,
                    expected_provider_subscription_id,
                    local_customer_id,
                    local_billing,
                    normalized_billing,
                ):
                    if local_provider_subscription_id is None:
                        cursor.execute(
                            """
                            UPDATE app_subscriptions
                            SET provider_subscription_id = %s, updated_at = NOW()
                            WHERE id = %s AND user_id = %s
                              AND provider_subscription_id IS NULL
                            """,
                            (
                                expected_provider_subscription_id,
                                int(local_id),
                                int(local_user_id),
                            ),
                        )
                        if cursor.rowcount != 1:
                            return "review", False, False
                    local = (int(local_id), int(local_user_id))
                    provider_subscription_id = expected_provider_subscription_id

    # Some Asaas payment notifications omit the subscription relationship or
    # cannot be resolved through externalReference. A unique local payment row
    # created before checkout is an equally strong, narrower ownership link.
    if not local:
        linked = _find_local_subscription_for_payment(cursor, payment, client)
        if not linked:
            return "review", False, False
        local_subscription_id, user_id, subscription = linked
        provider_subscription_id = subscription["id"]
    else:
        local_subscription_id, user_id = local
    cursor.execute(
        """
        UPDATE app_subscriptions
        SET status = %s,
            next_due_date = COALESCE(%s::date, next_due_date),
            canceled_at = CASE WHEN %s = 'canceled'
                               THEN COALESCE(canceled_at, NOW())
                               ELSE canceled_at END,
            updated_at = NOW()
        WHERE id = %s AND user_id = %s
        """,
        (
            _provider_subscription_status(subscription.get("status")),
            subscription.get("nextDueDate"),
            _provider_subscription_status(subscription.get("status")),
            local_subscription_id,
            user_id,
        ),
    )

    cursor.execute(
        """
        SELECT provider_customer_id
        FROM app_billing_customers
        WHERE user_id = %s AND provider = 'asaas'
        """,
        (user_id,),
    )
    customer = cursor.fetchone()
    if not customer or customer[0] != payment.get("customer"):
        return "review", False, False

    billing_type = _normalized_payment_billing_type(payment, subscription)
    subscription_billing_type = str(subscription.get("billingType") or "").upper()
    if billing_type not in {"CREDIT_CARD", "BOLETO"}:
        return "review", False, False
    if billing_type != subscription_billing_type:
        return "review", False, False

    status = str(payment.get("status") or "PENDING").upper()
    forced_revocation_events = {
        "PAYMENT_REFUNDED",
        "PAYMENT_PARTIALLY_REFUNDED",
        "PAYMENT_RECEIVED_IN_CASH_UNDONE",
        "PAYMENT_CHARGEBACK_REQUESTED",
        "PAYMENT_CHARGEBACK_DISPUTE",
        "PAYMENT_AWAITING_CHARGEBACK_REVERSAL",
    }
    if event_type in forced_revocation_events:
        status = event_type.removeprefix("PAYMENT_")
    cursor.execute(
        """
        INSERT INTO app_payments
            (subscription_id, user_id, provider_payment_id, billing_type,
             amount, status, due_date, invoice_url, bank_slip_url,
             confirmed_at, received_at)
        VALUES (
            %s, %s, %s, %s, %s, %s, %s::date, %s, %s,
            CASE WHEN %s IN ('CONFIRMED', 'RECEIVED') THEN NOW() ELSE NULL END,
            CASE WHEN %s = 'RECEIVED' THEN NOW() ELSE NULL END
        )
        ON CONFLICT (provider_payment_id) DO UPDATE SET
            status = EXCLUDED.status,
            due_date = COALESCE(EXCLUDED.due_date, app_payments.due_date),
            invoice_url = COALESCE(EXCLUDED.invoice_url, app_payments.invoice_url),
            bank_slip_url = COALESCE(EXCLUDED.bank_slip_url, app_payments.bank_slip_url),
            confirmed_at = COALESCE(app_payments.confirmed_at, EXCLUDED.confirmed_at),
            received_at = COALESCE(app_payments.received_at, EXCLUDED.received_at),
            updated_at = NOW()
        WHERE app_payments.user_id = EXCLUDED.user_id
          AND app_payments.subscription_id = EXCLUDED.subscription_id
        """,
        (
            local_subscription_id, user_id, payment_id, billing_type,
            PLAN_AMOUNT, status, payment.get("dueDate"),
            payment.get("invoiceUrl"), payment.get("bankSlipUrl"),
            status, status,
        ),
    )
    if cursor.rowcount != 1:
        return "review", False, False

    if status in PAID_PAYMENT_STATUSES:
        cursor.execute(
            """
            SELECT s.analytics_client_id, s.analytics_session_id,
                   (
                       SELECT COUNT(*)
                       FROM app_payments previous
                       WHERE previous.subscription_id = s.id
                         AND previous.provider_payment_id <> %s
                         AND previous.status IN ('CONFIRMED', 'RECEIVED')
                   ) AS previous_paid_count
            FROM app_subscriptions s
            WHERE s.id = %s AND s.user_id = %s
            """,
            (payment_id, local_subscription_id, user_id),
        )
        analytics = cursor.fetchone()
        if analytics:
            _enqueue_purchase_event_best_effort(
                cursor,
                payment_id=payment_id,
                user_id=user_id,
                amount=payment.get("value") or PLAN_AMOUNT,
                client_id=analytics[0],
                session_id=analytics[1],
                is_first_payment=int(analytics[2] or 0) == 0,
            )

        # Anchor the paid period to the actual settlement date when Asaas
        # provides it. For overdue payments, this avoids granting a period
        # that has already elapsed based only on the original due date.
        paid_on = (
            payment.get("paymentDate")
            or payment.get("confirmedDate")
            or payment.get("clientPaymentDate")
            or payment.get("dueDate")
        )
        cursor.execute(
            """
            INSERT INTO app_user_entitlements
                (user_id, plan_code, status, valid_until,
                 provider_subscription_id, provider_payment_id)
            VALUES (
                %s, %s, 'active',
                COALESCE(
                    ((COALESCE(%s::date, CURRENT_DATE) + INTERVAL '1 month'
                        + INTERVAL '1 day')::timestamp
                        AT TIME ZONE 'America/Sao_Paulo'),
                    NOW() + INTERVAL '30 days'
                ),
                %s, %s
            )
            ON CONFLICT (user_id) DO UPDATE SET
                plan_code = EXCLUDED.plan_code,
                status = 'active',
                valid_until = GREATEST(
                    COALESCE(app_user_entitlements.valid_until, EXCLUDED.valid_until),
                    EXCLUDED.valid_until
                ),
                provider_subscription_id = EXCLUDED.provider_subscription_id,
                provider_payment_id = EXCLUDED.provider_payment_id,
                updated_at = NOW()
            """,
            (user_id, PLAN_CODE, paid_on, provider_subscription_id, payment_id),
        )
        return "processed", True, True

    if status in REVOKED_PAYMENT_STATUSES:
        cursor.execute(
            """
            UPDATE app_user_entitlements
            SET status = 'revoked', valid_until = NOW(), updated_at = NOW()
            WHERE user_id = %s
              AND provider_subscription_id = %s
              AND provider_payment_id = %s
            """,
            (user_id, provider_subscription_id, payment_id),
        )
    return "processed", False, False


def reconcile_authenticated_payment(
    cursor,
    payment_id: str,
    user_id: int,
    local_subscription_id: int,
    client,
) -> dict[str, Any]:
    """Reconcile a provider payment using the authenticated user's exact local subscription."""
    status, granted, confirmed = _sync_payment_event(
        cursor,
        "PAYMENT_RECEIVED",
        {"payment": {"id": payment_id}},
        client,
        local_context=(int(user_id), int(local_subscription_id)),
    )
    return {
        "status": status,
        "access_granted": granted,
        "financial_payment_confirmed": confirmed,
    }


def reconcile_asaas_event(cursor, event_type: str, payload: dict[str, Any], client) -> dict[str, Any]:
    """Apply one authenticated event after validating current provider state."""
    if event_type == "LOCAL_WEBHOOK_SELF_TEST":
        return {"status": "processed", "access_granted": False}

    if event_type in {"CHECKOUT_CREATED", "CHECKOUT_CANCELED", "CHECKOUT_EXPIRED", "CHECKOUT_PAID"}:
        checkout = payload.get("checkout")
        checkout_id = checkout.get("id") if isinstance(checkout, dict) else None
        if not isinstance(checkout_id, str) or not checkout_id:
            return {"status": "review", "access_granted": False}
        if event_type == "CHECKOUT_CREATED":
            cursor.execute(
                "SELECT 1 FROM app_billing_checkouts WHERE provider_checkout_id = %s",
                (checkout_id,),
            )
            return {
                "status": "processed" if cursor.fetchone() else "review",
                "access_granted": False,
            }
        if event_type == "CHECKOUT_PAID":
            cursor.execute(
                """
                UPDATE app_billing_checkouts
                SET status = 'paid', updated_at = NOW()
                WHERE provider_checkout_id = %s
                  AND status IN ('pending', 'active', 'paid')
                """,
                (checkout_id,),
            )
            return {
                "status": "processed" if cursor.rowcount else "review",
                "access_granted": False,
            }
        local_status = "canceled" if event_type == "CHECKOUT_CANCELED" else "expired"
        cursor.execute(
            """
            UPDATE app_billing_checkouts
            SET status = %s, updated_at = NOW()
            WHERE provider_checkout_id = %s AND status = 'pending'
            """,
            (local_status, checkout_id),
        )
        if cursor.rowcount:
            return {"status": "processed", "access_granted": False}
        cursor.execute(
            "SELECT status FROM app_billing_checkouts WHERE provider_checkout_id = %s",
            (checkout_id,),
        )
        existing = cursor.fetchone()
        if existing and existing[0] == local_status:
            return {"status": "processed", "access_granted": False}
        return {"status": "review", "access_granted": False}

    if event_type.startswith("SUBSCRIPTION_"):
        return {
            "status": _sync_subscription_event(cursor, event_type, payload, client),
            "access_granted": False,
        }

    if event_type.startswith("PAYMENT_"):
        status, granted, confirmed = _sync_payment_event(cursor, event_type, payload, client)
        return {"status": status, "access_granted": granted, "financial_payment_confirmed": confirmed}

    return {"status": "review", "access_granted": False}
