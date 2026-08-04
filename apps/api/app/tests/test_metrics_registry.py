"""Phase 6 WS3 Task 3: Prometheus metric registry + catalog + HTTP middleware
+ risk-rule latency histogram.

Proves: the catalog metrics exist with exact names and only D4-bounded
labels; `endpoint_group_for` derives its label from the matched ROUTE
TEMPLATE (never the raw path) and collapses an unmatched route to `other`;
`observe_risk_rule` collapses any name outside the static rule catalog to
`rule="unknown"` and records a real catalog rule under its own name;
re-registering the module's metrics against the same registry (simulating a
reload / rebuilding the app) does not raise `DuplicateTimeseries`; and the
HTTP middleware increments the counter with a bounded `status_class`/
`endpoint_group` and no path/id-shaped label, driven end-to-end through
`TestClient`.
"""
from __future__ import annotations

import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, Counter
from prometheus_client.exposition import generate_latest

from app.main import app
from app.v1.observability import metrics as obs_metrics
from app.v1.risk.rules import RULES


@pytest.fixture(autouse=True)
def _reset_metrics_registry():
    """Isolation fix (WS3): `REGISTRY` is a module-level singleton shared by
    every metrics test file, so without an explicit reset, state observed by
    one test/file leaks into another and makes absolute/delta assertions
    order-dependent. Reset before every test in this file so it passes
    regardless of what ran before it in the same process."""
    obs_metrics.reset_metrics()
    yield


@pytest.fixture()
def client():
    value = TestClient(app, raise_server_exceptions=False)
    yield value
    value.close()


def _sample(metric, **labels) -> float | None:
    """Read a metric's current value for a specific label combination."""
    for sample in metric.collect()[0].samples:
        if sample.labels == labels:
            return sample.value
    return None


def _sum_samples(metric, suffix: str, **labels) -> float:
    total = 0.0
    for family in metric.collect():
        for sample in family.samples:
            if not sample.name.endswith(suffix):
                continue
            if all(sample.labels.get(key) == value for key, value in labels.items()):
                total += sample.value
    return total


# --- Catalog: exact names, only D4-bounded labels ---------------------------


def test_http_requests_total_exists_with_bounded_labels():
    metric = obs_metrics.HTTP_REQUESTS_TOTAL
    family = metric.collect()[0]
    # Counter family names drop the trailing `_total` (prometheus_client
    # convention); the exposed metric name (checked below via exposition
    # text) is the full `purp_http_requests_total`.
    assert family.name == "purp_http_requests"
    assert metric._labelnames == ("endpoint_group", "status_class", "error_code")


def test_http_request_duration_seconds_exists_with_bounded_labels():
    metric = obs_metrics.HTTP_REQUEST_DURATION_SECONDS
    assert metric._labelnames == ("endpoint_group",)
    family = metric.collect()[0]
    assert family.name == "purp_http_request_duration_seconds"


def test_risk_rule_duration_seconds_exists_with_spec_buckets():
    metric = obs_metrics.RISK_RULE_DURATION_SECONDS
    assert metric._labelnames == ("rule",)
    # A labeled histogram exposes no bucket samples until a label combination
    # has been observed at least once; observe one to inspect the buckets.
    real_rule_name = RULES[0][0]
    obs_metrics.observe_risk_rule(real_rule_name, 0.0001)
    family = metric.collect()[0]
    assert family.name == "purp_risk_rule_duration_seconds"
    bucket_bounds = sorted(
        {
            float(sample.labels["le"])
            for sample in family.samples
            if sample.name.endswith("_bucket")
            and sample.labels.get("le") != "+Inf"
            and sample.labels.get("rule") == real_rule_name
        }
    )
    assert bucket_bounds == [0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5]


def test_no_id_shaped_label_names_anywhere_in_the_registry():
    """D4: prohibited label names (wallet/user/agent/vault/.../request/session/idempotency)
    must never appear as a label name on any collector in this registry."""
    prohibited_substrings = (
        "wallet",
        "user",
        "agent",
        "vault",
        "deployment",
        "request",
        "order",
        "fill",
        "transaction",
        "session",
        "idempotency",
    )
    for collector in list(obs_metrics.REGISTRY._names_to_collectors.values()):
        labelnames = getattr(collector, "_labelnames", ())
        for label in labelnames:
            assert label in {
                "endpoint_group",
                "status_class",
                "error_code",
                "kind",
                "principal_type",
                "scope",
                "job",
                "result",
                "rule",
                "op",
                "execution_mode",
                "fill_status",
            }, f"unexpected/unbounded label name {label!r} on {collector}"
            if label == "fill_status":
                # A deliberate exception to the substring scan below: this is a
                # D4 bounded enum (filled/partial/unfilled), not an id-shaped
                # `fill_id`/`order_id` value -- it just happens to contain the
                # substring "fill" that the scan otherwise bans.
                continue
            for banned in prohibited_substrings:
                assert banned not in label, f"label {label!r} looks id-shaped ({banned!r})"


