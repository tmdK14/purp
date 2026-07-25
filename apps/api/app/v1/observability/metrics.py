"""Prometheus metric registry + catalog (Phase 6 WS3 Task 3).

D2 (approved spec): the API is single-process, so one in-process
`CollectorRegistry` is authoritative for every metric this module defines.
That registry is a **module-level singleton** (`REGISTRY`), and every metric
object is defined exactly once, guarded by :func:`_get_or_create` so that
re-importing this module (e.g. via `importlib.reload` in a test) or building
the FastAPI app more than once never raises Prometheus client's
`DuplicateTimeseries` error -- the guard looks the collector up by name in
the registry's own bookkeeping before constructing a new one.

D4 (approved spec, cardinality budget): every label on every metric here is
drawn from a small, finite, pre-declared set -- never a wallet, agent id,
vault id, deployment id, order id, request id, market symbol, or session
value. `endpoint_group_for` derives its label from the **matched route
template** (`request.scope["route"].path`), never the raw request path,
so a path containing an id (`/v1/agents/123`) always collapses to the same
bounded group (`agents`) an unrecognized/unmatched route collapses to
`other`.

Risk-rule latency (`purp_risk_rule_duration_seconds`) represents **API-process
executions only**. The separate worker process (`start_worker.py`) runs its
own risk evaluations outside this process; those are visible only in
structured logs (see `app/v1/observability/__init__.py` and
`app/v1/observability/process_guard.py`) until worker-process metrics
scraping is implemented (deferred, see the WS3 design spec D2/§6). Nothing on
this API's `/metrics` should ever be read as covering worker-only executions.
`app/v1/metrics_timing.py` remains the separate in-process decimal-timing
helper it always was; it is not converted into, or replaced by, this
histogram.
"""
from __future__ import annotations

from typing import Any, Iterable

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from ..risk.rules import RULES

#: The single Prometheus registry for this API process (D2). Every metric in
#: this module -- and only metrics defined here -- is registered against it.
REGISTRY = CollectorRegistry()

#: The static, bounded risk-rule name catalog (D4). Only names in this set
#: (the 25 deterministic rules `risk/rules.py` defines) may appear as the
#: `rule` label value; anything else -- a dynamic, made-up, or unrecognized
#: name -- collapses to `"unknown"` so the label stays finite regardless of
#: what a caller passes.
RULE_CATALOG: frozenset[str] = frozenset(name for name, _fn in RULES)

#: D4 bounded endpoint groups. `other` is the deliberate catch-all for any
#: route template this module does not recognize, so a newly added route can
#: never introduce an unbounded label value before it is triaged here.
_ENDPOINT_GROUPS: frozenset[str] = frozenset(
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
)

#: D4 bounded HTTP status classes.
_STATUS_CLASSES: tuple[str, ...] = ("1xx", "2xx", "3xx", "4xx", "5xx")


def _get_or_create(cls: type, name: str, documentation: str, labelnames: Iterable[str] = (), **kwargs: Any):
    """Return the already-registered collector named `name`, or create one.

    Prometheus client raises `DuplicateTimeseries` the second time a name is
    registered into the same `CollectorRegistry` instance. Looking the name
    up first (via the registry's own `_names_to_collectors` bookkeeping --
    the same structure `CollectorRegistry.register` consults) makes metric
    definition idempotent: calling this module's top-level code more than
    once against the same `REGISTRY` (e.g. a test that reloads the module)
    returns the existing collector instead of raising.
    """
    existing = REGISTRY._names_to_collectors.get(name)  # noqa: SLF001 - documented above
    if existing is not None:
        return existing
    return cls(name, documentation, list(labelnames), registry=REGISTRY, **kwargs)


# --- HTTP -------------------------------------------------------------------

HTTP_REQUESTS_TOTAL = _get_or_create(
    Counter,
    "purp_http_requests_total",
    "Total HTTP requests handled by the API process.",
    ("endpoint_group", "status_class", "error_code"),
)

HTTP_REQUEST_DURATION_SECONDS = _get_or_create(
    Histogram,
    "purp_http_request_duration_seconds",
    "HTTP request duration in seconds, by matched route group.",
    ("endpoint_group",),
)

# --- Auth/authz ---------------------------------------------------------

AUTH_FAILURES_TOTAL = _get_or_create(
    Counter,
    "purp_auth_failures_total",
    "Authentication failures by mechanism category.",
    ("kind",),
)

ADMIN_AUTH_FAILURES_TOTAL = _get_or_create(
    Counter,
    "purp_admin_auth_failures_total",
    "Admin authentication failures by principal category.",
    ("principal_type",),
)

RATE_LIMIT_REJECTIONS_TOTAL = _get_or_create(
    Counter,
    "purp_rate_limit_rejections_total",
    "Requests rejected by a rate limiter, by bounded surface.",
    ("scope",),
)

# --- Runtime --------------------------------------------------------------

RUNTIME_HEARTBEATS_TOTAL = _get_or_create(
    Counter,
    "purp_runtime_heartbeats_total",
    "Runtime heartbeats received, by result.",
    ("result",),
)

