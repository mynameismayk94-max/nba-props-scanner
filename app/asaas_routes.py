"""Asaas connectivity diagnostics and authenticated billing-customer routes."""
from __future__ import annotations

import json
import logging
import os
import secrets
from urllib.parse import parse_qs, urlparse

import psycopg

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.asaas_client import (
    AsaasAPIError,
    AsaasClient,
    AsaasConfigurationError,
)
from app.asaas_webhook_processor import process_pending_webhook_events
from app.asaas_reconciliation import reconcile_asaas_event, reconcile_authenticated_payment
from app.ga4_measurement import process_pending_ga4_purchase_events
from app.trial import get_trial_status

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_database_connection():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("Banco de dados não configurado.")
    return psycopg.connect(database_url, connect_timeout=10)


def _process_asaas_webhooks_background() -> None:
    """Drain a small batch after the webhook has been durably acknowledged."""
    if os.getenv("ASAAS_WEBHOOK_PROCESSOR_ENABLED", "").lower() != "true":
        return
    target = (
        os.getenv("ASAAS_ENVIRONMENT", "").lower(),
        os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/"),
    )
    if target not in {
        ("sandbox", "https://nba-props-scanner-staging.onrender.com"),
        ("production", "https://nba-props-scanner.onrender.com"),
    }:
        return
    try:
        with _get_database_connection() as connection:
            result = process_pending_webhook_events(connection, limit=25)
        # The webhook reconciliation transaction is committed before the GA4
        # outbox is sent, so analytics failures cannot roll back paid access.
        with _get_database_connection() as connection:
            ga4_result = process_pending_ga4_purchase_events(connection, limit=25)
        import logging
        logging.getLogger(__name__).info(
            "Asaas webhook batch completed: processed=%s review=%s failed=%s",
            result.get("processed_count", 0),
            result.get("review_count", 0),
            result.get("failed_count", 0),
        )
        logging.getLogger(__name__).info(
            "GA4 purchase batch completed: sent=%s failed=%s enabled=%s",
            ga4_result.get("sent_count", 0),
            ga4_result.get("failed_count", 0),
            ga4_result.get("enabled", False),
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Asaas webhook background processing failed."
        )


@router.get("/internal/billing/asaas-check")
def check_asaas_connection(x_admin_key: str | None = Header(default=None)):
    """Validate Sandbox credentials using Asaas account metadata only."""
    configured_key = os.getenv("ADMIN_API_KEY")
    if not configured_key:
        raise HTTPException(
            status_code=503, detail="Autenticação administrativa não configurada."
        )
    if not x_admin_key or not secrets.compare_digest(x_admin_key, configured_key):
        raise HTTPException(status_code=401, detail="Acesso não autorizado.")

    client = None
    try:
        client = AsaasClient()
        account = client.get_account()
        return {
            "ok": True,
            "environment": client.environment,
            "account_id": account.get("id"),
            "message": "Conexão com Asaas validada.",
        }
    except AsaasConfigurationError:
        raise HTTPException(
            status_code=503, detail="Configuração do Asaas incompleta."
        ) from None
    except AsaasAPIError:
        raise HTTPException(
            status_code=502,
            detail="Não foi possível validar a conexão com o Asaas.",
        ) from None
    finally:
        if client is not None:
            client.close()


@router.post("/webhooks/asaas")
async def receive_asaas_webhook(request: Request, background_tasks: BackgroundTasks):
    """Authenticate and durably enqueue Asaas events; business processing is separate."""
    configured_token = os.getenv("ASAAS_WEBHOOK_TOKEN", "")
    if (
        len(configured_token) < 32
        or len(configured_token) > 255
        or any(character.isspace() for character in configured_token)
    ):
        raise HTTPException(
            status_code=503,
            detail="Webhook do Asaas não está configurado corretamente.",
        )

    received_token = request.headers.get("asaas-access-token", "")
    if not received_token or not secrets.compare_digest(
        received_token, configured_token
    ):
        raise HTTPException(status_code=401, detail="Notificação não autorizada.")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > 262144:
                raise HTTPException(status_code=413, detail="Notificação muito grande.")
        except ValueError:
            raise HTTPException(status_code=400, detail="Cabeçalho inválido.") from None

    raw_body = await request.body()
    if len(raw_body) > 262144:
        raise HTTPException(status_code=413, detail="Notificação muito grande.")
    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="JSON inválido.") from None

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Formato de notificação inválido.")
    event_id = payload.get("id")
    event_type = payload.get("event")
    if (
        not isinstance(event_id, str)
        or not event_id.strip()
        or len(event_id) > 255
        or not isinstance(event_type, str)
        or not event_type.strip()
        or len(event_type) > 100
    ):
        raise HTTPException(
            status_code=400,
            detail="Identificador ou tipo de evento inválido.",
        )

    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO app_asaas_webhook_events
                        (provider_event_id, event_type, payload, processing_status)
                    VALUES (%s, %s, %s::jsonb, 'pending')
                    ON CONFLICT (provider_event_id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        event_id.strip(),
                        event_type.strip(),
                        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    ),
                )
                inserted = cursor.fetchone() is not None
        background_tasks.add_task(_process_asaas_webhooks_background)
        return {
            "ok": True,
            "received": True,
            "duplicate": not inserted,
            "message": (
                "Evento recebido e armazenado para processamento."
                if inserted
                else "Evento duplicado reconhecido; nenhum processamento repetido."
            ),
        }
    except Exception:
        # Do not acknowledge an event that was not durably persisted.
        raise HTTPException(
            status_code=503,
            detail="Não foi possível registrar a notificação agora.",
        ) from None


class BillingCheckoutRequest(BaseModel):
    billing_type: str = Field(pattern="^(CREDIT_CARD|BOLETO)$")
    analytics_client_id: str | None = Field(
        default=None, max_length=128, pattern=r"^[A-Za-z0-9._-]+$"
    )
    analytics_session_id: str | None = Field(
        default=None, max_length=64, pattern=r"^[0-9]+$"
    )


PLAN_CODE = "nba_props_monthly"
PLAN_AMOUNT = 34.90
PLAN_DESCRIPTION = "NBA Props Analytics - Plano mensal"


