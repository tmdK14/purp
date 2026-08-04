"""Phase 6 WS3 Task 6: cardinality budget + secret/id-leak enforcement (D4).

This suite is a standing guard: it proves the entire metric catalog stays
within the D4 finite label-value sets, that no id-shaped or secret-shaped
value can ever reach a metric name/label, and that pouring hundreds of
distinct synthetic inputs through the app never grows the number of
distinct label-value combinations for an affected metric beyond its bounded
catalog. If any assertion here ever goes RED because a real out-of-set
label value, an id-shaped label, a secret in the exposition body, or
unbounded series growth is observed, that is a genuine regression -- the
metric (not this test) must be fixed.

Categories (owner execution gates, task-6 brief):
  1. Catalog validation for metric NAMES and label NAMES.
  2. Finite allowed-value validation for bounded labels.
  3. Dynamic route-id leakage.
  4. Wallet/address-like value leakage.
  5. Token/secret pattern scan of the full exposition text.
  6. Large synthetic input -> bounded series count.
  7. Duplicate-registry safety.
  8. Unknown-value collapse (`rule="unknown"`, `endpoint_group="other"`).
"""
from __future__ import annotations

import importlib
import re

import pytest
from fastapi.testclient import TestClient
from prometheus_client.exposition import generate_latest

from app.main import app
from app.v1.errors import ErrorCode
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


def _all_samples():
    """Yield every (metric_name, sample) pair across the whole registry."""
    for family in obs_metrics.REGISTRY.collect():
        for sample in family.samples:
            yield family.name, sample


# ---------------------------------------------------------------------------
# 1. Catalog validation: metric NAMES and label NAMES
# ---------------------------------------------------------------------------

#: The exact `purp_*` metric-name catalog this module defines (base family
#: names, i.e. counters/histograms without their `_total`/`_bucket`/`_sum`/
#: `_count` suffixes -- matching how `prometheus_client` reports family
#: names via `.collect()`).
_EXPECTED_METRIC_FAMILIES: frozenset[str] = frozenset(
    {
        "purp_http_requests",
        "purp_http_request_duration_seconds",
        "purp_auth_failures",
        "purp_admin_auth_failures",
        "purp_rate_limit_rejections",
        "purp_runtime_heartbeats",
        "purp_runtime_heartbeat_stale_agents",
        "purp_intents",
        "purp_intent_rejections",
        "purp_paper_orders",
        "purp_paper_fills",
        "purp_execution_failures",
        "purp_risk_rule_duration_seconds",
        "purp_deposits",
        "purp_withdrawals",
        "purp_nav_unavailable",
        "purp_accounting_invariant_failures",
        "purp_reconciliation_mismatch",
        "purp_fee_failures",
        "purp_job_runs",
        "purp_job_duration_seconds",
        "purp_job_last_success_timestamp",
        "purp_marketplace_refresh_timestamp",
        "purp_sse_connections",
        "purp_sse_errors",
        "purp_db_errors",
    }
)

#: D4's exact allowed label NAME set (never an id/secret-shaped name).
_ALLOWED_LABEL_NAMES: frozenset[str] = frozenset(
    {
        "endpoint_group",
        "status_class",
        "error_code",
        "execution_mode",
        "job",
        "result",
        "principal_type",
        "kind",
        "scope",
        "op",
        "rule",
        "fill_status",
    }
)


def test_every_registered_metric_name_is_in_the_purp_catalog():
    for family in obs_metrics.REGISTRY.collect():
        assert family.name in _EXPECTED_METRIC_FAMILIES, (
            f"unexpected metric family {family.name!r} not in the D4 catalog"
        )
        assert family.name.startswith("purp_"), f"metric {family.name!r} must be purp_*"


def test_every_declared_catalog_metric_is_actually_registered():
    registered = {family.name for family in obs_metrics.REGISTRY.collect()}
    missing = _EXPECTED_METRIC_FAMILIES - registered
    assert not missing, f"catalog metrics never registered: {missing}"


def test_every_label_name_on_every_metric_is_in_the_d4_allowed_set():
    for collector in list(obs_metrics.REGISTRY._names_to_collectors.values()):
        labelnames = getattr(collector, "_labelnames", ())
        for label in labelnames:
            assert label in _ALLOWED_LABEL_NAMES, (
                f"label name {label!r} on {collector} is not in the D4 allowed set"
            )


