"""Asaas connectivity diagnostics and authenticated billing-customer routes."""
from __future__ import annotations

import os
import secrets

import psycopg

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.asaas_client import (
    AsaasAPIError,
    AsaasClient,
    AsaasConfigurationError,
)

router = APIRouter()


def _get_database_connection():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("Banco de dados não configurado.")
    return psycopg.connect(database_url, connect_timeout=10)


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


class BillingCustomerProfile(BaseModel):
    name: str = Field(min_length=3, max_length=100)
    cpf: str = Field(min_length=11, max_length=14)
    phone: str = Field(min_length=10, max_length=16)


def _only_digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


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
        return {
            "ok": True,
            "registered": registered,
            "message": (
                "Cadastro financeiro já vinculado à sua conta."
                if registered else "Cadastro financeiro ainda não realizado."
            ),
        }
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Não foi possível consultar o cadastro financeiro agora.",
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
    phone = _only_digits(profile.phone)
    if len(name) < 3:
        raise HTTPException(status_code=422, detail="Informe seu nome completo.")
    if not all(character.isdigit() or character in " .-" for character in profile.cpf):
        raise HTTPException(status_code=422, detail="CPF inválido.")
    if not all(character.isdigit() or character in " ()+.-" for character in profile.phone):
        raise HTTPException(status_code=422, detail="Telefone inválido. Informe DDD e número.")
    if not _valid_cpf(cpf):
        raise HTTPException(status_code=422, detail="CPF inválido.")
    if len(phone) not in (10, 11):
        raise HTTPException(status_code=422, detail="Telefone inválido. Informe DDD e número.")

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
                if existing:
                    return {
                        "ok": True,
                        "status": "already_registered",
                        "customer_id": existing[0],
                        "message": "Cadastro financeiro já vinculado à sua conta.",
                    }

                asaas_customer = client.find_customer_by_external_reference(
                    external_reference
                )
                if not asaas_customer:
                    asaas_customer = client.create_customer(
                        {
                            "name": name,
                            "cpfCnpj": cpf,
                            "email": user["email"],
                            "mobilePhone": phone,
                            "externalReference": external_reference,
                        }
                    )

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
            "status": "created",
            "customer_id": saved[0],
            "message": "Cadastro financeiro criado e vinculado à sua conta.",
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
