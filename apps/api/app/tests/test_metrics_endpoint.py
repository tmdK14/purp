"""Phase 6 WS3 Task 5: token-gated `/metrics` endpoint.

Proves: `/metrics` is excluded from the OpenAPI contract; a valid
`X-Metrics-Token` serves the Prometheus exposition text; a missing token, a
wrong token, and a request presenting only `Authorization` (wrong mechanism)
are all denied with the exact same non-revealing response; the dev-loopback
exemption requires ALL THREE of {environment=="development",
metrics_allow_unauthenticated_loopback, loopback client} and is refused the
moment any one of the three is absent (including in staging, where the
token is always required regardless of loopback); `/metrics` requests never
increment `purp_http_requests_total` (scrape-noise exclusion, Task 5); and
the rendered body never carries a secret- or id-shaped value.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.v1.observability import metrics as obs_metrics

TOKEN = "task5-metrics-token-abc123"


@pytest.fixture()
def loopback_client():
    value = TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 12345))
    yield value
    value.close()


@pytest.fixture()
def remote_client():
    value = TestClient(app, raise_server_exceptions=False, client=("203.0.113.5", 12345))
    yield value
    value.close()


@pytest.fixture(autouse=True)
def _reset_metrics_registry():
    """Isolation fix (WS3): `REGISTRY` is a module-level singleton shared by
    every metrics test file, so without an explicit reset, state observed by
    one test/file leaks into another and makes absolute/delta assertions
    order-dependent. Reset before every test in this file so it passes
    regardless of what ran before it in the same process."""
    obs_metrics.reset_metrics()
    yield


@pytest.fixture(autouse=True)
def _configure(monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", TOKEN)
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "metrics_allow_unauthenticated_loopback", False)


def _sum_samples(metric, suffix: str, **labels) -> float:
    total = 0.0
    for family in metric.collect():
        for sample in family.samples:
            if not sample.name.endswith(suffix):
                continue
            if all(sample.labels.get(key) == value for key, value in labels.items()):
                total += sample.value
    return total


# --- OpenAPI exclusion -------------------------------------------------------


def test_metrics_excluded_from_openapi():
    repo_root = Path(__file__).resolve().parents[4]
    openapi_path = repo_root / "openapi" / "openapi.json"
    document = json.load(open(openapi_path, encoding="utf-8"))
    assert "/metrics" not in document["paths"]


def test_metrics_route_not_in_generated_schema():
    # Belt-and-suspenders: prove it directly off the live app too, independent
    # of whether the checked-in openapi.json has been regenerated.
    document = app.openapi()
    assert "/metrics" not in document["paths"]


# --- Valid token --------------------------------------------------------


def test_valid_token_serves_metrics(remote_client):
    response = remote_client.get("/metrics", headers={"X-Metrics-Token": TOKEN})
    assert response.status_code == 200
    assert "purp_http_requests_total" in response.text


# --- Non-revealing denial: missing / wrong / wrong-mechanism ----------------


def test_missing_token_denied(remote_client):
    response = remote_client.get("/metrics")
    assert response.status_code == 401


def test_missing_wrong_and_wrong_mechanism_all_identical(remote_client):
    missing = remote_client.get("/metrics")
    wrong = remote_client.get("/metrics", headers={"X-Metrics-Token": "not-the-token"})
    wrong_mechanism = remote_client.get(
        "/metrics", headers={"Authorization": f"Bearer {TOKEN}"}
    )

    for response in (missing, wrong, wrong_mechanism):
        assert response.status_code == 401

    bodies = {missing.text, wrong.text, wrong_mechanism.text}
    assert len(bodies) == 1, "denial response must be identical regardless of failure reason"


def test_admin_token_is_never_accepted_for_metrics(remote_client, monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "some-admin-token")
    response = remote_client.get(
        "/metrics", headers={"X-Admin-Token": "some-admin-token"}
    )
    assert response.status_code == 401


# --- Dev-loopback exemption: requires ALL THREE ------------------------------


def test_dev_loopback_exemption(loopback_client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_allow_unauthenticated_loopback", True)
    response = loopback_client.get("/metrics")
    assert response.status_code == 200
    assert "purp_http_requests_total" in response.text


def test_exemption_requires_development_environment(loopback_client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_allow_unauthenticated_loopback", True)
    monkeypatch.setattr(settings, "environment", "staging")
    response = loopback_client.get("/metrics")
    assert response.status_code == 401


def test_exemption_requires_the_allow_flag(loopback_client):
    # allow flag stays False (fixture default) even though env + loopback hold.
    response = loopback_client.get("/metrics")
    assert response.status_code == 401


def test_exemption_requires_loopback_client(remote_client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_allow_unauthenticated_loopback", True)
    response = remote_client.get("/metrics")
    assert response.status_code == 401


def test_staging_always_requires_token_even_from_loopback(loopback_client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_allow_unauthenticated_loopback", True)
    monkeypatch.setattr(settings, "environment", "staging")

    denied = loopback_client.get("/metrics")
    assert denied.status_code == 401

    allowed = loopback_client.get("/metrics", headers={"X-Metrics-Token": TOKEN})
    assert allowed.status_code == 200


# --- Scrape-noise exclusion: /metrics never counted in purp_http_requests_total


def test_metrics_request_does_not_increment_http_requests_total(remote_client):
    before = _sum_samples(obs_metrics.HTTP_REQUESTS_TOTAL, "_total")

    response = remote_client.get("/metrics", headers={"X-Metrics-Token": TOKEN})
    assert response.status_code == 200

    after = _sum_samples(obs_metrics.HTTP_REQUESTS_TOTAL, "_total")
    assert after == before


def test_metrics_denial_also_does_not_increment_http_requests_total(remote_client):
    before = _sum_samples(obs_metrics.HTTP_REQUESTS_TOTAL, "_total")

    response = remote_client.get("/metrics")
    assert response.status_code == 401

    after = _sum_samples(obs_metrics.HTTP_REQUESTS_TOTAL, "_total")
    assert after == before


# --- No secrets / id-shaped values in the rendered body ---------------------


def test_metrics_body_contains_no_secret_or_id_shaped_values(remote_client, monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "super-secret-admin-token-value")
    response = remote_client.get("/metrics", headers={"X-Metrics-Token": TOKEN})
    assert response.status_code == 200
    body = response.text

    assert TOKEN not in body
    assert "super-secret-admin-token-value" not in body

    import re

    # A 32+ hex-character run would look like a secret/id (session token,
    # wallet-derived id, uuid-without-dashes, etc.) -- none should ever
    # appear as a label value in this exposition text.
    assert re.search(r"[0-9a-fA-F]{32,}", body) is None