RUNTIME_HEARTBEAT_STALE_AGENTS = _get_or_create(
    Gauge,
    "purp_runtime_heartbeat_stale_agents",
    "Current count of agents with a stale runtime heartbeat.",
)

INTENTS_TOTAL = _get_or_create(
    Counter,
    "purp_intents_total",
    "Trade intents decided, by result (approved/rejected).",
    ("result",),
)

INTENT_REJECTIONS_TOTAL = _get_or_create(
    Counter,
    "purp_intent_rejections_total",
    "Trade intent rejections, by error code.",
    ("error_code",),
)

# --- Execution --------------------------------------------------------------

PAPER_ORDERS_TOTAL = _get_or_create(
    Counter,
    "purp_paper_orders_total",
    "Paper orders placed, by fill outcome.",
    ("fill_status",),
)

PAPER_FILLS_TOTAL = _get_or_create(
    Counter,
    "purp_paper_fills_total",
    "Paper fills recorded, by result.",
    ("result",),
)

EXECUTION_FAILURES_TOTAL = _get_or_create(
    Counter,
    "purp_execution_failures_total",
    "Execution failures, by result.",
    ("result",),
)

# --- Risk-rule latency ------------------------------------------------------

#: Buckets per the approved spec (§3), tuned for a sub-millisecond-to-low-
#: seconds decision path.
_RISK_RULE_BUCKETS: tuple[float, ...] = (
    0.001,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
)

RISK_RULE_DURATION_SECONDS = _get_or_create(
    Histogram,
    "purp_risk_rule_duration_seconds",
    (
        "Per-rule risk evaluation duration in seconds, API-process executions "
        "only (see module docstring)."
    ),
    ("rule",),
    buckets=_RISK_RULE_BUCKETS,
)

# --- Vault/accounting ---------------------------------------------------

DEPOSITS_TOTAL = _get_or_create(
    Counter, "purp_deposits_total", "Deposits processed, by result.", ("result",)
)
WITHDRAWALS_TOTAL = _get_or_create(
    Counter, "purp_withdrawals_total", "Withdrawals processed, by result.", ("result",)
)
NAV_UNAVAILABLE_TOTAL = _get_or_create(
    Counter, "purp_nav_unavailable_total", "Count of NAV-unavailable occurrences."
)
ACCOUNTING_INVARIANT_FAILURES_TOTAL = _get_or_create(
    Counter,
    "purp_accounting_invariant_failures_total",
    "Count of accounting invariant check failures.",
)
RECONCILIATION_MISMATCH_TOTAL = _get_or_create(
    Counter,
    "purp_reconciliation_mismatch_total",
    "Count of execution-reconciliation mismatches detected.",
)
FEE_FAILURES_TOTAL = _get_or_create(
    Counter, "purp_fee_failures_total", "Count of fee-processing failures."
)

# --- Jobs ---------------------------------------------------------------

JOB_RUNS_TOTAL = _get_or_create(
    Counter,
    "purp_job_runs_total",
    "Background job runs (API-process jobs only), by job and result.",
    ("job", "result"),
)
JOB_DURATION_SECONDS = _get_or_create(
    Histogram,
    "purp_job_duration_seconds",
    "Background job duration in seconds (API-process jobs only), by job.",
    ("job",),
)
JOB_LAST_SUCCESS_TIMESTAMP = _get_or_create(
    Gauge,
    "purp_job_last_success_timestamp",
    "Unix timestamp of the last successful run of a job.",
    ("job",),
)
MARKETPLACE_REFRESH_TIMESTAMP = _get_or_create(
    Gauge,
    "purp_marketplace_refresh_timestamp",
    "Unix timestamp of the last marketplace cache refresh.",
)

# --- SSE ------------------------------------------------------------------

SSE_CONNECTIONS = _get_or_create(
    Gauge, "purp_sse_connections", "Current count of open SSE connections."
)
SSE_ERRORS_TOTAL = _get_or_create(
    Counter, "purp_sse_errors_total", "Count of SSE stream errors."
)

# --- DB ---------------------------------------------------------------------

DB_ERRORS_TOTAL = _get_or_create(
    Counter, "purp_db_errors_total", "Database errors, by bounded operation class.", ("op",)
)


def endpoint_group_for(request: Any) -> str:
    """Bounded `endpoint_group` label for `request`, derived from its ROUTE TEMPLATE.

    Reads `request.scope["route"].path` -- the template Starlette's router
    matched (e.g. `/v1/agents/{agent_id}`), set on the scope once routing
    completes -- never the raw `request.url.path`, so an id embedded in the
    path can never leak into a label value. When no route matched (404, or
    called before routing has run) this returns `"other"`.
    """
    scope = getattr(request, "scope", None) or {}
    route = scope.get("route")
    template = getattr(route, "path", None)
    if not template:
        return "other"

    segments = [segment for segment in template.strip("/").split("/") if segment]
    if segments and segments[0] == "v1":
        segments = segments[1:]
    if not segments:
        return "other"

    head = segments[0]

    if head == "runtime":
        group = "runtime"
    elif head == "admin":
        group = "admin"
    elif head == "explore":
        group = "explore"
    elif head == "public":
        # Public marketplace read surface -- part of the explore experience.
        group = "explore"
    elif head == "developers":
        group = "developers"
    elif head == "portfolio":
        group = "investor"
    elif head == "vaults":
        # Investor deposit/withdrawal actions vs. vault-admin/state actions
        # share the `/v1/vaults/{vault_id}/...` prefix; the third segment
        # (the action) distinguishes them.
        action = segments[2] if len(segments) > 2 else ""
        if action in {"deposits", "deposit", "withdrawals", "withdrawal"}:
            group = "investor"
        else:
            group = "vaults"
    elif head == "agents":
        group = "agents"
    elif head == "auth":
        group = "auth"
    elif head == "jobs":
        group = "jobs"
    elif "stream" in segments or "events" in segments or head == "sse":
        group = "sse"
    else:
        group = "other"

    return group if group in _ENDPOINT_GROUPS else "other"


