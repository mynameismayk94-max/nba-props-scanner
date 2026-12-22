"""Billing persistence primitives for Asaas.

This module owns billing and entitlement table schemas. Provider reconciliation
and access decisions live in the dedicated billing modules; Scanner/audit data
is never modified here.
"""
from __future__ import annotations


def initialize_billing_tables(connection) -> None:
    """Create billing-owned tables idempotently.

    The caller owns the database transaction and should invoke this only after
    the authentication tables exist, because billing records reference app_users.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_billing_customers (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL UNIQUE
                    REFERENCES app_users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'asaas'
                    CHECK (provider = 'asaas'),
                provider_customer_id TEXT NOT NULL UNIQUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_subscriptions (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL
                    REFERENCES app_users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'asaas'
                    CHECK (provider = 'asaas'),
                provider_subscription_id TEXT UNIQUE,
                plan_code TEXT NOT NULL,
                billing_type TEXT NOT NULL
                    CHECK (billing_type IN ('CREDIT_CARD', 'BOLETO')),
                amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
                currency TEXT NOT NULL DEFAULT 'BRL',
                cycle TEXT NOT NULL DEFAULT 'MONTHLY'
                    CHECK (cycle = 'MONTHLY'),
                status TEXT NOT NULL DEFAULT 'pending',
                next_due_date DATE,
                canceled_at TIMESTAMPTZ,
                analytics_client_id TEXT,
                analytics_session_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_subscriptions_user_status
            ON app_subscriptions (user_id, status)
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_subscriptions
            ADD COLUMN IF NOT EXISTS analytics_client_id TEXT,
            ADD COLUMN IF NOT EXISTS analytics_session_id TEXT
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_payments (
                id BIGSERIAL PRIMARY KEY,
                subscription_id BIGINT NOT NULL
                    REFERENCES app_subscriptions(id) ON DELETE CASCADE,
                user_id BIGINT NOT NULL
                    REFERENCES app_users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'asaas'
                    CHECK (provider = 'asaas'),
                provider_payment_id TEXT NOT NULL UNIQUE,
                external_reference TEXT UNIQUE,
                billing_type TEXT NOT NULL
                    CHECK (billing_type IN ('CREDIT_CARD', 'BOLETO')),
                amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
                status TEXT NOT NULL DEFAULT 'pending',
                due_date DATE,
                confirmed_at TIMESTAMPTZ,
                received_at TIMESTAMPTZ,
                invoice_url TEXT,
                bank_slip_url TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_payments_user_status
            ON app_payments (user_id, status)
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_payments
            ADD COLUMN IF NOT EXISTS pix_copy_paste TEXT,
            ADD COLUMN IF NOT EXISTS pix_qr_code_image TEXT,
            ADD COLUMN IF NOT EXISTS pix_expires_at TIMESTAMPTZ
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_payments_subscription_due
            ON app_payments (subscription_id, due_date)
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_ga4_purchase_events (
                id BIGSERIAL PRIMARY KEY,
                provider_payment_id TEXT NOT NULL UNIQUE,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                client_id TEXT NOT NULL,
                session_id TEXT,
                amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'processing', 'sent')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                locked_until TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                sent_at TIMESTAMPTZ,
                last_error TEXT
            )
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_ga4_purchase_events
            DROP CONSTRAINT IF EXISTS app_ga4_purchase_events_status_check
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_ga4_purchase_events
            ADD CONSTRAINT app_ga4_purchase_events_status_check
            CHECK (status IN ('pending', 'processing', 'sent'))
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_ga4_purchase_events
            ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_ga4_purchase_events_pending
            ON app_ga4_purchase_events (status, next_attempt_at, locked_until, created_at)
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_billing_checkouts (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL
                    REFERENCES app_users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'asaas'
                    CHECK (provider = 'asaas'),
                provider_checkout_id TEXT NOT NULL UNIQUE,
                external_reference TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                checkout_url TEXT NOT NULL,
                analytics_client_id TEXT,
                analytics_session_id TEXT,
                expires_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_billing_checkouts_user_status
            ON app_billing_checkouts (user_id, status, created_at DESC)
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_billing_checkouts
            ADD COLUMN IF NOT EXISTS analytics_client_id TEXT,
            ADD COLUMN IF NOT EXISTS analytics_session_id TEXT
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_asaas_webhook_events (
                id BIGSERIAL PRIMARY KEY,
                provider_event_id TEXT NOT NULL UNIQUE,
                event_type TEXT NOT NULL,
                payload JSONB NOT NULL,
                processing_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (processing_status IN ('pending', 'processed', 'failed', 'review')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                processed_at TIMESTAMPTZ,
                last_error TEXT
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_asaas_webhook_events_status
            ON app_asaas_webhook_events (processing_status, received_at)
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_asaas_webhook_events
            DROP CONSTRAINT IF EXISTS app_asaas_webhook_events_processing_status_check
            """
        )
        cursor.execute(
            """
            ALTER TABLE app_asaas_webhook_events
            ADD CONSTRAINT app_asaas_webhook_events_processing_status_check
            CHECK (processing_status IN ('pending', 'processed', 'failed', 'review'))
            """
        )

        # Entitlement is separate from the provider subscription lifecycle:
        # a canceled recurrence may still have a previously paid period in force.
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_user_entitlements (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL UNIQUE
                    REFERENCES app_users(id) ON DELETE CASCADE,
                plan_code TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'inactive'
                    CHECK (status IN ('active', 'inactive', 'revoked')),
                valid_until TIMESTAMPTZ,
                provider_subscription_id TEXT,
                provider_payment_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_user_entitlements_status_until
            ON app_user_entitlements (status, valid_until)
            """
        )