@router.post("/billing/checkout")
def create_billing_checkout(payload: BillingCheckoutRequest, request: Request):
    """Start a monthly plan checkout; never grants access before payment confirmation."""
    _validate_billing_origin(request)
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")

    billing_type = payload.billing_type
    user_id = int(user["id"])
    origin = request.headers.get("origin", "").rstrip("/")
    client = None
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (user_id,))
                cursor.execute(
                    """
                    SELECT provider_customer_id
                    FROM app_billing_customers
                    WHERE user_id = %s AND provider = 'asaas'
                    """,
                    (user_id,),
                )
                customer = cursor.fetchone()
                if not customer:
                    raise HTTPException(
                        status_code=409,
                        detail="Conclua seu cadastro financeiro antes de contratar.",
                    )
                cursor.execute(
                    """
                    SELECT 1
                    FROM app_user_entitlements
                    WHERE user_id = %s
                      AND status = 'active'
                      AND valid_until > NOW()
                    LIMIT 1
                    """,
                    (user_id,),
                )
                if cursor.fetchone():
                    raise HTTPException(
                        status_code=409,
                        detail="Sua assinatura já possui um período de acesso ativo.",
                    )

                cursor.execute(
                    """
                    SELECT id, status
                    FROM app_subscriptions
                    WHERE user_id = %s
                      AND status IN ('pending', 'active', 'overdue')
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (user_id,),
                )
                existing_subscription = cursor.fetchone()
                if existing_subscription:
                    raise HTTPException(
                        status_code=409,
                        detail="Já existe uma assinatura em andamento ou ativa nesta conta.",
                    )

                cursor.execute(
                    """
                    SELECT provider_checkout_id, checkout_url
                    FROM app_billing_checkouts
                    WHERE user_id = %s
                      AND status = 'pending'
                      AND created_at > NOW() - INTERVAL '24 hours'
                      AND (expires_at IS NULL OR expires_at > NOW())
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (user_id,),
                )
                existing_checkout = cursor.fetchone()
                if existing_checkout:
                    cursor.execute(
                        """
                        UPDATE app_billing_checkouts
                        SET analytics_client_id = COALESCE(analytics_client_id, %s),
                            analytics_session_id = COALESCE(analytics_session_id, %s),
                            updated_at = NOW()
                        WHERE provider_checkout_id = %s
                        """,
                        (
                            payload.analytics_client_id,
                            payload.analytics_session_id,
                            existing_checkout[0],
                        ),
                    )
                    if billing_type == "CREDIT_CARD":
                        client = AsaasClient()
                        checkout_host = (
                            "https://sandbox.asaas.com"
                            if client.environment == "sandbox"
                            else "https://asaas.com"
                        )
                        checkout_url = (
                            f"{checkout_host}/checkoutSession/show?id={existing_checkout[0]}"
                        )
                        return {
                            "ok": True,
                            "status": "pending",
                            "billing_type": billing_type,
                            "checkout_url": checkout_url,
                            "message": "Você já possui uma contratação aguardando conclusão.",
                        }
                    raise HTTPException(
                        status_code=409,
                        detail="Já existe um checkout aguardando conclusão nesta conta. Finalize ou aguarde a expiração antes de escolher outra forma de pagamento.",
                    )

                client = AsaasClient()
                customer_id = customer[0]
                from datetime import datetime, timedelta
                from zoneinfo import ZoneInfo
                next_due_day = (
                    datetime.now(ZoneInfo("America/Sao_Paulo")).date()
                    + timedelta(days=1)
                )
                next_due_date = next_due_day.isoformat()
                checkout_next_due_date = f"{next_due_date} 12:00:00"

                if billing_type == "CREDIT_CARD":
                    external_reference = f"nba-checkout-user-{user_id}-{secrets.token_hex(8)}"
                    checkout = client.create_checkout(
                        {
                            "billingTypes": ["CREDIT_CARD"],
                            "chargeTypes": ["RECURRENT"],
                            "minutesToExpire": 1440,
                            "externalReference": external_reference,
                            "customer": customer_id,
                            "callback": {
                                "successUrl": f"{origin}/?billing=checkout-return",
                                "cancelUrl": f"{origin}/?billing=checkout-canceled",
                                "expiredUrl": f"{origin}/?billing=checkout-expired",
                            },
                            "items": [
                                {
                                    "name": "NBA Props Analytics",
                                    "description": "Plano completo - assinatura mensal",
                                    "quantity": 1,
                                    "value": PLAN_AMOUNT,
                                }
                            ],
                            "subscription": {
                                "cycle": "MONTHLY",
                                "nextDueDate": checkout_next_due_date,
                            },
                        }
                    )
                    checkout_host = (
                        "https://sandbox.asaas.com"
                        if client.environment == "sandbox"
                        else "https://asaas.com"
                    )
                    checkout_url = (
                        f"{checkout_host}/checkoutSession/show?id={checkout['id']}"
                    )
                    cursor.execute(
                        """
                        INSERT INTO app_billing_checkouts
                            (user_id, provider_checkout_id, external_reference,
                             status, checkout_url, analytics_client_id,
                             analytics_session_id)
                        VALUES (%s, %s, %s, 'pending', %s, %s, %s)
                        """,
                        (
                            user_id, checkout["id"], external_reference, checkout_url,
                            payload.analytics_client_id, payload.analytics_session_id,
                        ),
                    )
                    return {
                        "ok": True,
                        "status": "pending",
                        "billing_type": billing_type,
                        "checkout_url": checkout_url,
                        "message": "Checkout criado. Conclua o pagamento no ambiente seguro do Asaas.",
                    }

                # Reserve a local pending subscription before the provider call.
                # This prevents double-clicks from creating duplicate recurring plans.
                cursor.execute(
                    """
                    INSERT INTO app_subscriptions
                        (user_id, plan_code, billing_type, amount, cycle, status, next_due_date,
                         analytics_client_id, analytics_session_id)
                    VALUES (%s, %s, 'BOLETO', %s, 'MONTHLY', 'pending', %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        user_id, PLAN_CODE, PLAN_AMOUNT, next_due_date,
                        payload.analytics_client_id, payload.analytics_session_id,
                    ),
                )
                local_subscription_id = cursor.fetchone()[0]
                try:
                    subscription = client.create_subscription(
                        {
                            "customer": customer_id,
                            "billingType": "BOLETO",
                            "value": PLAN_AMOUNT,
                            "nextDueDate": next_due_date,
                            "cycle": "MONTHLY",
                            "description": PLAN_DESCRIPTION,
                            "externalReference": f"nba-subscription-{local_subscription_id}",
                        }
                    )
                except Exception:
                    cursor.execute(
                        """
                        UPDATE app_subscriptions
                        SET status = 'creation_error', updated_at = NOW()
                        WHERE id = %s
                        """,
                        (local_subscription_id,),
                    )
                    raise
                cursor.execute(
                    """
                    UPDATE app_subscriptions
                    SET provider_subscription_id = %s,
                        status = 'pending',
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (subscription["id"], local_subscription_id),
                )
                payment_details = None
                try:
                    generated_payments = client.list_subscription_payments(subscription["id"])
                    if generated_payments:
                        payment = generated_payments[0]
                        pix_details = None
                        try:
                            pix_details = client.get_payment_pix_qr_code(payment["id"])
                        except AsaasAPIError:
                            # Some boleto payments may not expose Pix immediately.
                            pix_details = None
                        cursor.execute(
                            """
                            INSERT INTO app_payments
                                (subscription_id, user_id, provider_payment_id,
                                 external_reference, billing_type, amount, status,
                                 due_date, invoice_url, bank_slip_url,
                                 pix_copy_paste, pix_qr_code_image, pix_expires_at)
                            VALUES (%s, %s, %s, %s, 'BOLETO', %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (provider_payment_id) DO NOTHING
                            """,
                            (
                                local_subscription_id,
                                user_id,
                                payment.get("id"),
                                payment.get("externalReference"),
                                payment.get("value") or PLAN_AMOUNT,
                                payment.get("status") or "PENDING",
                                payment.get("dueDate"),
                                payment.get("invoiceUrl"),
                                payment.get("bankSlipUrl"),
                                (pix_details or {}).get("payload"),
                                (pix_details or {}).get("encodedImage"),
                                (pix_details or {}).get("expirationDate"),
                            ),
                        )
                        payment_details = {
                            "due_date": payment.get("dueDate"),
                            "invoice_url": payment.get("invoiceUrl"),
                            "bank_slip_url": payment.get("bankSlipUrl"),
                            "pix_copy_paste": (pix_details or {}).get("payload"),
                            "pix_qr_code_image": (pix_details or {}).get("encodedImage"),
                            "pix_expires_at": (pix_details or {}).get("expirationDate"),
                        }
                except AsaasAPIError:
                    # Subscription creation is durable; payment can arrive later via webhook.
                    payment_details = None

                return {
                    "ok": True,
                    "status": "pending",
                    "billing_type": billing_type,
                    "subscription_id": subscription["id"],
                    "payment": payment_details,
                    "message": (
                        "Assinatura mensal criada. A cobrança já está disponível para pagamento."
                        if payment_details else
                        "Assinatura mensal criada. Aguardando a geração da primeira cobrança pelo Asaas."
                    ),
                }
    except HTTPException:
        raise
    except AsaasConfigurationError:
        raise HTTPException(
            status_code=503, detail="Configuração do Asaas incompleta."
        ) from None
    except AsaasAPIError:
        raise HTTPException(
            status_code=502, detail="Não foi possível iniciar a contratação no Asaas."
        ) from None
    except Exception:
        raise HTTPException(
            status_code=503, detail="Não foi possível iniciar a contratação agora."
        ) from None
    finally:
        if client is not None:
            client.close()


