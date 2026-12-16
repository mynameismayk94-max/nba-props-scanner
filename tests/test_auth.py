import unittest

from app.auth import claim_password_reset_request, hash_password, normalize_email, verify_password


class AuthenticationPrimitiveTests(unittest.TestCase):
    def test_password_hash_is_salted_and_verifiable(self):
        first = hash_password("Senha-forte-de-teste-2026")
        second = hash_password("Senha-forte-de-teste-2026")

        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("Senha-forte-de-teste-2026", first))
        self.assertFalse(verify_password("outra-senha", first))

    def test_password_policy_accepts_eight_characters(self):
        encoded = hash_password("Senha123")
        self.assertTrue(verify_password("Senha123", encoded))

    def test_password_policy_rejects_fewer_than_eight_characters(self):
        with self.assertRaises(ValueError):
            hash_password("1234567")

    def test_password_reset_cooldown_uses_atomic_database_claim(self):
        class Cursor:
            def __init__(self, allowed):
                self.allowed = allowed
                self.query = ""
                self.params = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, query, params):
                self.query = query
                self.params = params

            def fetchone(self):
                return (123,) if self.allowed else None

        class Connection:
            def __init__(self, allowed):
                self.cursor_instance = Cursor(allowed)

            def cursor(self):
                return self.cursor_instance

        allowed = Connection(True)
        self.assertTrue(claim_password_reset_request(allowed, 123, 60))
        self.assertIn("ON CONFLICT (user_id) DO UPDATE", allowed.cursor_instance.query)
        self.assertEqual(allowed.cursor_instance.params, (123, 60))

        blocked = Connection(False)
        self.assertFalse(claim_password_reset_request(blocked, 123, 60))

    def test_password_reset_cooldown_rejects_invalid_window(self):
        class Connection:
            def cursor(self):
                raise AssertionError("Database must not be queried for invalid windows")

        with self.assertRaises(ValueError):
            claim_password_reset_request(Connection(), 123, 0)

    def test_email_is_normalized(self):
        self.assertEqual(
            normalize_email("  CLIENTE@EXEMPLO.COM "),
            "cliente@exemplo.com",
        )

    def test_email_validation_rejects_invalid_address(self):
        with self.assertRaises(ValueError):
            normalize_email("email-invalido")


if __name__ == "__main__":
    unittest.main()
