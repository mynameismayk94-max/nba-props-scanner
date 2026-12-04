"""Admin-only, read-only Asaas connectivity check."""
from __future__ import annotations

import os
import secrets

from fastapi import APIRouter, Header, HTTPException

from app.asaas_client import (
    AsaasAPIError,
    AsaasClient,
    AsaasConfigurationError,
)

router = APIRouter()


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
    except AsaasAPIError as exc:
        status_code = 502 if exc.status_code == 0 else 502
        raise HTTPException(
            status_code=status_code,
            detail="Não foi possível validar a conexão com o Asaas.",
        ) from None
    finally:
        if client is not None:
            client.close()
