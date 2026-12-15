from app.asaas_routes import (
    is_valid_brazilian_mobile_phone,
    normalize_brazilian_mobile_phone,
)


def test_normalize_phone_with_country_code_and_formatting():
    assert normalize_brazilian_mobile_phone("+55 (27) 99999-9999") == "27999999999"


def test_normalize_phone_without_country_code():
    assert normalize_brazilian_mobile_phone("(47) 9937-6637") == "4799376637"


def test_accept_mobile_phone_with_nine_digit_prefix():
    assert is_valid_brazilian_mobile_phone("27999999999")


def test_accept_legacy_eight_digit_mobile_number():
    assert is_valid_brazilian_mobile_phone("4799376637")


def test_reject_landline_as_mobile_phone():
    assert not is_valid_brazilian_mobile_phone("2733334444")


def test_reject_incomplete_or_country_prefixed_number():
    assert not is_valid_brazilian_mobile_phone("5527999999999")
    assert not is_valid_brazilian_mobile_phone("279999999")
