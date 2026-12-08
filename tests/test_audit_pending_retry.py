import unittest
from datetime import date

from app.main import should_finalize_audit_dnp


class AuditPendingRetryTests(unittest.TestCase):
    def test_first_valid_check_stays_pending(self):
        self.assertFalse(
            should_finalize_audit_dnp(None, date(2026, 12, 2), True)
        )

    def test_same_day_repeat_does_not_count_as_second_check(self):
        self.assertFalse(
            should_finalize_audit_dnp(
                (1, date(2026, 12, 2)),
                date(2026, 12, 2),
                True,
            )
        )

    def test_next_day_valid_check_finalizes_as_dnp(self):
        self.assertTrue(
            should_finalize_audit_dnp(
                (1, date(2026, 12, 2)),
                date(2026, 12, 3),
                True,
            )
        )

    def test_unavailable_roster_does_not_finalize_as_dnp(self):
        self.assertFalse(
            should_finalize_audit_dnp(
                (1, date(2026, 12, 2)),
                date(2026, 12, 3),
                False,
            )
        )

    def test_attempt_without_previous_success_does_not_finalize(self):
        self.assertFalse(
            should_finalize_audit_dnp(
                (0, None),
                date(2026, 12, 3),
                True,
            )
        )


if __name__ == "__main__":
    unittest.main()