class BillingCustomerProfile(BaseModel):
    name: str = Field(min_length=3, max_length=100)
    cpf: str = Field(min_length=11, max_length=14)
    phone: str = Field(min_length=10, max_length=24)
    address: str = Field(min_length=3, max_length=150)
    addressNumber: str = Field(min_length=1, max_length=20)
    postalCode: str = Field(min_length=8, max_length=9)
    province: str = Field(min_length=2, max_length=100)
    city: str = Field(min_length=2, max_length=100)


def _only_digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def normalize_brazilian_mobile_phone(value: str) -> str:
    """Normalize a Brazilian mobile number, accepting an optional +55 prefix."""
    phone = _only_digits(value)
    if len(phone) in (12, 13) and phone.startswith("55"):
        phone = phone[2:]
    return phone


def is_valid_brazilian_mobile_phone(phone: str) -> bool:
    """Accept DDD + Brazilian mobile subscriber number, not a landline."""
    if len(phone) == 11:
        return phone[2] == "9"
    if len(phone) == 10:
        return phone[2] in "6789"
    return False


def _valid_cpf(value: str) -> bool:
    cpf = _only_digits(value)
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for length in (9, 10):
        total = sum(int(cpf[index]) * (length + 1 - index) for index in range(length))
        digit = (total * 10) % 11
        if digit == 10:
            digit = 0
        if digit != int(cpf[length]):
            return False
    return True


def _validate_billing_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    allowed = {
        item.strip().rstrip("/")
        for item in os.getenv(
            "CORS_ORIGINS",
            "https://nba-props-scanner.onrender.com,https://nba-props-scanner-staging.onrender.com",
        ).split(",")
        if item.strip()
    }
    if not origin or origin.rstrip("/") not in allowed:
        raise HTTPException(status_code=403, detail="Origem não autorizada.")



@router.post("/billing/pending-checkout/cancel")
def cancel_pending_checkout(request: Request):
    """Cancel only the authenticated user's unpaid pending checkout before changing payment method."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")

    client = None
    user_id = int(user["id"])
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (user_id,))
                cursor.execute(
                    """
                    SELECT provider_checkout_id
                    FROM app_billing_checkouts
                    WHERE user_id = %s
                      AND status = 'pending'
                      AND created_at > NOW() - INTERVAL '24 hours'
                      AND (expires_at IS NULL OR expires_at > NOW())
                    ORDER BY created_at DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (user_id,),
                )
                row = cursor.fetchone()
                if not row or not row[0]:
                    raise HTTPException(
                        status_code=404,
                        detail="Não encontramos um checkout pendente válido para trocar a forma de pagamento.",
                    )
                checkout_id = str(row[0])
                client = AsaasClient()
                associated_payments = client.list_checkout_payments(checkout_id)
                if any(
                    str(payment.get("status") or "").upper()
                    in {"CONFIRMED", "RECEIVED"}
                    for payment in associated_payments
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Esse checkout já possui pagamento confirmado. Não é possível trocar a forma de pagamento.",
                    )

                # The provider cancellation is authoritative. Never create the
                # replacement subscription if Asaas does not confirm cancellation.
                client.cancel_checkout(checkout_id)
                cursor.execute(
                    """
                    UPDATE app_billing_checkouts
                    SET status = 'canceled', updated_at = NOW()
                    WHERE user_id = %s
                      AND provider_checkout_id = %s
                      AND status = 'pending'
                    """,
                    (user_id, checkout_id),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=409,
                        detail="O status do checkout mudou durante a operação. Atualize a tela antes de tentar novamente.",
                    )

        return {
            "ok": True,
            "status": "canceled",
            "message": "Checkout anterior cancelado. Agora você pode escolher outra forma de pagamento.",
        }
    except HTTPException:
        raise
    except AsaasConfigurationError:
        raise HTTPException(
            status_code=503, detail="Configuração do Asaas incompleta."
        ) from None
    except AsaasAPIError:
        raise HTTPException(
            status_code=502,
            detail="O Asaas não confirmou o cancelamento. Nenhuma nova cobrança foi criada; tente novamente em instantes.",
        ) from None
    finally:
        if client is not None:
            client.close()