# ---------------------------------------------------------------------------
# 2. Finite allowed-value validation for bounded labels
# ---------------------------------------------------------------------------

_JOB_VALUES: frozenset[str] = frozenset(
    {
        "collect",
        "janitor",
        "wallet_intelligence",
        "wallet_discovery",
        "wallet_events",
        "execution_sync",
        "agent_worker",
        "runtime_health",
        "source_refresh",
        "reconcile",
        "marketplace_cache",
        "vault_accounting",
        "paper_engine",
    }
)

_BOUNDED_VALUE_SETS: dict[str, frozenset[str]] = {
    "endpoint_group": frozenset(
        {
            "runtime",
            "auth",
            "admin",
            "explore",
            "investor",
            "agents",
            "vaults",
            "jobs",
            "developers",
            "sse",
            "other",
        }
    ),
    "status_class": frozenset({"1xx", "2xx", "3xx", "4xx", "5xx"}),
    "result": frozenset({"success", "failure", "skipped", "partial", "approved", "rejected"}),
    "principal_type": frozenset({"wallet", "runtime", "human_admin", "machine_admin", "none"}),
    "kind": frozenset({"wallet", "runtime", "session"}),
    "scope": frozenset(
        {"runtime_preauth", "runtime_credential", "mutation", "admin_login", "other"}
    ),
    "op": frozenset({"read", "write", "migrate", "connect"}),
    "fill_status": frozenset({"filled", "partial", "unfilled"}),
    "job": _JOB_VALUES,
}

# `error_code` and `rule` are validated against their own dynamic sources,
# not a hand-copied literal set (see the dedicated tests below).
_ERROR_CODE_ALLOWED = frozenset({e.value for e in ErrorCode}) | {"none"}
_RULE_ALLOWED = obs_metrics.RULE_CATALOG | {"unknown"}


def _drive_the_app_to_exercise_labels(client: TestClient) -> None:
    """Hit enough real surfaces (success + auth-failure + not-found + rate
    limit + admin) to populate a representative spread of label values, then
    also call the emission helpers directly for paths that need real
    domain state (deposits/withdrawals/paper orders/etc. are exercised more
    thoroughly by `test_metrics_events.py`; this suite only needs *some*
    real observed values per bounded label to validate against the set,
    plus the direct-helper calls below for completeness)."""
    client.get("/health")
    client.get("/v1/agents/does-not-exist")
    client.get("/v1/agents/999999999")
    client.get("/v1/vaults/999999999/nav")
    client.get("/v1/runtime/heartbeat")
    client.get("/totally/unknown/route/xyz")
    client.get("/v1/admin/accounting/invariants")

    # Direct helper/metric calls to guarantee every bounded label gets at
    # least one observed value from *this* test run, independent of what
    # other test modules may or may not have already emitted into the
    # shared, module-level `REGISTRY`.
    obs_metrics.AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
    obs_metrics.AUTH_FAILURES_TOTAL.labels(kind="runtime").inc()
    obs_metrics.AUTH_FAILURES_TOTAL.labels(kind="session").inc()
    obs_metrics.ADMIN_AUTH_FAILURES_TOTAL.labels(principal_type="none").inc()
    obs_metrics.ADMIN_AUTH_FAILURES_TOTAL.labels(principal_type="human_admin").inc()
    # `mutation` is emitted as a direct literal by the mutation-rate-limit
    # middleware (main.py); every other scope comes from `_scope_for_key`.
    obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL.labels(scope="mutation").inc()
    # Route the prefix-derived scopes through the REAL emission logic so the
    # finite-value guard observes exactly what production emits
    # (runtime_preauth / runtime_credential / admin_login / other), not
    # hand-picked literals. Keys mirror the real limiter call sites.
    from app.v1.rate_limit import _scope_for_key

    for _key in ("preauth:abc", "credential:abc", "admin-approve:abc", "active:abc"):
        obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL.labels(scope=_scope_for_key(_key)).inc()
    obs_metrics.RUNTIME_HEARTBEATS_TOTAL.labels(result="success").inc()
    obs_metrics.RUNTIME_HEARTBEATS_TOTAL.labels(result="failure").inc()
    obs_metrics.INTENTS_TOTAL.labels(result="approved").inc()
    obs_metrics.INTENTS_TOTAL.labels(result="rejected").inc()
    obs_metrics.PAPER_ORDERS_TOTAL.labels(fill_status="filled").inc()
    obs_metrics.PAPER_ORDERS_TOTAL.labels(fill_status="partial").inc()
    obs_metrics.PAPER_ORDERS_TOTAL.labels(fill_status="unfilled").inc()
    obs_metrics.PAPER_FILLS_TOTAL.labels(result="success").inc()
    obs_metrics.EXECUTION_FAILURES_TOTAL.labels(result="failure").inc()
    obs_metrics.DEPOSITS_TOTAL.labels(result="success").inc()
    obs_metrics.WITHDRAWALS_TOTAL.labels(result="success").inc()
    obs_metrics.JOB_RUNS_TOTAL.labels(job="collect", result="success").inc()
    obs_metrics.JOB_RUNS_TOTAL.labels(job="reconcile", result="failure").inc()
    obs_metrics.DB_ERRORS_TOTAL.labels(op="read").inc()
    obs_metrics.DB_ERRORS_TOTAL.labels(op="write").inc()
    obs_metrics.observe_risk_rule(RULES[0][0], 0.001)