def status_class_for(status_code: int) -> str:
    """Bounded `status_class` label (`1xx`..`5xx`) for an HTTP status code."""
    try:
        leading_digit = int(status_code) // 100
    except (TypeError, ValueError):
        return "5xx"
    candidate = f"{leading_digit}xx"
    return candidate if candidate in _STATUS_CLASSES else "5xx"


def observe_risk_rule(rule: str, seconds: float) -> None:
    """Observe one risk-rule execution's duration in the API-process histogram.

    `rule` is normalized against the static bounded catalog
    (`app/v1/risk/rules.py::RULES`, mirrored here as `RULE_CATALOG`): any
    name outside that finite set -- a dynamically constructed name, a typo,
    a future/unknown rule -- collapses to `rule="unknown"` so the label
    never grows unbounded. `seconds` is clamped to a non-negative float
    (a monotonic clock cannot legitimately produce a negative duration, but
    a caller error must never crash the observation).
    """
    normalized = rule if rule in RULE_CATALOG else "unknown"
    duration = float(seconds)
    if duration < 0:
        duration = 0.0
    RISK_RULE_DURATION_SECONDS.labels(rule=normalized).observe(duration)


def reset_metrics() -> None:
    """Test-support helper: reset every collector on `REGISTRY` to its
    just-registered (no observations) state.

    This is a **pure test-support helper** -- nothing in the application
    calls it, and calling it has zero effect on runtime metric emission or
    any other application behavior. It exists solely so the metrics test
    suite (`test_metrics_registry.py`, `test_metrics_endpoint.py`,
    `test_metrics_events.py`, `test_metrics_cardinality.py`) can start each
    test from a clean, empty registry: `REGISTRY` is a module-level
    singleton (see the module docstring), so without an explicit reset,
    counters/histograms accumulate across tests (and across test files
    sharing the same process), making order-dependent, absolute-value
    assertions fragile.

    For a metric with label names, `.clear()` (prometheus_client's own API)
    drops every observed label combination. For a metric with NO label names
    (a single un-labeled series), `.clear()` is a no-op by design in
    prometheus_client, so this resets that single value directly instead
    (`Counter.reset()`; `Gauge.set(0)`).
    """
    seen: set[int] = set()
    for collector in REGISTRY._names_to_collectors.values():  # noqa: SLF001 - see _get_or_create
        if id(collector) in seen:
            continue
        seen.add(id(collector))
        if getattr(collector, "_labelnames", ()):
            collector.clear()
        elif isinstance(collector, Counter):
            collector.reset()
        elif isinstance(collector, Gauge):
            collector.set(0)


__all__ = [
    "REGISTRY",
    "RULE_CATALOG",
    "HTTP_REQUESTS_TOTAL",
    "HTTP_REQUEST_DURATION_SECONDS",
    "AUTH_FAILURES_TOTAL",
    "ADMIN_AUTH_FAILURES_TOTAL",
    "RATE_LIMIT_REJECTIONS_TOTAL",
    "RUNTIME_HEARTBEATS_TOTAL",
    "RUNTIME_HEARTBEAT_STALE_AGENTS",
    "INTENTS_TOTAL",
    "INTENT_REJECTIONS_TOTAL",
    "PAPER_ORDERS_TOTAL",
    "PAPER_FILLS_TOTAL",
    "EXECUTION_FAILURES_TOTAL",
    "RISK_RULE_DURATION_SECONDS",
    "DEPOSITS_TOTAL",
    "WITHDRAWALS_TOTAL",
    "NAV_UNAVAILABLE_TOTAL",
    "ACCOUNTING_INVARIANT_FAILURES_TOTAL",
    "RECONCILIATION_MISMATCH_TOTAL",
    "FEE_FAILURES_TOTAL",
    "JOB_RUNS_TOTAL",
    "JOB_DURATION_SECONDS",
    "JOB_LAST_SUCCESS_TIMESTAMP",
    "MARKETPLACE_REFRESH_TIMESTAMP",
    "SSE_CONNECTIONS",
    "SSE_ERRORS_TOTAL",
    "DB_ERRORS_TOTAL",
    "endpoint_group_for",
    "status_class_for",
    "observe_risk_rule",
    "reset_metrics",
]
