import unittest
from datetime import datetime, timezone

from app.trial import get_trial_status, grant_trial_eligibility, start_trial_for_user


class FakeCursor:
    def __init__(self, row=None):
        self.row = row
        self.sql = ""
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.sql = sql
        self.params = params

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row=None):
        self.fake_cursor = FakeCursor(row)

    def cursor(self):
        return self.fake_cursor


class TrialLifecycleTests(unittest.TestCase):
    def test_eligibility_is_inserted_for_user_only(self):
        connection = FakeConnection()
        grant_trial_eligibility(connection, 42)
        self.assertEqual(connection.fake_cursor.params, (42,))
        self.assertIn("ON CONFLICT (user_id) DO NOTHING", connection.fake_cursor.sql)

    def test_trial_starts_only_when_not_started(self):
        connection = FakeConnection()
        start_trial_for_user(connection, 42)
        self.assertEqual(connection.fake_cursor.params, (42,))
        self.assertIn("started_at IS NULL", connection.fake_cursor.sql)
        self.assertIn("INTERVAL '7 days'", connection.fake_cursor.sql)

    def test_status_reports_active_trial_and_days(self):
        started = datetime(2026, 12, 14, tzinfo=timezone.utc)
        expires = datetime(2026, 12, 21, tzinfo=timezone.utc)
        connection = FakeConnection((started, expires, True, False, 7))
        status = get_trial_status(connection, 42)
        self.assertTrue(status["eligible"])
        self.assertTrue(status["active"])
        self.assertFalse(status["expired"])
        self.assertEqual(status["days_remaining"], 7)
        self.assertEqual(status["started_at"], started.isoformat())

    def test_missing_trial_is_not_eligible(self):
        status = get_trial_status(FakeConnection(None), 42)
        self.assertFalse(status["eligible"])
        self.assertFalse(status["active"])
        self.assertEqual(status["days_remaining"], 0)


if __name__ == "__main__":
    unittest.main()