@router.get("/billing/pending-payment")
def billing_pending_payment(request: Request):
    """Recover the authenticated user's latest unpaid Asaas subscription payment."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")

    client = None
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, provider_subscription_id, status, billing_type
                    FROM app_subscriptions
                    WHERE user_id = %s
                      AND status IN ('pending', 'overdue', 'active')
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (int(user["id"]),),
                )
                subscription = cursor.fetchone()
                if not subscription:
                    cursor.execute(
                        """
                        SELECT provider_checkout_id, checkout_url
                        FROM app_billing_checkouts
                        WHERE user_id = %s
                          AND status = 'pending'
                          AND created_at > NOW() - INTERVAL '24 hours'
                          AND (expires_at IS NULL OR expires_at > NOW())
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (int(user["id"]),),
                    )
                    pending_checkout = cursor.fetchone()
                    if pending_checkout:
                        checkout_id, checkout_url = pending_checkout
                        client = AsaasClient()
                        checkout_host = (
                            "https://sandbox.asaas.com"
                            if client.environment == "sandbox"
                            else "https://asaas.com"
                        )
                        # Rebuild from the provider ID so Sandbox/Production hosts
                        # cannot be mixed and never create a second checkout.
                        checkout_url = (
                            f"{checkout_host}/checkoutSession/show?id={checkout_id}"
                        )
                        return {
                            "ok": True,
                            "has_pending_payment": True,
                            "checkout_pending": True,
                            "checkout_url": checkout_url,
                            "payment": None,
                            "message": "Encontramos seu checkout ainda válido. Você pode continuar o pagamento no Asaas.",
                        }
                    return {
                        "ok": True,
                        "has_pending_payment": False,
                        "message": "Nenhuma cobrança ou checkout pendente foi encontrado.",
                    }

                local_subscription_id, provider_subscription_id, subscription_status, billing_type = subscription
                cursor.execute(
                    """
                    SELECT provider_payment_id, status, due_date, invoice_url,
                           bank_slip_url, pix_copy_paste, pix_qr_code_image,
                           pix_expires_at
                    FROM app_payments
                    WHERE user_id = %s AND subscription_id = %s
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (int(user["id"]), local_subscription_id),
                )
                saved_payment = cursor.fetchone()

        client = AsaasClient()
        payment = None
        payment_lookup_failed = False
        if saved_payment:
            try:
                payment = client.get_payment(str(saved_payment[0]))
            except AsaasAPIError as exc:
                payment_lookup_failed = True
                logger.warning(
                    "Asaas beneficiary payment lookup failed: error_type=%s http_status=%s",
                    type(exc).__name__, getattr(exc, "status_code", None),
                )
                payment = None

        if payment is None and provider_subscription_id:
            try:
                generated = client.list_subscription_payments(str(provider_subscription_id))
                if generated:
                    payment = generated[0]
            except AsaasAPIError:
                payment = None

        payment_confirmation_confirmed = False
        if payment is not None:
            logger.info(
                "Asaas beneficiary payment fetched: provider_status=%s billing_type=%s "
                "value_present=%s customer_present=%s subscription_present=%s payment_id_present=%s",
                str(payment.get("status") or "").upper(),
                str(payment.get("billingType") or "").upper(),
                payment.get("value") is not None,
                bool(payment.get("customer")),
                bool(payment.get("subscription")),
                bool(payment.get("id")),
            )
        if payment is None:
            if payment_lookup_failed:
                raise HTTPException(
                    status_code=503,
                    detail="Não foi possível confirmar a situação atual do pagamento diretamente no Asaas. Nenhuma alteração foi feita; tente novamente mais tarde.",
                )
            if not saved_payment:
                return {
                    "ok": True,
                    "has_pending_payment": True,
                    "payment": None,
                    "message": "Sua assinatura já existe e estamos aguardando o Asaas emitir a primeira cobrança. Use “Recuperar cobrança pendente” novamente em instantes.",
                }
            payment_details = {
                "status": saved_payment[1],
                "due_date": saved_payment[2].isoformat() if saved_payment[2] else None,
                "invoice_url": saved_payment[3],
                "bank_slip_url": saved_payment[4],
                "pix_copy_paste": saved_payment[5],
                "pix_qr_code_image": saved_payment[6],
                "pix_expires_at": saved_payment[7].isoformat() if saved_payment[7] else None,
            }
            provider_status = str(saved_payment[1] or "").upper()
        else:
            provider_status = str(payment.get("status") or "").upper()
            pix_details = None
            if str(payment.get("billingType") or billing_type).upper() == "BOLETO" and payment.get("id"):
                try:
                    pix_details = client.get_payment_pix_qr_code(str(payment["id"]))
                except AsaasAPIError:
                    pix_details = None

            payment_details = {
                "status": provider_status,
                "due_date": payment.get("dueDate"),
                "invoice_url": payment.get("invoiceUrl"),
                "bank_slip_url": payment.get("bankSlipUrl"),
                "pix_copy_paste": (pix_details or {}).get("payload") or (saved_payment[5] if saved_payment else None),
                "pix_qr_code_image": (pix_details or {}).get("encodedImage") or (saved_payment[6] if saved_payment else None),
                "pix_expires_at": (pix_details or {}).get("expirationDate") or (saved_payment[7].isoformat() if saved_payment and saved_payment[7] else None),
            }
            if payment.get("id") and provider_status in {"CONFIRMED", "RECEIVED"}:
                # The status endpoint is also a recovery path: never leave a paid
                # Asaas charge waiting for a webhook that may have been reviewed.
                with _get_database_connection() as connection:
                    with connection.cursor() as cursor:
                        outcome = reconcile_authenticated_payment(
                            cursor,
                            str(payment["id"]),
                            int(user["id"]),
                            int(local_subscription_id),
                            client,
                        )
                payment_confirmation_confirmed = (
                    outcome.get("status") == "processed"
                    and outcome.get("financial_payment_confirmed") is True
                    and outcome.get("access_granted") is True
                )
                logger.info(
                    "Asaas beneficiary reconciliation outcome: status=%s financial_payment_confirmed=%s access_granted=%s",
                    outcome.get("status"),
                    outcome.get("financial_payment_confirmed"),
                    outcome.get("access_granted"),
                )
                if payment_confirmation_confirmed:
                    subscription_status = "active"
            else:
                payment_confirmation_confirmed = False

            if payment.get("id"):
                with _get_database_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            INSERT INTO app_payments
                                (subscription_id, user_id, provider_payment_id,
                                 external_reference, billing_type, amount, status,
                                 due_date, invoice_url, bank_slip_url,
                                 pix_copy_paste, pix_qr_code_image, pix_expires_at)
                            VALUES (%s, %s, %s, %s, 'BOLETO', %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (provider_payment_id) DO UPDATE SET
                                status = EXCLUDED.status,
                                due_date = EXCLUDED.due_date,
                                invoice_url = COALESCE(EXCLUDED.invoice_url, app_payments.invoice_url),
                                bank_slip_url = COALESCE(EXCLUDED.bank_slip_url, app_payments.bank_slip_url),
                                pix_copy_paste = COALESCE(EXCLUDED.pix_copy_paste, app_payments.pix_copy_paste),
                                pix_qr_code_image = COALESCE(EXCLUDED.pix_qr_code_image, app_payments.pix_qr_code_image),
                                pix_expires_at = COALESCE(EXCLUDED.pix_expires_at, app_payments.pix_expires_at),
                                updated_at = NOW()
                            """,
                            (
                                local_subscription_id, int(user["id"]), payment["id"],
                                payment.get("externalReference"), payment.get("value") or PLAN_AMOUNT,
                                provider_status or "PENDING", payment.get("dueDate"),
                                payment.get("invoiceUrl"), payment.get("bankSlipUrl"),
                                payment_details["pix_copy_paste"], payment_details["pix_qr_code_image"],
                                payment_details["pix_expires_at"],
                            ),
                        )

        pending_statuses = {"PENDING", "OVERDUE", "AWAITING_RISK_ANALYSIS"}
        has_pending_payment = provider_status in pending_statuses
        return {
            "ok": True,
            "has_pending_payment": has_pending_payment,
            "subscription_in_progress": True,
            "subscription_status": subscription_status,
            "access_granted": payment_confirmation_confirmed,
            "payment": payment_details if has_pending_payment else None,
            "message": (
                "Encontramos sua cobrança pendente. Você pode retomar o pagamento abaixo."
                if has_pending_payment else
                "Pagamento confirmado pelo Asaas. Seu acesso está liberado."
                if payment_confirmation_confirmed else
                "O Asaas identificou uma atualização no pagamento. Estamos concluindo a conferência para liberar o acesso."
                if provider_status in {"CONFIRMED", "RECEIVED"} else
                "A cobrança não está mais pendente. Consulte a situação da assinatura para verificar o pagamento."
            ),
        }
    except HTTPException:
        raise
    except AsaasConfigurationError:
        raise HTTPException(status_code=503, detail="Configuração do Asaas incompleta.") from None
    except Exception as exc:
        logger.error(
            "Asaas beneficiary payment reconciliation failed: error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(status_code=503, detail="Não foi possível recuperar a cobrança agora.") from None
    finally:
        if client is not None:
            client.close()


@router.get("/billing/customer/status")
def billing_customer_status(request: Request):
    """Return whether the authenticated user already has an Asaas customer link."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT 1
                    FROM app_billing_customers
                    WHERE user_id = %s AND provider = 'asaas'
                    LIMIT 1
                    """,
                    (int(user["id"]),),
                )
                registered = cursor.fetchone() is not None
                cursor.execute(
                    """
                    SELECT status, valid_until,
                           (status = 'active' AND valid_until > NOW())
                    FROM app_user_entitlements
                    WHERE user_id = %s
                    """,
                    (int(user["id"]),),
                )
                entitlement = cursor.fetchone()
                access_active = bool(entitlement and entitlement[2])
            trial = get_trial_status(connection, int(user["id"]))
        return {
            "ok": True,
            "registered": registered,
            "access_active": access_active,
            "trial_eligible": trial["eligible"],
            "trial_active": trial["active"],
            "trial_expired": trial["expired"],
            "trial_started_at": trial["started_at"],
            "trial_expires_at": trial["expires_at"],
            "trial_days_remaining": trial["days_remaining"],
            "billing_access_enforced": os.getenv("BILLING_ACCESS_ENFORCEMENT", "false").lower() == "true",
            "access_until": entitlement[1].isoformat() if entitlement and entitlement[1] else None,
            "message": (
                "Assinatura ativa. Seu acesso está liberado."
                if access_active else
                "Teste gratuito ativo. Seu acesso está liberado."
                if trial["active"] else
                "Seu período gratuito terminou. Escolha um plano para continuar."
                if trial["expired"] else
                "Cadastro financeiro já vinculado à sua conta."
                if registered else "Cadastro financeiro ainda não realizado."
            ),
        }
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível consultar o cadastro financeiro agora.",
        ) from None


