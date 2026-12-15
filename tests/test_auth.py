import unittest

from app.auth import hash_password, normalize_email, verify_password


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
