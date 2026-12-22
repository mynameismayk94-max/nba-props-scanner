import unittest
from decimal import Decimal

from app.ga4_measurement import enqueue_purchase_event


class FakeCursor:
    def __init__(self):
        self.rowcount = 0
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        self.rowcount = 1


class GA4PurchaseOutboxTests(unittest.TestCase):
    def test_queues_one_event_with_pseudonymous_context(self):
        cursor = FakeCursor()
        queued = enqueue_purchase_event(
            cursor,
            payment_id="pay_123",
            user_id=42,
            amount=Decimal("34.90"),
            client_id="123456789.987654321",
            session_id="1766420000",
            is_first_payment=True,
        )

        self.assertTrue(queued)
        self.assertEqual(len(cursor.calls), 1)
        query, params = cursor.calls[0]
        self.assertIn("ON CONFLICT (provider_payment_id) DO NOTHING", query)
        self.assertEqual(
            params,
            ("pay_123", 42, "123456789.987654321", "1766420000", Decimal("34.90")),
        )

    def test_does_not_queue_without_client_id(self):
        cursor = FakeCursor()
        queued = enqueue_purchase_event(
            cursor,
            payment_id="pay_123",
            user_id=42,
            amount=Decimal("34.90"),
            client_id=None,
            session_id="1766420000",
            is_first_payment=True,
        )

        self.assertFalse(queued)
        self.assertEqual(cursor.calls, [])

    def test_renewal_does_not_reuse_original_session_id(self):
        cursor = FakeCursor()
        enqueue_purchase_event(
            cursor,
            payment_id="pay_renewal",
            user_id=42,
            amount=Decimal("34.90"),
            client_id="123456789.987654321",
            session_id="1766420000",
            is_first_payment=False,
        )

        self.assertIsNone(cursor.calls[0][1][3])


if __name__ == "__main__":
    unittest.main()