@router.get("/internal/billing/asaas-webhook-diagnostic")
def asaas_webhook_diagnostic(x_admin_key: str | None = Header(default=None)):
    """Read-only, payload-free webhook diagnostics restricted to the admin key."""
    configured_key = os.getenv("ADMIN_API_KEY")
    if not configured_key:
        raise HTTPException(
            status_code=503, detail="Autenticação administrativa não configurada."
        )
    if not x_admin_key or not secrets.compare_digest(x_admin_key, configured_key):
        raise HTTPException(status_code=401, detail="Acesso não autorizado.")

    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*), MIN(received_at), MAX(received_at)
                    FROM app_asaas_webhook_events
                    """
                )
                total_row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT event_type, processing_status, COUNT(*)
                    FROM app_asaas_webhook_events
                    GROUP BY event_type, processing_status
                    ORDER BY event_type, processing_status
                    """
                )
                grouped = [
                    {
                        "event_type": row[0],
                        "processing_status": row[1],
                        "count": row[2],
                    }
                    for row in cursor.fetchall()
                ]
                cursor.execute(
                    """
                    SELECT provider_event_id, event_type, processing_status,
                           attempts, received_at, processed_at
                    FROM app_asaas_webhook_events
                    ORDER BY received_at DESC
                    LIMIT 20
                    """
                )
                recent = [
                    {
                        "event_id": row[0],
                        "event_type": row[1],
                        "processing_status": row[2],
                        "attempts": row[3],
                        "received_at": row[4].isoformat() if row[4] else None,
                        "processed_at": row[5].isoformat() if row[5] else None,
                    }
                    for row in cursor.fetchall()
                ]
        return {
            "ok": True,
            "read_only": True,
            "payloads_exposed": False,
            "total_events": total_row[0] or 0,
            "first_received_at": total_row[1].isoformat() if total_row[1] else None,
            "last_received_at": total_row[2].isoformat() if total_row[2] else None,
            "by_event_and_status": grouped,
            "recent_events": recent,
            "message": "Consulta somente leitura; payloads e dados financeiros não são exibidos.",
        }
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível consultar os eventos do webhook agora.",
        ) from None