def test_all_observed_bounded_label_values_are_within_their_finite_set(client):
    _drive_the_app_to_exercise_labels(client)

    for metric_name, sample in _all_samples():
        for label_name, label_value in sample.labels.items():
            if label_name not in _BOUNDED_VALUE_SETS:
                continue
            allowed = _BOUNDED_VALUE_SETS[label_name]
            assert label_value in allowed, (
                f"{metric_name}: label {label_name}={label_value!r} is outside "
                f"the D4 finite set {sorted(allowed)}"
            )


def test_error_code_label_values_are_within_the_errorcode_enum_or_none(client):
    _drive_the_app_to_exercise_labels(client)
    obs_metrics.INTENT_REJECTIONS_TOTAL.labels(error_code=ErrorCode.RISK_REJECTED.value).inc()
    obs_metrics.HTTP_REQUESTS_TOTAL.labels(
        endpoint_group="other", status_class="4xx", error_code="none"
    ).inc()

    for metric_name, sample in _all_samples():
        error_code = sample.labels.get("error_code")
        if error_code is None:
            continue
        assert error_code in _ERROR_CODE_ALLOWED, (
            f"{metric_name}: error_code={error_code!r} is not in ErrorCode ∪ 'none'"
        )


def test_db_error_op_label_values_from_the_real_emission_paths_stay_in_the_d4_set(monkeypatch):
    """Closes the guard blind spot: rather than only asserting on synthetic
    `op=` values chosen by this test file, drive the REAL emission call
    sites in `app/database.py` (`init_db`'s migration-retry loop and
    `get_session`'s connection-error path) and assert the `op` value they
    actually emit stays within the D4 finite set. If either call site is
    ever changed to emit an out-of-set value (e.g. "migration" or "session"
    instead of "migrate"/"connect"), this test goes RED."""
    from sqlalchemy.exc import OperationalError

    from app import database as db_module

    # --- init_db's migration-retry path -> op="migrate" ---------------------
    def _always_fails() -> None:
        raise OperationalError("SELECT 1", {}, Exception("db not ready"))

    monkeypatch.setattr(db_module, "migrate", _always_fails)
    with pytest.raises(OperationalError):
        db_module.init_db(max_attempts=1, delay=0.0)

    # --- get_session's connection-error path -> op="connect" ---------------
    gen = db_module.get_session()
    next(gen)  # advance to the `yield session` point
    with pytest.raises(OperationalError):
        gen.throw(OperationalError("SELECT 1", {}, Exception("connection lost")))

    op_values_seen = {
        sample.labels["op"]
        for family in obs_metrics.DB_ERRORS_TOTAL.collect()
        for sample in family.samples
        if "op" in sample.labels
    }
    assert op_values_seen, "expected at least one op value emitted by the real code paths"
    for op_value in op_values_seen:
        assert op_value in _BOUNDED_VALUE_SETS["op"], (
            f"db.py emitted op={op_value!r}, outside the D4 set "
            f"{sorted(_BOUNDED_VALUE_SETS['op'])}"
        )
    assert "migrate" in op_values_seen
    assert "connect" in op_values_seen


