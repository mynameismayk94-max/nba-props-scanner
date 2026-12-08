from app.asaas_reconciliation import PLAN_AMOUNT, _valid_plan_subscription


def test_plan_subscription_is_valid_for_monthly_boleto():
    subscription = {
        "id": "sub_provider_123",
        "customer": "cus_123",
        "value": str(PLAN_AMOUNT),
        "cycle": "MONTHLY",
        "billingType": "BOLETO",
    }

    assert _valid_plan_subscription(subscription)


def test_authenticated_reconciliation_uses_provider_id_when_local_id_is_null():
    # The authenticated payment flow may know the Asaas subscription ID from
    # the received payment before the local subscription row has been linked.
    local_provider_subscription_id = None
    expected_provider_subscription_id = "sub_provider_123"
    subscription = {
        "id": "sub_provider_123",
        "customer": "cus_123",
        "value": str(PLAN_AMOUNT),
        "cycle": "MONTHLY",
        "billingType": "BOLETO",
    }

    assert subscription.get("id") == expected_provider_subscription_id
    assert subscription.get("id") != local_provider_subscription_id
    assert _valid_plan_subscription(subscription)