@router.get("/internal/billing/asaas-checkout-diagnostic")
def asaas_checkout_diagnostic(x_admin_key: str | None = Header(default=None)):
    """Read-only staging diagnostic for payments associated with the latest local Checkout."""
    configured_key = os.getenv("ADMIN_API_KEY")
    if not configured_key:
        raise HTTPException(
            status_code=503, detail="Autenticação administrativa não configurada."
        )
    if not x_admin_key or not secrets.compare_digest(x_admin_key, configured_key):
        raise HTTPException(status_code=401, detail="Acesso não autorizado.")

    staging_url = "https://nba-props-scanner-staging.onrender.com"
    if (
        os.getenv("ASAAS_ENVIRONMENT", "").lower() != "sandbox"
        or os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/") != staging_url
    ):
        raise HTTPException(
            status_code=404, detail="Diagnóstico disponível somente no staging Sandbox."
        )

    client = None
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT provider_checkout_id, status, created_at, checkout_url
                    FROM app_billing_checkouts
                    ORDER BY created_at DESC
                    LIMIT 1
                    """
                )
                checkout = cursor.fetchone()
                checkout_event = None
                if checkout and checkout[0]:
                    cursor.execute(
                        """
                        SELECT event_type,
                               payload #>> '{checkout,status}' AS checkout_status,
                               received_at
                        FROM app_asaas_webhook_events
                        WHERE event_type IN (
                            'CHECKOUT_CREATED',
                            'CHECKOUT_PAID',
                            'CHECKOUT_CANCELED',
                            'CHECKOUT_EXPIRED'
                        )
                          AND payload #>> '{checkout,id}' = %s
                        ORDER BY received_at DESC, id DESC
                        LIMIT 1
                        """,
                        (str(checkout[0]),),
                    )
                    checkout_event = cursor.fetchone()

        if not checkout or not checkout[0]:
            return {
                "ok": True,
                "read_only": True,
                "local_checkout_found": False,
                "provider_payment_count": 0,
                "payments": [],
                "message": "Nenhum checkout local foi encontrado para consultar.",
            }

        stored_checkout_url = str(checkout[3] or "")
        parsed_checkout_url = urlparse(stored_checkout_url)
        stored_url_ids = parse_qs(parsed_checkout_url.query).get("id", [])
        stored_url_id_matches = bool(
            len(stored_url_ids) == 1
            and secrets.compare_digest(stored_url_ids[0], str(checkout[0]))
        )
        expected_checkout_url = (
            "https://asaas.com/checkoutSession/show?id=" + str(checkout[0])
        )
        stored_url_matches_expected = secrets.compare_digest(
            stored_checkout_url, expected_checkout_url
        )

        client = AsaasClient()
        provider_payments = client.list_checkout_payments(str(checkout[0]))
        safe_payments = [
            {
                "status": str(payment.get("status") or "")[:40] or None,
                "billing_type": str(payment.get("billingType") or "")[:40] or None,
                "value": str(payment.get("value")) if payment.get("value") is not None else None,
                "date_created": payment.get("dateCreated"),
                "due_date": payment.get("dueDate"),
                "has_subscription": bool(payment.get("subscription")),
            }
            for payment in provider_payments[:100]
        ]
        return {
            "ok": True,
            "read_only": True,
            "environment": "sandbox",
            "local_checkout_found": True,
            "local_checkout_status": checkout[1],
            "local_checkout_created_at": checkout[2].isoformat() if checkout[2] else None,
            "stored_checkout_url_host": parsed_checkout_url.hostname or None,
            "stored_checkout_url_path": parsed_checkout_url.path or None,
            "stored_checkout_url_has_id": len(stored_url_ids) == 1 and bool(stored_url_ids[0]),
            "stored_checkout_url_id_matches_provider_id": stored_url_id_matches,
            "stored_checkout_url_matches_expected_format": stored_url_matches_expected,
            "provider_payment_count": len(provider_payments),
            "payments": safe_payments,
            "provider_checkout_status": (
                str(checkout_event[1])[:40]
                if checkout_event and checkout_event[1]
                else None
            ),
            "checkout_status_source": (
                "asaas_webhook_payload" if checkout_event and checkout_event[1]
                else "unavailable"
            ),
            "checkout_status_event": checkout_event[0] if checkout_event else None,
            "checkout_status_received_at": (
                checkout_event[2].isoformat()
                if checkout_event and checkout_event[2]
                else None
            ),
            "checkout_session_status_available": bool(
                checkout_event and checkout_event[1]
            ),
            "message": (
                "Consulta somente leitura. O status do Checkout é obtido do evento "
                "mais recente recebido do Asaas para esta sessão; a listagem de cobranças "
                "é apresentada separadamente."
            ),
        }
    except AsaasConfigurationError:
        raise HTTPException(
            status_code=503, detail="Configuração do Asaas incompleta."
        ) from None
    except AsaasAPIError:
        raise HTTPException(
            status_code=502,
            detail="Não foi possível consultar as cobranças associadas ao Checkout no Asaas Sandbox.",
        ) from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível concluir o diagnóstico do Checkout agora.",
        ) from None
    finally:
        if client is not None:
            client.close()


@router.get("/billing/account/diagnostic")
def billing_account_diagnostic(request: Request):
    """Read-only billing status for the authenticated account; never calls Asaas."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")

    user_id = int(user["id"])
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT status, billing_type, amount, cycle,
                           next_due_date, created_at, updated_at, canceled_at
                    FROM app_subscriptions
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT 10
                    """,
                    (user_id,),
                )
                subscriptions = [
                    {
                        "status": row[0],
                        "billing_type": row[1],
                        "amount": str(row[2]) if row[2] is not None else None,
                        "cycle": row[3],
                        "next_due_date": row[4].isoformat() if row[4] else None,
                        "created_at": row[5].isoformat() if row[5] else None,
                        "updated_at": row[6].isoformat() if row[6] else None,
                        "canceled_at": row[7].isoformat() if row[7] else None,
                    }
                    for row in cursor.fetchall()
                ]

                cursor.execute(
                    """
                    SELECT status, expires_at, created_at, updated_at
                    FROM app_billing_checkouts
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT 10
                    """,
                    (user_id,),
                )
                checkouts = [
                    {
                        "status": row[0],
                        "expires_at": row[1].isoformat() if row[1] else None,
                        "created_at": row[2].isoformat() if row[2] else None,
                        "updated_at": row[3].isoformat() if row[3] else None,
                    }
                    for row in cursor.fetchall()
                ]

                cursor.execute(
                    """
                    SELECT status, billing_type, amount, due_date,
                           confirmed_at, received_at, created_at
                    FROM app_payments
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT 10
                    """,
                    (user_id,),
                )
                payments = [
                    {
                        "status": row[0],
                        "billing_type": row[1],
                        "amount": str(row[2]) if row[2] is not None else None,
                        "due_date": row[3].isoformat() if row[3] else None,
                        "confirmed_at": row[4].isoformat() if row[4] else None,
                        "received_at": row[5].isoformat() if row[5] else None,
                        "created_at": row[6].isoformat() if row[6] else None,
                    }
                    for row in cursor.fetchall()
                ]

                cursor.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM app_billing_customers
                        WHERE user_id = %s AND provider = 'asaas'
                    )
                    """,
                    (user_id,),
                )
                customer_registered = bool(cursor.fetchone()[0])

                cursor.execute(
                    """
                    SELECT status, valid_until, provider_subscription_id,
                           provider_payment_id
                    FROM app_user_entitlements
                    WHERE user_id = %s
                    """,
                    (user_id,),
                )
                entitlement_row = cursor.fetchone()
                entitlement = {
                    "status": entitlement_row[0],
                    "valid_until": entitlement_row[1].isoformat() if entitlement_row[1] else None,
                    "provider_subscription_linked": bool(entitlement_row[2]),
                    "provider_payment_linked": bool(entitlement_row[3]),
                } if entitlement_row else None

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM app_subscriptions
                    WHERE user_id = %s AND status IN ('pending', 'active', 'overdue')
                    """,
                    (user_id,),
                )
                blocking_subscription_count = int(cursor.fetchone()[0])

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM app_billing_checkouts
                    WHERE user_id = %s AND status = 'pending'
                    """,
                    (user_id,),
                )
                pending_checkout_count = int(cursor.fetchone()[0])

        return {
            "ok": True,
            "read_only": True,
            "provider_customer_registered": customer_registered,
            "entitlement": entitlement,
            "subscription_count_returned": len(subscriptions),
            "blocking_subscription_count": blocking_subscription_count,
            "pending_checkout_count": pending_checkout_count,
            "subscriptions": subscriptions,
            "checkouts": checkouts,
            "payments": payments,
            "message": "Consulta somente leitura. Nenhum dado financeiro foi alterado.",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível consultar o estado financeiro da conta agora.",
        ) from None


class BillingTestReconcileRequest(BaseModel):
    confirmation: str = Field(pattern="^CANCELAR_REGISTRO_DE_TESTE$")


