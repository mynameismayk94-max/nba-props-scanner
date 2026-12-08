"""Small, isolated Asaas API client.

The client requires an explicit Sandbox or Production environment and never
performs automatic retries. It is not called during application startup, so
provider availability cannot prevent the Scanner or authentication service from starting.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urlencode, urljoin

import requests


_ASAAS_BASE_URLS = {
    "sandbox": "https://api-sandbox.asaas.com/v3/",
    "production": "https://api.asaas.com/v3/",
}


class AsaasConfigurationError(RuntimeError):
    """Raised when the Asaas client cannot be configured safely."""


class AsaasAPIError(RuntimeError):
    """Raised for an unsuccessful Asaas API response."""

    def __init__(self, status_code: int, message: str = "Asaas API request failed"):
        self.status_code = status_code
        super().__init__(f"{message} (HTTP {status_code})")


class AsaasClient:
    """Minimal synchronous client for explicit, server-side Asaas operations."""

    def __init__(
        self,
        api_key: str | None = None,
        environment: str | None = None,
        timeout: tuple[float, float] = (5.0, 20.0),
    ) -> None:
        self.api_key = (api_key or os.getenv("ASAAS_API_KEY") or "").strip()
        self.environment = (
            environment or os.getenv("ASAAS_ENVIRONMENT") or ""
        ).strip().lower()

        if not self.api_key:
            raise AsaasConfigurationError("ASAAS_API_KEY is not configured.")

        if self.environment not in _ASAAS_BASE_URLS:
            raise AsaasConfigurationError(
                "ASAAS_ENVIRONMENT must be 'sandbox' or 'production'."
            )

        self.base_url = _ASAAS_BASE_URLS[self.environment]
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "access_token": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "NBA-Props-Analytics/1.0",
            }
        )

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one API request; callers must handle retries explicitly."""
        clean_path = path.lstrip("/")
        if not clean_path or "://" in clean_path or clean_path.startswith("//"):
            raise ValueError("Asaas API path must be a relative path.")

        url = urljoin(self.base_url, clean_path)
        try:
            response = self.session.request(
                method=method.upper(),
                url=url,
                json=payload,
                timeout=self.timeout,
            )
        except requests.RequestException:
            # Do not include request headers, credentials, or provider payloads.
            raise AsaasAPIError(0, "Could not reach Asaas API") from None

        if not response.ok:
            # Log only provider diagnostics. Never log request payloads, headers,
            # customer identifiers, or the raw response body.
            provider_errors = []
            try:
                error_data = response.json()
                raw_errors = error_data.get("errors", []) if isinstance(error_data, dict) else []
                if isinstance(raw_errors, list):
                    for item in raw_errors[:5]:
                        if not isinstance(item, dict):
                            continue
                        code = str(item.get("code") or "").strip()[:80]
                        description = str(item.get("description") or "").strip()[:300]
                        description = re.sub(
                            r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",
                            "[redacted-email]",
                            description,
                            flags=re.IGNORECASE,
                        )
                        description = re.sub(r"\b\d{11}\b", "[redacted-number]", description)
                        description = re.sub(r"\b\d{10,13}\b", "[redacted-number]", description)
                        if code or description:
                            provider_errors.append({"code": code or None, "description": description or None})
            except (ValueError, TypeError):
                provider_errors = []

            logging.getLogger(__name__).warning(
                "Asaas API request failed: method=%s http_status=%s provider_errors=%s",
                method.upper(),
                response.status_code,
                provider_errors,
            )
            raise AsaasAPIError(response.status_code)

        if not response.content:
            return {}

        try:
            data = response.json()
        except ValueError:
            raise AsaasAPIError(
                response.status_code, "Asaas returned an invalid response"
            ) from None

        if not isinstance(data, dict):
            raise AsaasAPIError(
                response.status_code, "Asaas returned an unexpected response"
            )
        return data

    def get_account(self) -> dict[str, Any]:
        """Read account metadata to validate credentials (no financial action)."""
        return self.request("GET", "myAccount")

    def find_customer_by_external_reference(
        self, external_reference: str
    ) -> dict[str, Any] | None:
        """Find an existing customer to make retries safe after an interrupted save."""
        query = urlencode({"externalReference": external_reference})
        result = self.request("GET", f"customers?{query}")
        customers = result.get("data") or []
        if not isinstance(customers, list):
            raise AsaasAPIError(200, "Asaas returned an unexpected customer list")
        for customer in customers:
            if (
                isinstance(customer, dict)
                and customer.get("externalReference") == external_reference
                and customer.get("id")
            ):
                return customer
        return None

    def create_customer(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a customer record only; this does not create a charge."""
        result = self.request("POST", "customers", payload)
        if not result.get("id"):
            raise AsaasAPIError(200, "Asaas did not return a customer identifier")
        return result

    def update_customer(
        self, customer_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Update an existing customer profile; this does not create a charge."""
        from urllib.parse import quote
        result = self.request(
            "PUT", f"customers/{quote(customer_id, safe='')}", payload
        )
        if not result.get("id"):
            raise AsaasAPIError(200, "Asaas did not return a customer identifier")
        return result

    def create_checkout(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a hosted checkout; creation never confirms payment."""
        result = self.request("POST", "checkouts", payload)
        if not result.get("id"):
            raise AsaasAPIError(200, "Asaas did not return a checkout identifier")
        return result

    def list_checkout_payments(self, checkout_id: str) -> list[dict[str, Any]]:
        """List payments associated with one Checkout session (read-only reconciliation)."""
        if not checkout_id or len(checkout_id) > 100 or any(ch.isspace() for ch in checkout_id):
            raise ValueError("Invalid Asaas checkout identifier.")
        query = urlencode({"checkoutSession": checkout_id, "limit": 100, "offset": 0})
        result = self.request("GET", f"payments?{query}")
        payments = result.get("data") or []
        if not isinstance(payments, list):
            raise AsaasAPIError(200, "Asaas returned an unexpected payment list")
        return [item for item in payments if isinstance(item, dict)]

    def cancel_checkout(self, checkout_id: str) -> dict[str, Any]:
        """Cancel one hosted checkout before the payer completes the journey."""
        from urllib.parse import quote
        if not checkout_id or len(checkout_id) > 100 or any(ch.isspace() for ch in checkout_id):
            raise ValueError("Invalid Asaas checkout identifier.")
        return self.request(
            "POST", f"checkouts/{quote(checkout_id, safe='')}/cancel"
        )

    def create_subscription(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a recurring subscription; payment confirmation is asynchronous."""
        result = self.request("POST", "subscriptions", payload)
        if not result.get("id"):
            raise AsaasAPIError(200, "Asaas did not return a subscription identifier")
        return result

    def list_subscription_payments(self, subscription_id: str) -> list[dict[str, Any]]:
        """List payments already generated for a subscription."""
        from urllib.parse import quote
        result = self.request(
            "GET", f"subscriptions/{quote(subscription_id, safe='')}/payments"
        )
        payments = result.get("data") or []
        if not isinstance(payments, list):
            raise AsaasAPIError(200, "Asaas returned an unexpected payment list")
        return [item for item in payments if isinstance(item, dict)]

    def get_payment_pix_qr_code(self, payment_id: str) -> dict[str, Any]:
        """Retrieve the dynamic Pix QR Code associated with a payment."""
        from urllib.parse import quote
        return self.request(
            "GET", f"payments/{quote(payment_id, safe='')}/pixQrCode"
        )

    def get_payment(self, payment_id: str) -> dict[str, Any]:
        """Retrieve the current authoritative state of one payment."""
        from urllib.parse import quote
        if not payment_id or len(payment_id) > 100:
            raise ValueError("Invalid Asaas payment identifier.")
        return self.request(
            "GET", f"payments/{quote(payment_id, safe='')}"
        )

    def get_subscription(self, subscription_id: str) -> dict[str, Any]:
        """Retrieve the current authoritative state of one subscription."""
        from urllib.parse import quote
        if not subscription_id or len(subscription_id) > 100:
            raise ValueError("Invalid Asaas subscription identifier.")
        return self.request(
            "GET", f"subscriptions/{quote(subscription_id, safe='')}"
        )

    def close(self) -> None:
        self.session.close()
