import unittest

from app.asaas_reconciliation import (
    PLAN_AMOUNT,
    _matches_expected_provider_subscription,
)


class AsaasReconciliationTests(unittest.TestCase):
    def test_accepts_resolved_provider_id_when_local_link_is_null(self):
        local_provider_subscription_id = None
        expected_provider_subscription_id = "sub_provider_123"
        subscription = {
            "id": "sub_provider_123",
            "customer": "cus_123",
            "value": str(PLAN_AMOUNT),
            "cycle": "MONTHLY",
            "billingType": "BOLETO",
        }

        self.assertIsNone(local_provider_subscription_id)
        self.assertTrue(
            _matches_expected_provider_subscription(
                subscription,
                expected_provider_subscription_id,
                "cus_123",
                "BOLETO",
                "BOLETO",
            )
        )

    def test_normalizes_pix_settlement_for_exact_boleto_subscription(self):
        from app.asaas_reconciliation import _normalized_payment_billing_type

        payment = {"billingType": "PIX", "subscription": "sub_provider_123"}
        subscription = {"id": "sub_provider_123", "billingType": "BOLETO"}
        self.assertEqual(
            _normalized_payment_billing_type(payment, subscription), "BOLETO"
        )

    def test_does_not_normalize_unlinked_pix_or_non_boleto_subscription(self):
        from app.asaas_reconciliation import _normalized_payment_billing_type

        payment = {"billingType": "PIX", "subscription": "sub_other"}
        boleto_subscription = {"id": "sub_provider_123", "billingType": "BOLETO"}
        pix_subscription = {"id": "sub_other", "billingType": "PIX"}
        self.assertEqual(
            _normalized_payment_billing_type(payment, boleto_subscription), "PIX"
        )
        self.assertEqual(
            _normalized_payment_billing_type(payment, pix_subscription), "PIX"
        )

    def test_rejects_wrong_provider_subscription_id(self):
        subscription = {
            "id": "sub_other",
            "customer": "cus_123",
            "value": str(PLAN_AMOUNT),
            "cycle": "MONTHLY",
            "billingType": "BOLETO",
        }

        self.assertFalse(
            _matches_expected_provider_subscription(
                subscription,
                "sub_provider_123",
                "cus_123",
                "BOLETO",
                "BOLETO",
            )
        )


    
class FailingOutboxCursor:
    def __init__(self):
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append(query)
        if "INSERT INTO app_ga4_purchase_events" in query:
            raise RuntimeError("simulated outbox database failure")


class GA4IsolationTests(unittest.TestCase):
    def test_outbox_database_failure_is_rolled_back_to_savepoint(self):
        from app.asaas_reconciliation import _enqueue_purchase_event_best_effort

        cursor = FailingOutboxCursor()
        queued = _enqueue_purchase_event_best_effort(
            cursor,
            payment_id="pay_123",
            user_id=42,
            amount=PLAN_AMOUNT,
            client_id="123456789.987654321",
            session_id="1766420000",
            is_first_payment=True,
        )

        self.assertFalse(queued)
        self.assertIn("SAVEPOINT ga4_purchase_enqueue", cursor.statements)
        self.assertIn("ROLLBACK TO SAVEPOINT ga4_purchase_enqueue", cursor.statements)
        self.assertIn("RELEASE SAVEPOINT ga4_purchase_enqueue", cursor.statements)




if __name__ == "__main__":
    unittest.main()
