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


class FakeOutboxCursor:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, query, params=None):
        self.calls.append((query, params))

    def fetchall(self):
        return [(7, "pay_456", "123456789.987654321", "1766420000", Decimal("34.90"))]


class FakeConnection:
    def __init__(self):
        self.cursor_instance = FakeOutboxCursor()
        self.commit_count = 0

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commit_count += 1


class GA4PurchaseDeliveryTests(unittest.TestCase):
    def test_sends_purchase_payload_and_marks_outbox_sent(self):
        from unittest.mock import patch
        from app import ga4_measurement

        connection = FakeConnection()
        response = type("Response", (), {"status_code": 204})()

        with patch.dict("os.environ", {
            "GA4_MEASUREMENT_ID": "G-TEST123",
            "GA4_API_SECRET": "test-secret",
        }), patch.object(ga4_measurement.requests, "post", return_value=response) as post:
            result = ga4_measurement.process_pending_ga4_purchase_events(connection)

        self.assertEqual(result, {"enabled": True, "sent_count": 1, "failed_count": 0})
        self.assertEqual(post.call_count, 1)
        self.assertGreaterEqual(connection.commit_count, 2)
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["params"]["measurement_id"], "G-TEST123")
        self.assertEqual(kwargs["params"]["api_secret"], "test-secret")
        payload = kwargs["json"]
        self.assertEqual(payload["client_id"], "123456789.987654321")
        event = payload["events"][0]
        self.assertEqual(event["name"], "purchase")
        self.assertEqual(event["params"]["transaction_id"], "pay_456")
        self.assertEqual(event["params"]["currency"], "BRL")
        self.assertEqual(event["params"]["value"], 34.9)
        self.assertEqual(event["params"]["session_id"], 1766420000)
        self.assertEqual(event["params"]["items"][0]["item_id"], "nba_props_monthly")
        self.assertTrue(any("SET status = 'sent'" in query for query, _ in connection.cursor_instance.calls))

    def test_does_not_send_session_id_when_not_available(self):
        from unittest.mock import patch
        from app import ga4_measurement

        connection = FakeConnection()
        connection.cursor_instance.fetchall = lambda: [
            (8, "pay_789", "123456789.987654321", None, Decimal("34.90"))
        ]
        response = type("Response", (), {"status_code": 204})()

        with patch.dict("os.environ", {
            "GA4_MEASUREMENT_ID": "G-TEST123",
            "GA4_API_SECRET": "test-secret",
        }), patch.object(ga4_measurement.requests, "post", return_value=response) as post:
            ga4_measurement.process_pending_ga4_purchase_events(connection)

        params = post.call_args.kwargs["json"]["events"][0]["params"]
        self.assertNotIn("session_id", params)
        self.assertNotIn("engagement_time_msec", params)
        self.assertGreaterEqual(connection.commit_count, 2)


if __name__ == "__main__":
    unittest.main()
