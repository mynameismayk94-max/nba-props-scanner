"""Primitives for customer authentication.

This module is isolated from scanner and audit pipelines. It stores customer
identities and opaque sessions in separate tables and never changes NBA data.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

_PASSWORD_ITERATIONS = 600_000
_PASSWORD_SALT_BYTES = 16
_SESSION_TOKEN_BYTES = 32
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class AuthError(Exception):
    """Base class for expected authentication failures."""


class InvalidCredentials(AuthError):
    """Email/password pair is invalid."""


class EmailAlreadyRegistered(AuthError):
    """Email is already registered."""


def normalize_email(email: str) -> str:
    value = (email or "").strip().lower()
    if len(value) > 254 or not _EMAIL_RE.fullmatch(value):
        raise ValueError("E-mail inválido.")
    return value


def hash_password(password: str) -> str:
    """Return a versioned PBKDF2 hash; never store or log the raw password."""
    if not isinstance(password, str) or len(password) < 8 or len(password) > 128:
        raise ValueError("A senha deve ter entre 8 e 128 caracteres.")
    salt = secrets.token_bytes(_PASSWORD_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PASSWORD_ITERATIONS
    )
    return "pbkdf2_sha256$%s$%s$%s" % (
        _PASSWORD_ITERATIONS, salt.hex(), digest.hex()
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"),
            bytes.fromhex(salt_hex), int(iterations),
        )
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (AttributeError, TypeError, ValueError):
        return False


def initialize_auth_tables(connection) -> None:
    """Create only auth-owned tables; safe to run repeatedly."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_users (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                email_verified_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_user_sessions (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TIMESTAMPTZ NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                revoked_at TIMESTAMPTZ
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_user_sessions_user
            ON app_user_sessions (user_id, expires_at)
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_password_reset_limits (
                user_id BIGINT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
                last_requested_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_user_tokens (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                purpose TEXT NOT NULL CHECK (purpose IN ('verify_email', 'reset_password')),
                expires_at TIMESTAMPTZ NOT NULL,
                consumed_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_user_tokens_user_purpose
            ON app_user_tokens (user_id, purpose, expires_at)
            """
        )


def create_user(connection, email: str, password: str) -> int:
    normalized = normalize_email(email)
    encoded = hash_password(password)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO app_users (email, password_hash)
                VALUES (%s, %s)
                RETURNING id
                """,
                (normalized, encoded),
            )
            return int(cursor.fetchone()[0])
    except Exception as exc:
        if getattr(exc, "sqlstate", None) == "23505":
            raise EmailAlreadyRegistered from None
        raise


def authenticate_user(connection, email: str, password: str) -> dict:
    normalized = normalize_email(email)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, email, password_hash, is_active, email_verified_at
            FROM app_users WHERE email = %s
            """,
            (normalized,),
        )
        row = cursor.fetchone()
    if not row or not verify_password(password, row[2]) or not row[3] or not row[4]:
        raise InvalidCredentials
    return {
        "id": int(row[0]), "email": row[1],
        "is_active": bool(row[3]), "email_verified_at": row[4],
    }


def create_session(connection, user_id: int, lifetime_days: int = 7) -> tuple[str, datetime]:
    """Create an opaque bearer secret; only its SHA-256 digest is persisted."""
    if lifetime_days < 1 or lifetime_days > 30:
        raise ValueError("Validade de sessão fora do limite permitido.")
    token = secrets.token_urlsafe(_SESSION_TOKEN_BYTES)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(days=lifetime_days)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO app_user_sessions (user_id, token_hash, expires_at)
            VALUES (%s, %s, %s)
            """,
            (user_id, token_hash, expires_at),
        )
    return token, expires_at


def resolve_session(connection, token: str) -> Optional[dict]:
    if not token or len(token) > 256:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT u.id, u.email, u.is_active, s.expires_at
            FROM app_user_sessions s
            JOIN app_users u ON u.id = s.user_id
            WHERE s.token_hash = %s
              AND s.revoked_at IS NULL
              AND s.expires_at > NOW()
            """,
            (token_hash,),
        )
        row = cursor.fetchone()
    if not row or not row[2]:
        return None
    return {"id": int(row[0]), "email": row[1], "expires_at": row[3]}


def revoke_session(connection, token: str) -> None:
    if not token or len(token) > 256:
        return
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_user_sessions
            SET revoked_at = NOW()
            WHERE token_hash = %s AND revoked_at IS NULL
            """,
            (token_hash,),
        )


def create_email_token(connection, user_id: int, purpose: str, lifetime_hours: int = 24) -> str:
    if purpose not in {"verify_email", "reset_password"}:
        raise ValueError("Finalidade de token inválida.")
    if lifetime_hours < 1 or lifetime_hours > 48:
        raise ValueError("Validade de token fora do limite permitido.")
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_user_tokens
            SET consumed_at = NOW()
            WHERE user_id = %s AND purpose = %s AND consumed_at IS NULL
            """,
            (user_id, purpose),
        )
        cursor.execute(
            """
            INSERT INTO app_user_tokens (user_id, token_hash, purpose, expires_at)
            VALUES (%s, %s, %s, NOW() + (%s * INTERVAL '1 hour'))
            """,
            (user_id, token_hash, purpose, lifetime_hours),
        )
    return token


def claim_password_reset_request(connection, user_id: int, cooldown_seconds: int = 60) -> bool:
    """Atomically allow one reset email per user per cooldown window."""
    if cooldown_seconds < 1 or cooldown_seconds > 3600:
        raise ValueError("Intervalo de recuperação fora do limite permitido.")
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO app_password_reset_limits (user_id, last_requested_at)
            VALUES (%s, NOW())
            ON CONFLICT (user_id) DO UPDATE
            SET last_requested_at = NOW()
            WHERE app_password_reset_limits.last_requested_at
                <= NOW() - (%s * INTERVAL '1 second')
            RETURNING user_id
            """,
            (user_id, cooldown_seconds),
        )
        return cursor.fetchone() is not None


def consume_email_token(connection, token: str, purpose: str) -> Optional[int]:
    if not token or len(token) > 256 or purpose not in {"verify_email", "reset_password"}:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_user_tokens
            SET consumed_at = NOW()
            WHERE token_hash = %s AND purpose = %s
              AND consumed_at IS NULL AND expires_at > NOW()
            RETURNING user_id
            """,
            (token_hash, purpose),
        )
        row = cursor.fetchone()
    return int(row[0]) if row else None


def mark_email_verified(connection, user_id: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_users
            SET email_verified_at = COALESCE(email_verified_at, NOW()),
                updated_at = NOW()
            WHERE id = %s AND is_active = TRUE
            """,
            (user_id,),
        )


def update_user_password(connection, user_id: int, password: str) -> None:
    encoded = hash_password(password)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE app_users
            SET password_hash = %s, updated_at = NOW()
            WHERE id = %s AND is_active = TRUE
            """,
            (encoded, user_id),
        )
        cursor.execute(
            """
            UPDATE app_user_sessions
            SET revoked_at = NOW()
            WHERE user_id = %s AND revoked_at IS NULL
            """,
            (user_id,),
        )