def test_rule_label_values_are_within_the_risk_rule_catalog_or_unknown(client):
    obs_metrics.observe_risk_rule(RULES[1][0], 0.002)
    obs_metrics.observe_risk_rule("a-completely-made-up-rule-name", 0.003)

    for metric_name, sample in _all_samples():
        rule = sample.labels.get("rule")
        if rule is None:
            continue
        assert rule in _RULE_ALLOWED, (
            f"{metric_name}: rule={rule!r} is not in RULE_CATALOG ∪ 'unknown'"
        )


# ---------------------------------------------------------------------------
# 3. Dynamic route-id leakage
# ---------------------------------------------------------------------------


def test_dynamic_route_ids_never_become_a_label_value(client):
    id_bearing_paths = [
        "/v1/agents/1",
        "/v1/agents/482913",
        "/v1/agents/not-a-real-agent-id",
        "/v1/vaults/1/nav",
        "/v1/vaults/482913/nav",
        "/v1/vaults/1/performance",
    ]
    for path in id_bearing_paths:
        client.get(path)

    id_shape = re.compile(r"^\d+$")
    for metric_name, sample in _all_samples():
        for label_name, label_value in sample.labels.items():
            assert "/" not in label_value, (
                f"{metric_name}.{label_name}={label_value!r} looks like a raw path"
            )
            assert not id_shape.match(label_value), (
                f"{metric_name}.{label_name}={label_value!r} looks like a raw numeric id"
            )
            for path in id_bearing_paths:
                assert label_value != path
                assert path not in label_value

    # And the bounded groups these routes DO map to stay in the D4 set.
    endpoint_groups_seen = {
        sample.labels["endpoint_group"]
        for _, sample in _all_samples()
        if "endpoint_group" in sample.labels
    }
    assert endpoint_groups_seen <= _BOUNDED_VALUE_SETS["endpoint_group"]


# ---------------------------------------------------------------------------
# 4. Wallet/address-like value leakage
# ---------------------------------------------------------------------------

_WALLET_SHAPE = re.compile(r"0x[0-9a-fA-F]{40}")


def test_no_wallet_address_shaped_label_value_after_wallet_authed_paths(client):
    fake_wallet = "0x" + "a1b2c3d4" * 5  # 40 hex chars
    assert _WALLET_SHAPE.fullmatch(fake_wallet)

    client.get(f"/v1/agents/{fake_wallet}")
    client.get("/v1/auth/nonce", params={"wallet": fake_wallet})
    client.post("/v1/auth/verify", json={"wallet": fake_wallet, "signature": "0xdead"})
    client.get("/v1/wallets/wallets", headers={"X-Wallet-Address": fake_wallet})

    body = generate_latest(obs_metrics.REGISTRY).decode("utf-8")
    assert _WALLET_SHAPE.search(body) is None, "a wallet-shaped value leaked into metrics text"

    for _, sample in _all_samples():
        for label_value in sample.labels.values():
            assert not _WALLET_SHAPE.search(label_value), (
                f"wallet-shaped label value: {label_value!r}"
            )


# ---------------------------------------------------------------------------
# 5. Token/secret pattern scan of the full exposition text
# ---------------------------------------------------------------------------

_SECRET_PATTERNS = [
    re.compile(r"purp_live_\S+"),
    re.compile(r"purp_test_\S+"),
    re.compile(r"purp_adm_\S+"),
    re.compile(r"Bearer\s+\S+"),
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"[0-9a-fA-F]{32,}"),
]