@router.post("/billing/account/reconcile-test-records")
def reconcile_test_billing_records(
    payload: BillingTestReconcileRequest,
    request: Request,
):
    """Cancel only the exact unpaid staging test records for the authenticated account."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")
    if payload.confirmation != "CANCELAR_REGISTRO_DE_TESTE":
        raise HTTPException(status_code=400, detail="Confirmação inválida.")

    user_id = int(user["id"])
    # Exact timestamp from the read-only diagnostic, plus amount/type/due date,
    # prevents touching any later legitimate subscription or payment.
    test_created_at = "2026-12-04T17:52:52.876995+00:00"
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (user_id,))
                cursor.execute(
                    """
                    SELECT id
                    FROM app_subscriptions
                    WHERE user_id = %s
                      AND status = 'pending'
                      AND billing_type = 'BOLETO'
                      AND amount = 34.90
                      AND cycle = 'MONTHLY'
                      AND next_due_date = DATE '2026-12-05'
                      AND created_at = %s::timestamptz
                    FOR UPDATE
                    """,
                    (user_id, test_created_at),
                )
                subscriptions = cursor.fetchall()
                if len(subscriptions) != 1:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "A conciliação foi interrompida: o registro de teste não "
                            "corresponde exatamente ao diagnóstico anterior. Nenhum dado foi alterado."
                        ),
                    )
                subscription_id = subscriptions[0][0]

                cursor.execute(
                    """
                    SELECT id
                    FROM app_payments
                    WHERE user_id = %s
                      AND subscription_id = %s
                      AND status = 'PENDING'
                      AND billing_type = 'BOLETO'
                      AND amount = 34.90
                      AND due_date = DATE '2026-12-05'
                      AND created_at = %s::timestamptz
                    FOR UPDATE
                    """,
                    (user_id, subscription_id, test_created_at),
                )
                payments = cursor.fetchall()
                if len(payments) != 1:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "A conciliação foi interrompida: a cobrança não corresponde "
                            "exatamente ao registro de teste. Nenhum dado foi alterado."
                        ),
                    )
                payment_id = payments[0][0]

                cursor.execute(
                    """
                    UPDATE app_subscriptions
                    SET status = 'canceled',
                        canceled_at = NOW(),
                        updated_at = NOW()
                    WHERE id = %s AND user_id = %s AND status = 'pending'
                    """,
                    (subscription_id, user_id),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=409,
                        detail="A assinatura mudou durante a conciliação. Nenhum resultado foi confirmado.",
                    )

                cursor.execute(
                    """
                    UPDATE app_payments
                    SET status = 'CANCELLED',
                        updated_at = NOW()
                    WHERE id = %s AND user_id = %s AND subscription_id = %s
                      AND status = 'PENDING'
                    """,
                    (payment_id, user_id, subscription_id),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=409,
                        detail="A cobrança mudou durante a conciliação. A transação foi revertida.",
                    )

        return {
            "ok": True,
            "read_only": False,
            "subscription_status": "canceled",
            "payment_status": "CANCELLED",
            "records_updated": 2,
            "history_preserved": True,
            "message": "Registros locais da contratação de teste cancelados; histórico preservado.",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível conciliar os registros financeiros de teste.",
        ) from None


@router.post("/billing/account/reconcile-second-test-records")
def reconcile_second_test_billing_records(
    payload: BillingTestReconcileRequest,
    request: Request,
):
    """Cancel only the exact second unpaid staging boleto test records."""
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")
    if payload.confirmation != "CANCELAR_REGISTRO_DE_TESTE":
        raise HTTPException(status_code=400, detail="Confirmação inválida.")

    user_id = int(user["id"])
    # Exact values from the second read-only diagnostic. This route is
    # intentionally narrow and does not call the Asaas API.
    test_created_at = "2026-12-04T19:09:01.344016+00:00"
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (user_id,))
                cursor.execute(
                    """
                    SELECT id
                    FROM app_subscriptions
                    WHERE user_id = %s
                      AND status = 'pending'
                      AND billing_type = 'BOLETO'
                      AND amount = 34.90
                      AND cycle = 'MONTHLY'
                      AND next_due_date = DATE '2026-12-05'
                      AND created_at = %s::timestamptz
                    FOR UPDATE
                    """,
                    (user_id, test_created_at),
                )
                subscriptions = cursor.fetchall()
                if len(subscriptions) != 1:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Conciliação interrompida: a segunda assinatura de teste "
                            "não corresponde exatamente ao diagnóstico. Nenhum dado foi alterado."
                        ),
                    )
                subscription_id = subscriptions[0][0]

                cursor.execute(
                    """
                    SELECT id
                    FROM app_payments
                    WHERE user_id = %s
                      AND subscription_id = %s
                      AND status = 'PENDING'
                      AND billing_type = 'BOLETO'
                      AND amount = 34.90
                      AND due_date = DATE '2026-12-05'
                      AND created_at = %s::timestamptz
                    FOR UPDATE
                    """,
                    (user_id, subscription_id, test_created_at),
                )
                payments = cursor.fetchall()
                if len(payments) != 1:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Conciliação interrompida: a segunda cobrança não "
                            "corresponde exatamente à assinatura de teste. Nenhum dado foi alterado."
                        ),
                    )
                payment_id = payments[0][0]

                cursor.execute(
                    """
                    UPDATE app_subscriptions
                    SET status = 'canceled',
                        canceled_at = NOW(),
                        updated_at = NOW()
                    WHERE id = %s AND user_id = %s AND status = 'pending'
                    """,
                    (subscription_id, user_id),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=409,
                        detail="A assinatura mudou durante a conciliação. Nenhuma alteração foi confirmada.",
                    )

                cursor.execute(
                    """
                    UPDATE app_payments
                    SET status = 'CANCELLED',
                        updated_at = NOW()
                    WHERE id = %s AND user_id = %s
                      AND subscription_id = %s AND status = 'PENDING'
                    """,
                    (payment_id, user_id, subscription_id),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        status_code=409,
                        detail="A cobrança mudou durante a conciliação. A transação foi revertida.",
                    )

        return {
            "ok": True,
            "read_only": False,
            "subscription_status": "canceled",
            "payment_status": "CANCELLED",
            "records_updated": 2,
            "history_preserved": True,
            "message": "Segundo registro local da contratação de teste cancelado; histórico preservado.",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível conciliar o segundo registro financeiro de teste.",
        ) from None


@router.post("/billing/customer")
def register_billing_customer(
    profile: BillingCustomerProfile,
    request: Request,
):
    """Create/link the authenticated user's Asaas customer; never creates a charge."""
    _validate_billing_origin(request)
    user = getattr(request.state, "customer", None)
    if not user or not user.get("id") or not user.get("email"):
        raise HTTPException(status_code=401, detail="Entre na sua conta para continuar.")

    name = " ".join(profile.name.split())
    cpf = _only_digits(profile.cpf)
    phone = normalize_brazilian_mobile_phone(profile.phone)
    address = " ".join(profile.address.split())
    address_number = " ".join(profile.addressNumber.split())
    postal_code = _only_digits(profile.postalCode)
    province = " ".join(profile.province.split())
    city = " ".join(profile.city.split())
    if len(name) < 3:
        raise HTTPException(status_code=422, detail="Informe seu nome completo.")
    if not all(character.isdigit() or character in " .-" for character in profile.cpf):
        raise HTTPException(status_code=422, detail="CPF inválido.")
    if not all(character.isdigit() or character in " ()+.-" for character in profile.phone):
        raise HTTPException(status_code=422, detail="Telefone inválido. Informe DDD e número.")
    if not _valid_cpf(cpf):
        raise HTTPException(status_code=422, detail="CPF inválido.")
    if not is_valid_brazilian_mobile_phone(phone):
        raise HTTPException(
            status_code=422,
            detail="Celular inválido. Informe um número móvel com DDD, incluindo o nono dígito quando aplicável.",
        )
    if len(address) < 3 or not address_number:
        raise HTTPException(status_code=422, detail="Informe o endereço e o número.")
    if len(postal_code) != 8:
        raise HTTPException(status_code=422, detail="CEP inválido. Informe os 8 dígitos.")
    if len(province) < 2 or len(city) < 2:
        raise HTTPException(status_code=422, detail="Informe bairro e cidade.")

    client = None
    try:
        client = AsaasClient()
        user_id = int(user["id"])
        external_reference = f"nba-props-user-{user_id}"

        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                # Serialize requests for the same user to avoid duplicate customers.
                cursor.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (user_id,))
                cursor.execute(
                    """
                    SELECT provider_customer_id
                    FROM app_billing_customers
                    WHERE user_id = %s AND provider = 'asaas'
                    """,
                    (user_id,),
                )
                existing = cursor.fetchone()
                profile_payload = {
                    "name": name,
                    "cpfCnpj": cpf,
                    "email": user["email"],
                    "mobilePhone": phone,
                    "address": address,
                    "addressNumber": address_number,
                    "postalCode": postal_code,
                    "province": province,
                    "city": city,
                    "externalReference": external_reference,
                }
                if existing:
                    customer_id = existing[0]
                    asaas_customer = client.update_customer(
                        customer_id, profile_payload
                    )
                    registration_status = "updated"
                else:
                    asaas_customer = client.find_customer_by_external_reference(
                        external_reference
                    )
                    if asaas_customer:
                        asaas_customer = client.update_customer(
                            asaas_customer["id"], profile_payload
                        )
                        registration_status = "updated"
                    else:
                        asaas_customer = client.create_customer(profile_payload)
                        registration_status = "created"
                    customer_id = asaas_customer["id"]
                cursor.execute(
                    """
                    INSERT INTO app_billing_customers
                        (user_id, provider, provider_customer_id)
                    VALUES (%s, 'asaas', %s)
                    ON CONFLICT (user_id) DO NOTHING
                    RETURNING provider_customer_id
                    """,
                    (user_id, customer_id),
                )
                saved = cursor.fetchone()
                if not saved:
                    cursor.execute(
                        """
                        SELECT provider_customer_id
                        FROM app_billing_customers
                        WHERE user_id = %s
                        """,
                        (user_id,),
                    )
                    saved = cursor.fetchone()
                if not saved:
                    raise RuntimeError("Não foi possível persistir o vínculo financeiro.")

        return {
            "ok": True,
            "status": registration_status,
            "customer_id": saved[0],
            "message": (
                "Endereço e dados financeiros atualizados no Asaas."
                if registration_status == "updated"
                else "Cadastro financeiro criado e vinculado à sua conta."
            ),
        }
    except AsaasConfigurationError:
        raise HTTPException(
            status_code=503, detail="Configuração do Asaas incompleta."
        ) from None
    except AsaasAPIError:
        raise HTTPException(
            status_code=502, detail="Não foi possível concluir o cadastro no Asaas."
        ) from None
    except HTTPException:
        raise
    except Exception:
        # Never log profile fields (including CPF and phone).
        raise HTTPException(
            status_code=503, detail="Não foi possível salvar o cadastro financeiro agora."
        ) from None
    finally:
        if client is not None:
            client.close()