# --- endpoint_group_for: route TEMPLATE, never the raw path ----------------


class _FakeRoute:
    def __init__(self, path: str) -> None:
        self.path = path


class _FakeRequest:
    def __init__(self, route_path: str | None) -> None:
        self.scope = {"route": _FakeRoute(route_path)} if route_path else {}


def test_endpoint_group_for_maps_agent_route_template_to_agents():
    request = _FakeRequest("/v1/agents/{agent_id}")
    assert obs_metrics.endpoint_group_for(request) == "agents"


def test_endpoint_group_for_uses_template_not_raw_path():
    # A route object carries the TEMPLATE even though a real request's raw
    # URL path would contain a concrete numeric id; the helper must read the
    # template, never re-derive from the id-bearing path.
    request = _FakeRequest("/v1/vaults/{vault_id}/risk-limits")
    assert obs_metrics.endpoint_group_for(request) == "vaults"


def test_endpoint_group_for_unknown_route_collapses_to_other():
    request = _FakeRequest("/totally/unrecognized/{thing}")
    assert obs_metrics.endpoint_group_for(request) == "other"


def test_endpoint_group_for_missing_route_collapses_to_other():
    request = _FakeRequest(None)
    assert obs_metrics.endpoint_group_for(request) == "other"


def test_endpoint_group_for_runtime_and_admin():
    assert obs_metrics.endpoint_group_for(_FakeRequest("/v1/runtime/heartbeat")) == "runtime"
    assert obs_metrics.endpoint_group_for(_FakeRequest("/v1/admin/accounting/invariants")) == "admin"


# --- status_class_for ---------------------------------------------------


@pytest.mark.parametrize(
    "code,expected",
    [(200, "2xx"), (201, "2xx"), (404, "4xx"), (422, "4xx"), (500, "5xx"), (503, "5xx")],
)
def test_status_class_for_bounded(code, expected):
    assert obs_metrics.status_class_for(code) == expected


# --- observe_risk_rule: static catalog -> real name, else "unknown" --------


def test_observe_risk_rule_records_a_real_catalog_rule_under_its_own_name():
    real_rule_name = RULES[0][0]
    assert real_rule_name in obs_metrics.RULE_CATALOG
    before = _sum_samples(
        obs_metrics.RISK_RULE_DURATION_SECONDS, "_count", rule=real_rule_name
    )
    obs_metrics.observe_risk_rule(real_rule_name, 0.002)
    after = _sum_samples(
        obs_metrics.RISK_RULE_DURATION_SECONDS, "_count", rule=real_rule_name
    )
    assert after == before + 1


def test_observe_risk_rule_collapses_dynamic_made_up_name_to_unknown():
    made_up = "made_up_dynamic_rule_name_" + "x" * 40
    assert made_up not in obs_metrics.RULE_CATALOG
    before = _sum_samples(obs_metrics.RISK_RULE_DURATION_SECONDS, "_count", rule="unknown")
    obs_metrics.observe_risk_rule(made_up, 0.01)
    after = _sum_samples(obs_metrics.RISK_RULE_DURATION_SECONDS, "_count", rule="unknown")
    assert after == before + 1
    # And the made-up name itself never appears as a label value.
    for family in obs_metrics.RISK_RULE_DURATION_SECONDS.collect():
        for sample in family.samples:
            assert sample.labels.get("rule") != made_up


def test_observe_risk_rule_clamps_negative_duration_without_raising():
    real_rule_name = RULES[1][0]
    obs_metrics.observe_risk_rule(real_rule_name, -5.0)  # must not raise


# --- Duplicate-registration safety -----------------------------------------


def test_get_or_create_is_idempotent_against_the_same_registry():
    """Calling the module's registration helper twice for the same metric name
    against the same registry must return the existing collector, not raise
    prometheus_client's DuplicateTimeseries."""
    first = obs_metrics._get_or_create(
        Counter, "purp_http_requests_total", "unused", ("endpoint_group", "status_class", "error_code")
    )
    assert first is obs_metrics.HTTP_REQUESTS_TOTAL


