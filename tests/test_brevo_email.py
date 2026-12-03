import os
import unittest
from unittest.mock import Mock, patch

from app.main import _send_customer_email


class BrevoEmailTests(unittest.TestCase):
    @patch.dict(os.environ, {
        "BREVO_API_KEY": "test-api-key",
        "SMTP_FROM": "NBA Props Analytics <contato@nbapropsanalytics.com.br>",
    }, clear=False)
    @patch("app.main.requests.post")
    def test_sends_transactional_email_through_https_api(self, post):
        post.return_value = Mock(ok=True, status_code=201)

        _send_customer_email(
            "cliente@example.com",
            "Confirme seu acesso",
            "Clique no link para confirmar.",
        )

        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://api.brevo.com/v3/smtp/email")
        self.assertEqual(kwargs["headers"]["api-key"], "test-api-key")
        self.assertEqual(kwargs["json"]["sender"]["email"], "contato@nbapropsanalytics.com.br")
        self.assertEqual(kwargs["json"]["sender"]["name"], "NBA Props Analytics")
        self.assertEqual(kwargs["json"]["to"], [{"email": "cliente@example.com"}])
        self.assertEqual(kwargs["json"]["subject"], "Confirme seu acesso")
        self.assertEqual(kwargs["json"]["textContent"], "Clique no link para confirmar.")
        self.assertEqual(kwargs["timeout"], (5, 15))

    @patch.dict(os.environ, {"BREVO_API_KEY": "", "SMTP_FROM": ""}, clear=False)
    def test_rejects_missing_brevo_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "não configurado"):
            _send_customer_email("cliente@example.com", "Assunto", "Mensagem")


if __name__ == "__main__":
    unittest.main()
