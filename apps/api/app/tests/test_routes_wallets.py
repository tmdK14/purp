from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def test_wallet_observation_is_admin_only():
    previous = settings.admin_token
    settings.admin_token = "test-secret"
    try:
        response = TestClient(app).post(
            "/wallets/observations",
            json={"address": "0xabc", "account_value_usd": 1000},
        )
        assert response.status_code == 403
    finally:
        settings.admin_token = previous