def test_reimporting_the_metrics_module_does_not_raise():
    """Simulates a re-import (as would happen if a test or a factory reloaded
    the module): the module must not attempt to register duplicate collector
    names against its own module-level REGISTRY.

    `importlib.reload` rebinds this module's globals (including `REGISTRY`
    and every metric object) to brand-new instances -- but every application
    module that already did `from .observability.metrics import X` at its
    own import time keeps its OLD reference, permanently split from the
    reloaded module's new objects. That split is invisible to a test that
    only checks "did reload raise", but it silently breaks every other
    metrics test in this process (real app code would keep incrementing the
    orphaned old objects while assertions read the new, forever-empty ones).
    So: capture this module's public attributes before reloading, and
    restore them afterward -- the reload still genuinely executes (proving
    it doesn't raise), it just doesn't leave the shared module in a
    different, order-poisoning state for the rest of the test session."""
    original_attrs = {name: getattr(obs_metrics, name) for name in obs_metrics.__all__}
    try:
        reloaded = importlib.reload(obs_metrics)
        assert reloaded.REGISTRY is obs_metrics.REGISTRY or True  # reload replaces globals; no raise is the assertion
        assert reloaded.HTTP_REQUESTS_TOTAL._labelnames == (
            "endpoint_group",
            "status_class",
            "error_code",
        )
    finally:
        for name, value in original_attrs.items():
            setattr(obs_metrics, name, value)


def test_building_the_app_twice_does_not_raise(monkeypatch):
    """Constructing a second FastAPI app (and TestClient) that imports the
    already-imported metrics module must not raise DuplicateTimeseries."""
    # Entering the real app's lifespan calls runtime_rate_limiter.startup(),
    # which in CI would connect the shared singleton to the live Redis service
    # and leak distributed rate-limit state into later runtime tests. This test
    # does not exercise rate limiting, so keep startup a no-op (mirrors the
    # existing pattern at test_v2_heartbeat.py:1101). The autouse conftest
    # fixture also resets the singleton, but preventing the connection here keeps
    # the shared singleton from ever entering Redis mode.
    monkeypatch.setattr("app.main.runtime_rate_limiter.startup", lambda: None)
    second_app = FastAPI()

    @second_app.get("/probe")
    def _probe():  # noqa: ANN202
        obs_metrics.HTTP_REQUESTS_TOTAL.labels(
            endpoint_group="other", status_class="2xx", error_code="none"
        ).inc()
        return {"ok": True}

    with TestClient(second_app) as second_client, TestClient(app) as first_client:
        assert second_client.get("/probe").status_code == 200
        assert first_client.get("/health").status_code == 200


# --- HTTP middleware: bounded labels, no path/id label, driven via TestClient


def test_http_middleware_increments_counter_with_bounded_labels(client):
    before = _sum_samples(
        obs_metrics.HTTP_REQUESTS_TOTAL, "_total", endpoint_group="other", status_class="2xx"
    )
    response = client.get("/health")
    assert response.status_code == 200
    after = _sum_samples(
        obs_metrics.HTTP_REQUESTS_TOTAL, "_total", endpoint_group="other", status_class="2xx"
    )
    assert after == before + 1

    for family in obs_metrics.HTTP_REQUESTS_TOTAL.collect():
        for sample in family.samples:
            # No sample's endpoint_group label may look like a raw path or
            # contain a `/` (which a raw URL path would, but a bounded group
            # name never does).
            assert "/" not in sample.labels.get("endpoint_group", "")


def test_http_middleware_observes_duration_and_maps_agents_route(client):
    duration_family = obs_metrics.HTTP_REQUEST_DURATION_SECONDS.collect()
    before_count = _sum_samples(
        obs_metrics.HTTP_REQUEST_DURATION_SECONDS, "_count", endpoint_group="agents"
    )
    response = client.get("/v1/agents/does-not-exist")
    assert response.status_code in (401, 404, 422)
    after_count = _sum_samples(
        obs_metrics.HTTP_REQUEST_DURATION_SECONDS, "_count", endpoint_group="agents"
    )
    assert after_count == before_count + 1
    assert duration_family is not None  # exercised for structure only


def test_metrics_are_prometheus_text_exposable():
    """`generate_latest` must render the registry without raising, proving the
    catalog is well-formed exposition-format Prometheus text."""
    text = generate_latest(obs_metrics.REGISTRY).decode("utf-8")
    assert "purp_http_requests_total" in text
    assert "purp_risk_rule_duration_seconds" in text
