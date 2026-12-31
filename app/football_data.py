"""Client isolado para a Football API (Premier League).

Não é importado pelo app principal nesta etapa. A chave é lida apenas do
ambiente e nunca incluída em URLs, logs ou mensagens de erro.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import urljoin

import requests


API_BASE_URL = "https://api.footballapi.org/v1/"
COMPETITION = "premier-league"
SEASON_START_YEAR = 2026
SEASON_START_DATE = "2026-07-01"
SEASON_END_DATE = "2027-06-30"
DEFAULT_TIMEOUT_SECONDS = 20
MAX_PAGES_PER_LIST = 5


class FootballApiError(RuntimeError):
    """Erro seguro da API, sem incluir credenciais."""


class FootballApiClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        session: requests.Session | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.api_key = (api_key or os.getenv("FOOTBALL_API_KEY") or "").strip()
        if not self.api_key:
            raise FootballApiError("FOOTBALL_API_KEY não configurada.")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.request_count = 0

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = urljoin(API_BASE_URL, path.lstrip("/"))
        response = None
        for attempt in range(3):
            try:
                response = self.session.get(
                    url,
                    params=params or {},
                    headers={"X-API-Key": self.api_key, "Accept": "application/json"},
                    timeout=self.timeout,
                )
                self.request_count += 1
            except requests.RequestException as exc:
                raise FootballApiError(
                    f"Falha de rede na Football API ({type(exc).__name__})."
                ) from None

            if response.status_code != 429 or attempt == 2:
                break

            # Respeita a cota do plano Free sem transformar rate limit em falha imediata.
            retry_after = response.headers.get("Retry-After", "")
            if not retry_after:
                try:
                    rate_body = response.json()
                except ValueError:
                    rate_body = {}
                message = str(rate_body.get("message") or "")
                match = re.search(r"try again in (\\d+) seconds?", message, re.IGNORECASE)
                retry_after = match.group(1) if match else "60"
            try:
                wait_seconds = max(1, min(int(float(retry_after)), 65))
            except (TypeError, ValueError):
                wait_seconds = 60
            time.sleep(wait_seconds)

        if response is not None and response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {}
            error = body.get("error") or body.get("message") or "erro sem detalhe"
            raise FootballApiError(
                f"Football API HTTP {response.status_code}: {str(error)[:180]}"
            )

        try:
            payload = response.json()
        except ValueError:
            raise FootballApiError("Football API retornou JSON inválido.") from None

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), (dict, list)):
            message = payload.get("message", "resposta sem campo data") if isinstance(payload, dict) else "resposta inválida"
            raise FootballApiError(f"Resposta inválida da Football API: {str(message)[:180]}")
        return payload

    def get_table(self) -> list[dict[str, Any]]:
        payload = self._get(
            f"/competitions/{COMPETITION}/seasons/{SEASON_START_YEAR}/table"
        )
        rows = payload["data"].get("table", [])
        if not isinstance(rows, list):
            raise FootballApiError("Formato inesperado na classificação da Premier League.")
        return rows

    def _get_all_pages(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        current_params = dict(params)
        for _ in range(MAX_PAGES_PER_LIST):
            payload = self._get(path, current_params)
            data = payload["data"]
            if not isinstance(data, list):
                raise FootballApiError(f"Formato inesperado em {path}.")
            rows.extend(row for row in data if isinstance(row, dict))
            meta = payload.get("meta") or {}
            next_cursor = meta.get("next_cursor")
            next_page = meta.get("next_page")
            if next_cursor:
                current_params = {"cursor": next_cursor, "per_page": 1000}
            elif next_page:
                current_params = {"page": int(next_page), "per_page": 1000}
            else:
                break
        else:
            raise FootballApiError(
                f"Paginação excedeu {MAX_PAGES_PER_LIST} páginas; interrompida para proteger a cota."
            )
        return rows

    def get_results(self) -> list[dict[str, Any]]:
        return self._get_all_pages(
            "/results",
            {
                "competition": COMPETITION,
                "date_from": SEASON_START_DATE,
                "date_to": SEASON_END_DATE,
                "per_page": 1000,
            },
        )

    def get_fixtures(self) -> list[dict[str, Any]]:
        return self._get_all_pages(
            "/fixtures",
            {"competition": COMPETITION, "per_page": 1000},
        )