@router.post("/internal/billing/asaas-webhook-self-test")
def asaas_webhook_self_test(x_admin_key: str | None = Header(default=None)):
    """Staging-only synthetic test for webhook-token configuration and DB idempotency."""
    configured_admin_key = os.getenv("ADMIN_API_KEY", "")
    if not configured_admin_key:
        raise HTTPException(
            status_code=503, detail="Autenticação administrativa não configurada."
        )
    if not x_admin_key or not secrets.compare_digest(
        x_admin_key, configured_admin_key
    ):
        raise HTTPException(status_code=401, detail="Acesso não autorizado.")

    staging_url = "https://nba-props-scanner-staging.onrender.com"
    if (
        os.getenv("ASAAS_WEBHOOK_SELF_TEST_ENABLED", "").lower() != "true"
        or os.getenv("ASAAS_ENVIRONMENT", "sandbox").lower() != "sandbox"
        or os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/") != staging_url
    ):
        raise HTTPException(
            status_code=404, detail="Teste indisponível neste ambiente."
        )

    configured_token = os.getenv("ASAAS_WEBHOOK_TOKEN", "")
    if (
        len(configured_token) < 32
        or len(configured_token) > 255
        or any(character.isspace() for character in configured_token)
    ):
        raise HTTPException(
            status_code=503,
            detail="Configuração do token do webhook inválida.",
        )

    event_id = "local-self-test-" + secrets.token_hex(16)
    payload = {
        "id": event_id,
        "event": "LOCAL_WEBHOOK_SELF_TEST",
        "test": True,
    }

    def persist_event() -> bool:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO app_asaas_webhook_events
                        (provider_event_id, event_type, payload, processing_status)
                    VALUES (%s, %s, %s::jsonb, 'pending')
                    ON CONFLICT (provider_event_id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        event_id,
                        payload["event"],
                        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    ),
                )
                return cursor.fetchone() is not None

    try:
        first_inserted = persist_event()
        second_inserted = persist_event()
        if not first_inserted or second_inserted:
            raise RuntimeError("Resultado inesperado no teste de idempotência.")
        return {
            "ok": True,
            "read_only": False,
            "synthetic_event": True,
            "token_configuration": "valid_format",
            "first_inserted": first_inserted,
            "duplicate_rejected": not second_inserted,
            "financial_records_changed": False,
            "access_granted": False,
            "event_id": event_id,
            "message": (
                "Teste interno concluído: configuração do token válida e evento "
                "sintético gravado uma única vez. A entrega externa do Asaas "
                "ainda precisa ser confirmada por um evento real."
            ),
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível concluir o teste interno do webhook.",
        ) from None

def _validate_webhook_processor_admin(x_admin_key: str | None) -> None:
    configured_key = os.getenv("ADMIN_API_KEY")
    if not configured_key:
        raise HTTPException(
            status_code=503, detail="Autenticação administrativa não configurada."
        )
    if not x_admin_key or not secrets.compare_digest(x_admin_key, configured_key):
        raise HTTPException(status_code=401, detail="Acesso não autorizado.")
    if os.getenv("ASAAS_WEBHOOK_PROCESSOR_ENABLED", "").lower() != "true":
        raise HTTPException(status_code=403, detail="Processador não habilitado.")

    environment = os.getenv("ASAAS_ENVIRONMENT", "").lower()
    external_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    allowed_targets = {
        ("sandbox", "https://nba-props-scanner-staging.onrender.com"),
        ("production", "https://nba-props-scanner.onrender.com"),
    }
    if (environment, external_url) not in allowed_targets:
        raise HTTPException(status_code=403, detail="Ambiente de faturamento não autorizado.")


@router.post("/internal/billing/asaas-webhook-process")
def process_asaas_webhook_queue(
    limit: int = 25,
    x_admin_key: str | None = Header(default=None),
):
    """Manually reconcile a bounded webhook batch in an explicitly matched environment."""
    _validate_webhook_processor_admin(x_admin_key)
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="O limite deve ficar entre 1 e 100.")
    try:
        with _get_database_connection() as connection:
            result = process_pending_webhook_events(connection, limit=limit)
        with _get_database_connection() as connection:
            ga4_result = process_pending_ga4_purchase_events(connection, limit=limit)
        return {**result, "ga4": ga4_result}
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível processar a fila de webhooks agora.",
        ) from None


@router.post("/internal/billing/asaas-ga4-purchase-process")
def process_asaas_ga4_purchase_queue(
    limit: int = 25,
    x_admin_key: str | None = Header(default=None),
):
    """Drain only the GA4 purchase outbox; never reconcile Asaas webhooks here."""
    _validate_webhook_processor_admin(x_admin_key)
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="O limite deve ficar entre 1 e 100.")
    try:
        with _get_database_connection() as connection:
            result = process_pending_ga4_purchase_events(connection, limit=limit)
        return {"ok": True, **result}
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível processar a fila de compras do GA4 agora.",
        ) from None


@router.post("/internal/billing/asaas-webhook-retry-failed")
def retry_failed_asaas_webhook_events(
    limit: int = 25,
    x_admin_key: str | None = Header(default=None),
):
    """Requeue only failed events for an explicit, audited administrative retry."""
    _validate_webhook_processor_admin(x_admin_key)
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="O limite deve ficar entre 1 e 100.")
    try:
        with _get_database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    WITH picked AS (
                        SELECT id
                        FROM app_asaas_webhook_events
                        WHERE processing_status = 'failed'
                        ORDER BY received_at, id
                        LIMIT %s
                        FOR UPDATE SKIP LOCKED
                    )
                    UPDATE app_asaas_webhook_events AS events
                    SET processing_status = 'pending',
                        processed_at = NULL,
                        last_error = NULL
                    FROM picked
                    WHERE events.id = picked.id
                    RETURNING events.id
                    """,
                    (limit,),
                )
                retried_count = len(cursor.fetchall())
            result = process_pending_webhook_events(connection, limit=limit)
        with _get_database_connection() as connection:
            ga4_result = process_pending_ga4_purchase_events(connection, limit=limit)
        return {"ok": True, "retried_count": retried_count, **result, "ga4": ga4_result}
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível reprocessar os eventos com falha.",
        ) from None
