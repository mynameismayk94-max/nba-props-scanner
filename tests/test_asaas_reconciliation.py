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


if __name__ == "__main__":
    unittest.main()
