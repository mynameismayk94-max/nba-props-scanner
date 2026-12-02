import pytest

from app.auth import (
    hash_password,
    normalize_email,
    verify_password,
)


def test_password_hash_is_salted_and_verifiable():
    first = hash_password("Senha-forte-de-teste-2026")
    second = hash_password("Senha-forte-de-teste-2026")

    assert first != second
    assert verify_password("Senha-forte-de-teste-2026", first)
    assert not verify_password("outra-senha", first)


def test_password_policy_rejects_short_password():
    with pytest.raises(ValueError):
        hash_password("curta")


def test_email_is_normalized():
    assert normalize_email("  CLIENTE@EXEMPLO.COM ") == "cliente@exemplo.com"


def test_email_validation_rejects_invalid_address():
    with pytest.raises(ValueError):
        normalize_email("email-invalido")