def test_no_secret_or_token_shaped_pattern_anywhere_in_the_exposition_text(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_token", "purp_test_should_never_appear_in_body")
    monkeypatch.setattr(settings, "admin_token", "purp_adm_should_never_appear_either")

    _drive_the_app_to_exercise_labels(client)
    client.get(
        "/v1/agents/1",
        headers={"Authorization": "Bearer some-token-value-that-must-not-leak"},
    )

    body = generate_latest(obs_metrics.REGISTRY).decode("utf-8")

    assert "purp_test_should_never_appear_in_body" not in body
    assert "purp_adm_should_never_appear_either" not in body
    for pattern in _SECRET_PATTERNS:
        match = pattern.search(body)
        assert match is None, f"secret/token-shaped text found in metrics body: {match}"


# ---------------------------------------------------------------------------
# 6. Large synthetic input -> bounded series count
# ---------------------------------------------------------------------------


def _series_count(metric) -> int:
    total = 0
    for family in metric.collect():
        total += len(family.samples)
    return total


def test_500_distinct_unknown_rule_names_collapse_to_one_bounded_series():
    # Establish the `rule="unknown"` series' baseline first: with a freshly
    # reset registry (isolation fixture, this file), NO series exists yet for
    # this histogram, so the very first observation of any kind necessarily
    # creates one -- that alone would never prove boundedness. Observing one
    # unknown rule up front gives `before` a real, already-existing
    # `rule="unknown"` series to measure the flood against.
    obs_metrics.observe_risk_rule("synthetic-unknown-rule-baseline", 0.001)
    before = _series_count(obs_metrics.RISK_RULE_DURATION_SECONDS)
    for i in range(500):
        obs_metrics.observe_risk_rule(f"synthetic-unknown-rule-{i}", 0.001)
    after = _series_count(obs_metrics.RISK_RULE_DURATION_SECONDS)

    # 500 distinct made-up names must NOT add 500 new series: every one of
    # them collapses into the single existing `rule="unknown"` series, so
    # the total sample count for this metric is unchanged by the flood.
    assert after == before, (
        f"series count grew from {before} to {after} after 500 unknown rule names "
        "-- the rule label is no longer bounded"
    )

    distinct_rule_values = {
        sample.labels["rule"]
        for family in obs_metrics.RISK_RULE_DURATION_SECONDS.collect()
        for sample in family.samples
        if "rule" in sample.labels
    }
    assert len(distinct_rule_values) <= len(obs_metrics.RULE_CATALOG) + 1


def test_500_distinct_agent_ids_do_not_grow_endpoint_group_series(client):
    before = _series_count(obs_metrics.HTTP_REQUESTS_TOTAL)
    for i in range(500):
        client.get(f"/v1/agents/synthetic-agent-{i}")
    after = _series_count(obs_metrics.HTTP_REQUESTS_TOTAL)

    # The number of distinct label-value COMBINATIONS this metric can ever
    # carry is bounded by |endpoint_group| * |status_class| * |error_code|
    # -- nowhere near the 500 distinct ids just sent through it.
    max_possible_series = (
        len(_BOUNDED_VALUE_SETS["endpoint_group"])
        * len(_BOUNDED_VALUE_SETS["status_class"])
        * (len(_ERROR_CODE_ALLOWED))
    )
    assert after <= max_possible_series
    # The growth from this flood specifically must be small (at most a
    # handful of new bounded combinations), never anywhere close to 500.
    assert after - before < 20, (
        f"series grew by {after - before} after 500 distinct agent ids -- "
        "endpoint_group must not be tracking raw ids"
    )


# ---------------------------------------------------------------------------
# 7. Duplicate-registry safety
# ---------------------------------------------------------------------------


def test_reimporting_metrics_module_twice_does_not_raise_and_keeps_series_stable():
    """A full module reload rebuilds a fresh module-level `REGISTRY` (as it
    would on a process restart), so prior observations are legitimately not
    carried over -- what must stay stable is that reloading twice in a row
    never raises `DuplicateTimeseries` and the catalog's shape (names,
    label names) is exactly the same after each reload.

    `importlib.reload` rebinds this module's globals (including `REGISTRY`
    and every metric object) to brand-new instances -- but every application
    module that already did `from .observability.metrics import X` at its
    own import time keeps its OLD reference, permanently split from the
    reloaded module's new objects. That split is invisible to this test (it
    only checks reload-doesn't-raise and shape-stability), but it silently
    breaks every other metrics test in this process (real app code would
    keep incrementing the orphaned old objects while assertions read the
    new, forever-empty ones). So: capture this module's public attributes
    before reloading, and restore them afterward -- both reloads still
    genuinely execute (proving they don't raise and the shape is stable),
    they just don't leave the shared module in a different, order-poisoning
    state for the rest of the test session."""
    original_attrs = {name: getattr(obs_metrics, name) for name in obs_metrics.__all__}
    try:
        importlib.reload(obs_metrics)
        first_reload_families = {
            family.name for family in obs_metrics.REGISTRY.collect()
        }
        first_labelnames = obs_metrics.HTTP_REQUESTS_TOTAL._labelnames

        importlib.reload(obs_metrics)
        second_reload_families = {
            family.name for family in obs_metrics.REGISTRY.collect()
        }
        second_labelnames = obs_metrics.HTTP_REQUESTS_TOTAL._labelnames

        assert first_reload_families == second_reload_families == _EXPECTED_METRIC_FAMILIES
        assert first_labelnames == second_labelnames == (
            "endpoint_group",
            "status_class",
            "error_code",
        )

        # And re-registering the SAME already-registered name against the SAME
        # (post-reload) registry instance is idempotent -- no DuplicateTimeseries.
        from prometheus_client import Counter

        same = obs_metrics._get_or_create(
            Counter,
            "purp_http_requests_total",
            "unused",
            ("endpoint_group", "status_class", "error_code"),
        )
        assert same is obs_metrics.HTTP_REQUESTS_TOTAL
    finally:
        for name, value in original_attrs.items():
            setattr(obs_metrics, name, value)


def test_building_the_app_a_second_time_does_not_raise(client):
    from fastapi import FastAPI

    second_app = FastAPI()

    @second_app.get("/probe")
    def _probe():  # noqa: ANN202
        obs_metrics.HTTP_REQUESTS_TOTAL.labels(
            endpoint_group="other", status_class="2xx", error_code="none"
        ).inc()
        return {"ok": True}

    with TestClient(second_app) as second_client:
        assert second_client.get("/probe").status_code == 200
    assert client.get("/health").status_code == 200


# ---------------------------------------------------------------------------
# 8. Unknown-value collapse
# ---------------------------------------------------------------------------


def test_observe_risk_rule_100_distinct_made_up_names_yields_one_extra_series():
    before_unknown = None
    for family in obs_metrics.RISK_RULE_DURATION_SECONDS.collect():
        for sample in family.samples:
            if sample.name.endswith("_count") and sample.labels.get("rule") == "unknown":
                before_unknown = sample.value

    for i in range(100):
        obs_metrics.observe_risk_rule(f"made-up-{i}-{'x' * 20}", 0.001)

    after_unknown = None
    distinct_rule_values = set()
    for family in obs_metrics.RISK_RULE_DURATION_SECONDS.collect():
        for sample in family.samples:
            if "rule" in sample.labels:
                distinct_rule_values.add(sample.labels["rule"])
            if sample.name.endswith("_count") and sample.labels.get("rule") == "unknown":
                after_unknown = sample.value

    assert after_unknown == (before_unknown or 0) + 100
    assert "unknown" in distinct_rule_values
    for i in range(100):
        assert f"made-up-{i}-{'x' * 20}" not in distinct_rule_values


class _FakeRoute:
    def __init__(self, path: str) -> None:
        self.path = path


class _FakeRequest:
    def __init__(self, route_path: str | None) -> None:
        self.scope = {"route": _FakeRoute(route_path)} if route_path else {}


@pytest.mark.parametrize(
    "route_template",
    [
        "/totally/unrecognized/{thing}",
        "/v2/something/{id}",
        "/random",
        None,
    ],
)
def test_endpoint_group_for_unknown_routes_always_collapses_to_other(route_template):
    request = _FakeRequest(route_template)
    assert obs_metrics.endpoint_group_for(request) == "other"


def test_metrics_are_still_prometheus_text_exposable_after_all_the_flooding(client):
    text = generate_latest(obs_metrics.REGISTRY).decode("utf-8")
    assert "purp_http_requests_total" in text
    assert "purp_risk_rule_duration_seconds" in text
