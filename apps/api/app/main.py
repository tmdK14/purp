"""FastAPI application entrypoint for purp.win.

purp.win ranks perpetual-futures markets by objective trading conditions
(liquidity, spread, OI, funding, volume, depth, basis, volatility, flow).
This is a market-intelligence / ranking layer — NOT trading or price prediction.
"""
from __future__ import annotations

import asyncio
import hmac
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from .api import (
    routes_agents, routes_alerts, routes_assets, routes_auth, routes_launchpad,
    routes_live_execution, routes_marketplace, routes_markets, routes_venues,
    routes_wallets,
)
from .config import (
    runtime_credential_config_status,
    settings,
    validate_database_config,
    validate_metrics_config,
    validate_privy_config,
    validate_production_config,
)
from .database import get_session, init_db
from .jobs.collect_snapshots import collect_once
from .jobs.wallet_discovery import discover_wallets_once
from .jobs.wallet_intelligence import collect_wallet_intelligence_once
from .jobs.wallet_events import wallet_event_stream_loop
from .jobs.agent_worker import agent_worker_loop, run_due_deployments_once
from .jobs.runtime_health import runtime_health_loop
from .schemas import CollectResult
from .v1 import admin_login as v1_admin_login
from .v1 import admin_routes as v1_admin_routes
from .v1 import public_routes as v1_public_routes
from .v1 import routes as v1_routes
from .v1 import runtime_routes as v1_runtime_routes
from .v1.live import routes_commands as v1_live_commands
from .v1.live import routes_comms as v1_live_comms
from .v1.live import routes_emergency as v1_live_emergency
from .v1.live import routes_funding as v1_live_funding
from .v1.live import routes_governance as v1_live_governance
from .v1.live import routes_account as v1_live_account
from .v1.live import routes_overview as v1_live_overview
from .v1.live import routes_portfolio as v1_live_portfolio
from .v1.live import routes_proposals as v1_live_proposals
from .v1.live import routes_read as v1_live_read
from .v1.live import routes_reconciliation as v1_live_reconciliation
from .v1.live import routes_risk as v1_live_risk
from .v1.live import routes_strategy as v1_live_strategy
from .v1.live.errors import LiveApiError
from .v1.admin_auth import AdminPrincipal, require_machine_admin
from .v1.errors import ErrorCode, V1Error, error_response, request_id
from .v1.observability import metrics as obs_metrics
from .v1.observability.logging import (
    REQUEST_ID,
    configure_logging,
    get_logger,
    log_event,
)
from .v1.observability.process_guard import assert_single_process
from .v1.rate_limit import RuntimeRateLimiter, client_ip_of

_log = get_logger(__name__)


runtime_rate_limiter = RuntimeRateLimiter(
    redis_url=settings.runtime_redis_url,
    require_redis=settings.runtime_require_redis,
)


# D4 bounded `job` catalog for `purp_job_runs_total`/`purp_job_duration_seconds`/
# `purp_job_last_success_timestamp` -- API-process background loops only.
# `agent_worker`/`source_refresh` ARE included: these loops are
# started directly in THIS process's `lifespan` (gated by settings, and
# `agent_worker`/`source_refresh` are on by default), so they are just as
# blind without instrumentation as the other API-process jobs below.
# `start_worker.py` runs its own copies of these same loops in a separate
# process; the counters recorded here reflect API-process executions ONLY --
# they are not a substitute for scraping the worker process, which remains
# out of scope (see the `purp_risk_rule_duration_seconds` docstring in
# `observability/metrics.py` for the identical caveat on that metric).
_JOB_CATALOG: frozenset[str] = frozenset(
    {
        "collect", "janitor", "wallet_intelligence", "wallet_discovery",
        "agent_worker", "source_refresh", "vault_accounting",
    }
)


def _record_job_result(job: str, *, result: str, duration_seconds: float) -> None:
    """Record one bounded API-process job execution's outcome.

    Additive observability only: never touches a domain transaction or
    changes what the caller returns/raises. `job` must be one of
    `_JOB_CATALOG`'s fixed names (asserted here rather than silently
    normalized, since every call site in this module is hand-written and a
    typo should fail loudly in tests rather than silently collapse a new job
    name into an existing bucket).
    """
    assert job in _JOB_CATALOG, f"job name {job!r} is not in the bounded catalog"
    obs_metrics.JOB_RUNS_TOTAL.labels(job=job, result=result).inc()
    obs_metrics.JOB_DURATION_SECONDS.labels(job=job).observe(duration_seconds)
    if result == "success":
        obs_metrics.JOB_LAST_SUCCESS_TIMESTAMP.labels(job=job).set(time.time())


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Phase 6 WS3 Task 2: install structured JSON logging before anything else
    # touches the root logger, so every subsequent startup line (and every
    # request/job log for the rest of the process) comes out as one JSON
    # object on stdout rather than plain text.
    configure_logging(service="purp-api", environment=settings.environment)
    # Phase 6 WS3 Task 1: fail fast, before serving any traffic. A misconfigured
    # environment/metrics-token combo or an accidental multi-worker launch must
    # abort startup rather than silently serve unauthenticated metrics or emit
    # per-process counters that look plausible but are quietly wrong.
    validate_metrics_config(settings)
    # Phase 6 WS5: a staging/production deployment must not silently run on
    # ephemeral SQLite or a localhost DB (accounting state would not persist).
    validate_database_config(settings)
    # Plan 6A: fail closed if Privy hybrid login is enabled without app id +
    # verification key (never accept unverifiable Privy tokens).
    validate_privy_config(settings)
    # Plan 7 (mainnet pivot): fail closed on the production/mainnet boundary —
    # production must select mainnet, use mainnet-only endpoints, carry no
    # testnet confirmation phrase, not reuse the staging Privy wallet, and keep
    # order submission disabled. No-op for development/staging/testnet.
    validate_production_config(settings)
    # Agent Kit runtime-credential readiness: surface a missing/inconsistent
    # credential pepper at startup (fast operator signal) rather than only when a
    # developer hits POST /v1/agents/{id}/keys and gets a 503. This does NOT abort
    # startup -- read-only market data and the rest of the API stay up; the
    # fail-closed gate is /health/credentials. The reason is sanitized (no secret).
    _cred_ok, _cred_reason = runtime_credential_config_status(settings)
    if not _cred_ok:
        _log.warning("runtime credential configuration unavailable: %s", _cred_reason)
    assert_single_process()
    # A multi-process runtime deployment must never silently fall back to
    # per-process limits. Local development remains usable without Redis unless
    # distributed limiting is explicitly required.
    await asyncio.to_thread(runtime_rate_limiter.startup)
    init_db()
    # Plan 7 Phase 3A: bring any non-terminal trade proposals to a safe state on
    # startup (never auto-submit while submission is disabled; SUBMITTING -> UNKNOWN
    # for later read-only reconciliation). Fail-open: a recovery error must never
    # block serving traffic.
    try:
        from app.database import get_session
        from app.trading.recovery.proposal_recovery import recover_proposals

        _rec_session = next(get_session())
        try:
            recover_proposals(
                _rec_session, submission_enabled=settings.live_submission_enabled
            )
        finally:
            _rec_session.close()
    except Exception:  # pragma: no cover - recovery must never crash startup
        _log.exception("proposal startup recovery failed (continuing)")
    janitor_task = (
        asyncio.create_task(_janitor_loop())
        if settings.retention_interval_seconds > 0
        else None
    )
    task = asyncio.create_task(_auto_collect_loop()) if settings.auto_collect else None
    wallet_task = (
        asyncio.create_task(_wallet_intelligence_loop())
        if settings.wallet_auto_collect and settings.wallet_collect_interval_seconds > 0
        else None
    )
    wallet_discovery_task = (
        asyncio.create_task(_wallet_discovery_loop())
        if settings.wallet_discovery_enabled
        and settings.wallet_discovery_interval_seconds > 0
        else None
    )
    wallet_event_task = (
        asyncio.create_task(_wallet_event_stream_after_discovery())
        if settings.wallet_event_stream
        else None
    )
    # Live-trading Plan 2: the System B execution-sync loop is retired. Order
    # lifecycle sync moves to the new authoritative Lighter reconciler; no
    # startup hook may reach the frozen donor code.
    agent_task = (
        asyncio.create_task(agent_worker_loop())
        if settings.launchpad_enabled
        and settings.agent_worker_enabled
        and settings.agent_worker_interval_seconds > 0
        else None
    )
    runtime_health_task = (
        asyncio.create_task(runtime_health_loop())
        if settings.runtime_monitor_seconds > 0
        else None
    )
    # Keeps attached links from silently going stale; needed for paper too, since
    # evidence provenance matters regardless of whether capital is at risk.
    source_task = (
        asyncio.create_task(_source_refresh_loop())
        if settings.launchpad_enabled
        and settings.agent_source_refresh_enabled
        and settings.agent_source_refresh_interval_seconds > 0
        else None
    )
    # The public marketplace (`/v1/explore/agents`) INNER JOINs
    # `vault_marketplace_metrics`, so that table must be kept populated or the
    # explore surface is permanently empty. Gated + default-off because two API
    # instances share one database and only one deployment should schedule the
    # (idempotent) cycle -- see `v1_vault_accounting_enabled` in config.
    vault_accounting_task = (
        asyncio.create_task(_vault_accounting_loop())
        if settings.v1_vault_accounting_enabled
        and settings.v1_vault_accounting_interval_seconds > 0
        else None
    )
    # Live-trading Plan 2: the System B position-reconciliation loop is retired.
    # Authoritative reconciliation moves to the new Lighter reconciler
    # (app/trading/reconciliation); no startup hook reaches the frozen donor code.
    try:
        yield
    finally:
        if runtime_health_task:
            runtime_health_task.cancel()
            try:
                await runtime_health_task
            except asyncio.CancelledError:
                pass
        if agent_task:
            agent_task.cancel()
        if source_task:
            source_task.cancel()
        if vault_accounting_task:
            vault_accounting_task.cancel()
        if janitor_task:
            janitor_task.cancel()
        if task:
            task.cancel()
        if wallet_task:
            wallet_task.cancel()
        if wallet_discovery_task:
            wallet_discovery_task.cancel()
        if wallet_event_task:
            wallet_event_task.cancel()


API_DESCRIPTION = (
    "Purp's market intelligence and the versioned V1 agent-vault foundation, in the "
    "live-trading Plan 1 non-trading state.\n\n"
    "Wallet-authenticated owners manage agents, immutable versions, deployments, vault risk "
    "configuration, readiness history, and show-once runtime credentials under `/v1/agents/*`. "
    "Independently authenticated runtime principals operate only under `/v1/runtime/*` using "
    "hashed, peppered, deployment-bound agent keys. Neither principal substitutes for the other, "
    "and a runtime principal never inherits owner permissions.\n\n"
    "The runtime protocol is frozen at version `3.0` with SDK `0.3.0`; that is the only "
    "supported pair. Protocol `2.0` (Phase 2) and every other protocol or SDK version fail "
    "closed with 426 `UPGRADE_REQUIRED`. Every runtime request sends "
    "`X-Purp-Protocol-Version`, `X-Purp-SDK-Version`, `X-Purp-Runtime-Version`, and "
    "`X-Purp-Agent-Version` as diagnostic claims; stored credential bindings remain "
    "authoritative.\n\n"
    "Execution is deliberately disabled (live-trading Plan 1): forward paper and shadow "
    "simulation were removed, no live venue adapter is enabled yet, and every "
    "position-changing path fails safely with a typed EXECUTION_DISABLED/"
    "EXECUTION_UNAVAILABLE refusal. Historical backtesting remains. Paper-era records are "
    "archived read-only; deposits and withdrawals are disabled until live USDG funding "
    "ships. No endpoint reaches a live exchange or moves real funds.\n\n"
    "Error bodies differ by surface, and the contract declares which one each operation "
    "returns. `/v1/runtime/*` operations return the stable `ErrorEnvelope` with a `code`, "
    "`message`, `request_id`, and bounded `details`. Owner-authenticated `/v1/agents/*`, "
    "`/v1/vaults/*`, and `/v1/admin/*` operations mostly return FastAPI's `{\"detail\": ...}` "
    "body, and return the envelope only for the specific failures raised as `V1Error` "
    "(`Idempotency-Key` content validation, deployment resolution, and the legacy "
    "environment-claim conflict). Independently of the route, the process-level mutation "
    "rate limiter returns `{\"detail\": ...}` with 429 on any `/v1/*` mutation and the "
    "unhandled-exception handler returns `{\"detail\": ...}` with 500 everywhere.\n\n"
    "See `docs/v1/runtime-protocol.md` for the normative runtime protocol contract."
)


app = FastAPI(
    title="purp.win API",
    version="1.0.0",
    description=API_DESCRIPTION,
    openapi_tags=[
        {"name": "v1", "description": "Versioned V1 agent and vault foundation (execution disabled in Plan 1)."},
        {
            "name": "runtime",
            "description": (
                "Custom runtime protocol endpoints; execution disabled (Plan 1), authenticated by "
                "deployment-bound agent keys, and never able to execute a real-venue trade."
            ),
        },
        {"name": "admin", "description": "Administrative endpoints requiring server-side authorization."},
    ],
    lifespan=lifespan,
)


class ErrorEnvelope(BaseModel):
    """The stable error body `/v1/runtime/*` operations return on failure.

    Documentation only: `app.v1.errors.error_response` already emits exactly this
    shape, and publishing it keeps generated SDK clients from inventing one. It is
    *not* universal — see `DetailError` and `_ENVELOPE_PATH_PREFIXES` below.
    """

    code: ErrorCode = Field(description="Stable machine-readable error code.")
    message: str = Field(description="Redacted, bounded human-readable summary.")
    request_id: str = Field(description="Server-assigned correlation ID, also sent as x-request-id.")
    details: dict[str, Any] = Field(
        description="Bounded, redacted typed context. Never contains credentials or stack traces."
    )


class DetailError(BaseModel):
    """FastAPI's default error body, returned wherever no V1 handler applies.

    `app.v1.routes` and `app.v1.sse` raise `HTTPException`, and no
    `HTTPException` handler is registered, so those failures serialize as
    `{"detail": ...}`. The process-level mutation rate limiter (429) and the
    unhandled-exception handler (500) return the same shape everywhere.
    """

    detail: str = Field(description="Unstructured human-readable reason. Not machine-parseable.")


_OPENAPI_METHODS = frozenset(
    {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
)

_MUTATING_METHODS = frozenset({"post", "put", "patch", "delete"})
_MAX_RUNTIME_REQUEST_BYTES = 1_048_576

# Only these operations resolve their principal, scopes, and payload entirely
# through `V1Error`, so only these can honestly declare the envelope as their
# catch-all error body. Everything else under `/v1/` reaches `require_principal`
# / `_owned_agent` / `_owned_vault` / the SSE ticket check, which raise
# `HTTPException`.
_ENVELOPE_PATH_PREFIXES = ("/v1/runtime/",)

_ENVELOPE_REF = {"$ref": "#/components/schemas/ErrorEnvelope"}
_DETAIL_REF = {"$ref": "#/components/schemas/DetailError"}

# Captured before the override below so the generator keeps every FastAPI
# option (servers, webhooks, schema separation) instead of a partial re-call.
_generate_openapi = app.openapi


def _json_response(description: str, schema: dict[str, Any]) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": schema}}}


_LEGACY_KEY_PATH_MARKER = "/api-keys"

# `app.v1.routes._deprecated_key_headers` sets these on every successful
# deprecated-adapter response. Documenting them lets generated clients see the
# migration signal instead of discovering it at runtime.
_DEPRECATION_RESPONSE_HEADERS = {
    "Deprecation": {
        "description": "Always `true`; the operation is a Phase 1 adapter retained through 0.2.x.",
        "schema": {"type": "string", "enum": ["true"]},
    },
    "Link": {
        "description": (
            "`</v1/agents/{agent_id}/keys>; rel=\"successor-version\"` — the canonical "
            "credential operation that replaces this one."
        ),
        "schema": {"type": "string"},
    },
    "X-Purp-Legacy-Scope-Version": {
        "description": "Always `1`; the legacy scope vocabulary the request body was interpreted under.",
        "schema": {"type": "string", "enum": ["1"]},
    },
}


def _publish_schema(schemas: dict[str, Any], name: str, schema: dict[str, Any]) -> None:
    """Add a documentation-only schema, refusing to silently shadow a generated one."""
    existing = schemas.get(name)
    if existing is not None and existing != schema:
        raise RuntimeError(
            f"OpenAPI component schema {name!r} is already published with a different "
            "definition; rename the documentation-only model rather than overwriting it."
        )
    schemas[name] = schema


def versioned_openapi() -> dict[str, Any]:
    """Publish truthful error bodies alongside the generated contract.

    Error bodies are produced by exception handlers and middleware rather than
    route return types, so FastAPI cannot infer them. Attaching them here
    documents the real surface — per operation, not as a blanket claim — without
    altering any route, dependency, or response behavior.
    """
    if app.openapi_schema:
        return app.openapi_schema
    document = _generate_openapi()
    schemas = document.setdefault("components", {}).setdefault("schemas", {})
    for model, name in ((ErrorEnvelope, "ErrorEnvelope"), (DetailError, "DetailError")):
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        for definition_name, definition in schema.pop("$defs", {}).items():
            _publish_schema(schemas, definition_name, definition)
        _publish_schema(schemas, name, schema)

    for path, item in document["paths"].items():
        if not path.startswith("/v1/"):
            continue
        envelope_surface = path.startswith(_ENVELOPE_PATH_PREFIXES)
        for method, operation in item.items():
            if method not in _OPENAPI_METHODS:
                continue
            responses = operation.setdefault("responses", {})
            if envelope_surface:
                responses["default"] = _json_response(
                    "Stable V1 error envelope.", _ENVELOPE_REF
                )
            # FastAPI generates a 422 `HTTPValidationError`, but the application
            # replaces it: `handle_request_validation_error` returns the envelope
            # for every `/v1/` path. Some management routes additionally raise
            # `HTTPException(422)` directly, so their 422 is either shape.
            if "422" in responses:
                responses["422"] = _json_response(
                    "Validation failed."
                    if envelope_surface
                    else "Validation failed. Either shape, depending on the failing check.",
                    _ENVELOPE_REF
                    if envelope_surface
                    else {"anyOf": [_ENVELOPE_REF, _DETAIL_REF]},
                )
            if method in _MUTATING_METHODS:
                responses["429"] = _json_response(
                    "Rate limited. The process-level mutation limiter returns `detail`; "
                    "the per-credential runtime limiter returns the envelope."
                    if envelope_surface
                    else "Mutation rate limit exceeded (process-level limiter).",
                    {"anyOf": [_ENVELOPE_REF, _DETAIL_REF]} if envelope_surface else _DETAIL_REF,
                )
            responses["500"] = _json_response(
                "Unhandled server error. Never the envelope; correlate with `x-request-id`.",
                _DETAIL_REF,
            )
            if _LEGACY_KEY_PATH_MARKER in path:
                for status_code, response in responses.items():
                    if status_code.startswith("2"):
                        response.setdefault("headers", {}).update(
                            _DEPRECATION_RESPONSE_HEADERS
                        )

    app.openapi_schema = document
    return document


app.openapi = versioned_openapi

_mutation_windows: dict[str, deque[float]] = defaultdict(deque)


@app.exception_handler(V1Error)
async def handle_v1_error(request: Request, error: V1Error):  # noqa: ANN201
    return error_response(request, error)


@app.exception_handler(LiveApiError)
async def handle_live_api_error(request: Request, error: LiveApiError):  # noqa: ANN201
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=error.status_code, content=error.to_envelope())


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(  # noqa: ANN201
    request: Request, error: RequestValidationError
):
    if not request.url.path.startswith("/v1/"):
        return await request_validation_exception_handler(request, error)
    fields = sorted(
        {
            str(location[-1])[:120]
            for item in error.errors()
            if (location := item.get("loc"))
        }
    )[:20]
    return error_response(
        request,
        V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Request validation failed",
            {"fields": fields},
        ),
    )


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, _error: Exception):  # noqa: ANN201
    """Keep correlation IDs on ServerErrorMiddleware's generic 500 response.

    This handler IS Starlette's `error_handler` for `ServerErrorMiddleware`
    (registering on the bare `Exception` class does that -- see
    `Starlette.build_middleware_stack`), which sits *outside* every
    `@app.middleware("http")` handler. A truly unhandled exception therefore
    never reaches `security_response_headers` below, so the same fixed
    security headers (audit item 23) are set here directly rather than relying
    on that middleware to cover this one response shape.
    """
    current_request_id = request_id(request)
    headers = {
        "x-request-id": current_request_id,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": _API_CSP,
    }
    if settings.security_hsts_enabled:
        headers["Strict-Transport-Security"] = _HSTS_VALUE
    return JSONResponse(
        status_code=500,
        content={"detail": "internal server error"},
        headers=headers,
    )


@app.middleware("http")
async def mutation_rate_limit(request, call_next):  # noqa: ANN001
    """Small single-process safety net; production should also rate-limit at the edge."""
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        key = f"{client_ip_of(request)}:{request.url.path}"
        now = time.monotonic()
        window = _mutation_windows[key]
        while window and window[0] < now - 60:
            window.popleft()
        if len(window) >= settings.mutation_rate_limit_per_minute:
            from fastapi.responses import JSONResponse
            obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL.labels(scope="mutation").inc()
            return JSONResponse(status_code=429, content={"detail": "mutation rate limit exceeded"})
        window.append(now)
    return await call_next(request)


@app.middleware("http")
async def global_request_size_guard(request: Request, call_next):  # noqa: ANN001,ANN201
    """Cap every mutating request body before it is read into memory.

    Mirrors the runtime-only guard below (`runtime_request_context`), but
    applies to ALL paths -- /auth, launchpad, investor, and admin POSTs were
    previously read into memory uncapped, which is a memory-exhaustion DoS.
    `settings.max_request_bytes` (2 MiB by default) is deliberately looser
    than the runtime path's `_MAX_RUNTIME_REQUEST_BYTES` (1 MiB): this guard
    never weakens that stricter check, it only closes the gap everywhere else.
    """
    if request.method in {"POST", "PUT", "PATCH"}:
        raw_content_length = request.headers.get("content-length")
        if raw_content_length is not None:
            try:
                declared_length = int(raw_content_length)
            except ValueError:
                declared_length = -1
            if declared_length > settings.max_request_bytes:
                return error_response(
                    request,
                    V1Error(
                        413,
                        ErrorCode.PAYLOAD_TOO_LARGE,
                        "Request body is too large",
                        {"maximum_bytes": settings.max_request_bytes},
                    ),
                )
        else:
            body_parts: list[bytes] = []
            body_size = 0
            while True:
                message = await request.receive()
                if message.get("type") == "http.disconnect":
                    break
                chunk = message.get("body", b"")
                body_size += len(chunk)
                if body_size > settings.max_request_bytes:
                    return error_response(
                        request,
                        V1Error(
                            413,
                            ErrorCode.PAYLOAD_TOO_LARGE,
                            "Request body is too large",
                            {"maximum_bytes": settings.max_request_bytes},
                        ),
                    )
                body_parts.append(chunk)
                if not message.get("more_body", False):
                    break

            replayed = False

            async def replay_body():  # noqa: ANN202
                nonlocal replayed
                if replayed:
                    return {"type": "http.disconnect"}
                replayed = True
                return {
                    "type": "http.request",
                    "body": b"".join(body_parts),
                    "more_body": False,
                }

            request._receive = replay_body
    return await call_next(request)


@app.middleware("http")
async def runtime_request_context(request: Request, call_next):  # noqa: ANN001,ANN201
    """Attach an untrusted-input-independent ID and guard private runtime paths.

    Credential parsing remains a route dependency so wallet and runtime
    principals can never be conflated. This early check only gives absent
    runtime authentication a stable envelope, including for endpoints added by
    later protocol phases.
    """
    current_request_id = request_id(request)
    runtime_path = request.url.path.startswith("/v1/runtime/")
    if runtime_path and request.method in {"POST", "PUT", "PATCH"}:
        raw_content_length = request.headers.get("content-length")
        if raw_content_length is not None:
            try:
                declared_length = int(raw_content_length)
            except ValueError:
                declared_length = -1
            if declared_length > _MAX_RUNTIME_REQUEST_BYTES:
                return error_response(
                    request,
                    V1Error(
                        413,
                        ErrorCode.PAYLOAD_TOO_LARGE,
                        "Runtime request body is too large",
                        {"maximum_bytes": _MAX_RUNTIME_REQUEST_BYTES},
                    ),
                )

        body_parts: list[bytes] = []
        body_size = 0
        while True:
            message = await request.receive()
            if message.get("type") == "http.disconnect":
                break
            chunk = message.get("body", b"")
            body_size += len(chunk)
            if body_size > _MAX_RUNTIME_REQUEST_BYTES:
                return error_response(
                    request,
                    V1Error(
                        413,
                        ErrorCode.PAYLOAD_TOO_LARGE,
                        "Runtime request body is too large",
                        {"maximum_bytes": _MAX_RUNTIME_REQUEST_BYTES},
                    ),
                )
            body_parts.append(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_body():  # noqa: ANN202
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {
                "type": "http.request",
                "body": b"".join(body_parts),
                "more_body": False,
            }

        request._receive = replay_body
    private_runtime_path = (
        runtime_path
        and request.url.path != "/v1/runtime/capabilities"
    )
    if (
        private_runtime_path
        and request.method != "OPTIONS"
        and not request.headers.get("authorization")
    ):
        return error_response(
            request,
            V1Error(
                401,
                ErrorCode.RUNTIME_AUTH_REQUIRED,
                "Runtime authentication is required",
            ),
        )
    try:
        response = await call_next(request)
    except V1Error as error:
        return error_response(request, error)
    response.headers["x-request-id"] = current_request_id
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=settings.cors_origin_regex,
    # No cookie/session auth — reads are public and the admin endpoint takes a
    # header token (never sent from the browser). Keeping credentials off avoids
    # pairing credentialed requests with a broad preview-subdomain origin regex.
    allow_credentials=False,
    allow_methods=["*"],
    # Explicit, audited inventory of the custom request headers the browser SPA
    # (purp-app) actually sends -- Authorization + Content-Type + Idempotency-Key
    # (lib/api.ts authHeaders / idempotentAuthHeaders) -- plus privy-id-token for
    # the Privy exchange. No wildcard; no server-to-server headers (the SPA never
    # sends X-Admin-Token / X-Purp-* / X-Metrics-Token). Starlette additionally
    # safelists Accept / Accept-Language / Content-Language / Content-Type.
    allow_headers=["authorization", "content-type", "idempotency-key", "privy-id-token"],
)

@app.middleware("http")
async def universal_request_id_header(request: Request, call_next):  # noqa: ANN001,ANN201
    """Wrap short-circuiting middleware such as CORS with request correlation.

    The trusted, externally visible `x-request-id` (also embedded in every
    `V1Error` envelope) stays server-minted-only via `errors.py::request_id`,
    per the existing hardened contract: a client can never inject or replay
    an arbitrary value into it (see
    `test_request_ids_are_server_generated_and_unique`, which asserts the
    server overrides even a well-shaped inbound id). `REQUEST_ID` -- used to
    correlate this request's structured log lines -- is set to that exact
    same server-minted value, never independently minted or resolved from
    the inbound header, so the response header and every log line for a
    given request always carry an identical id. It is always reset in
    `finally` so a value can never leak into a later request handled by the
    same worker.
    """
    current_request_id = request_id(request)
    token = REQUEST_ID.set(current_request_id)
    try:
        response = await call_next(request)
    finally:
        REQUEST_ID.reset(token)
    response.headers["x-request-id"] = current_request_id
    return response


# FastAPI's default docs UI (Swagger UI / ReDoc) loads its JS/CSS from a CDN
# and fetches the schema via XHR. A restrictive `default-src 'none'` CSP
# would block all of that and render the docs page blank, so those paths are
# exempted from the CSP directive only -- the other four headers still apply.
_CSP_EXEMPT_PATHS = frozenset(
    {app.openapi_url, app.docs_url, app.redoc_url, "/docs/oauth2-redirect"}
) - {None}

# Conservative CSP for a JSON API: nothing should ever be fetched, framed, or
# executed in the context of an API response. The browser SPA's own CSP
# (permitting its scripts/styles/connections) lives in the frontend's
# `_headers` file, not here.
_API_CSP = "default-src 'none'; frame-ancestors 'none'"
_HSTS_VALUE = "max-age=63072000; includeSubDomains"


@app.middleware("http")
async def security_response_headers(request: Request, call_next):  # noqa: ANN001,ANN201
    """Stamp fixed security headers on every response, including errors.

    Audit item 23. Set on the *returned* response object (not injected into
    request state) so 4xx/5xx responses -- produced by exception handlers or
    by short-circuiting middleware below this one -- carry them too, not just
    200s. Placed as the last-registered `@app.middleware("http")` handler,
    which Starlette makes the outermost user middleware (see
    `universal_request_id_header` above), so nothing downstream can bypass it.
    """
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = (
        "geolocation=(), microphone=(), camera=()"
    )
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path not in _CSP_EXEMPT_PATHS:
        response.headers["Content-Security-Policy"] = _API_CSP
    if settings.security_hsts_enabled:
        response.headers["Strict-Transport-Security"] = _HSTS_VALUE
    return response


@app.middleware("http")
async def http_metrics_middleware(request: Request, call_next):  # noqa: ANN001,ANN201
    """Record `purp_http_requests_total` / `purp_http_request_duration_seconds`.

    Phase 6 WS3 Task 3. Registered as the LAST `@app.middleware("http")`
    handler, which Starlette makes the OUTERMOST user middleware (see
    `security_response_headers` above) -- so this wraps every other user
    middleware, including the ones that short-circuit with an error response
    (`mutation_rate_limit`, `global_request_size_guard`,
    `runtime_request_context`) before a request ever reaches routing. Every
    response this process returns is therefore counted exactly once, with a
    bounded `endpoint_group` (`other` when no route matched -- e.g. a request
    an earlier middleware rejected before routing ran, or a genuine 404) and a
    bounded `status_class`.

    `error_code` comes from `request.state.error_code`, stamped by
    `v1/errors.py::error_response` for every `V1Error`-shaped response
    (including the ones the app-level `V1Error`/`RequestValidationError`
    exception handlers produce); any response that never went through
    `error_response` (a plain 2xx, or a short-circuit middleware response
    that does not use the V1 error envelope) reports `error_code="none"`.
    No path, id, wallet, agent, vault, or request-id label is ever attached
    here -- only the D4 bounded label set.

    `/metrics` itself (Task 5) is deliberately excluded from this
    instrumentation: a scraper polling it every few seconds would otherwise
    dominate `purp_http_requests_total`/duration with scrape traffic that
    tells an operator nothing about real API load, and would also be the
    only endpoint whose own request volume is a function of how often it is
    observed. Checked against the raw path (never a route template) since
    `/metrics` is a single fixed path, not a templated one.
    """
    if request.url.path == "/metrics":
        return await call_next(request)

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # Every V1Error/RequestValidationError is handled by an app-level
        # exception handler inside Starlette's ExceptionMiddleware, and any
        # other exception is caught by ServerErrorMiddleware (outside all user
        # middleware) before it would ever reach here. This branch exists as a
        # defensive fallback only, so an exception this middleware did not
        # expect is still observed (as a failure) rather than silently
        # skipping instrumentation, and is always re-raised unchanged.
        elapsed = time.perf_counter() - start
        endpoint_group = obs_metrics.endpoint_group_for(request)
        obs_metrics.HTTP_REQUEST_DURATION_SECONDS.labels(
            endpoint_group=endpoint_group
        ).observe(elapsed)
        obs_metrics.HTTP_REQUESTS_TOTAL.labels(
            endpoint_group=endpoint_group, status_class="5xx", error_code="none"
        ).inc()
        raise

    elapsed = time.perf_counter() - start
    endpoint_group = obs_metrics.endpoint_group_for(request)
    status_class = obs_metrics.status_class_for(response.status_code)
    raw_error_code = getattr(request.state, "error_code", None)
    error_code_label = (
        raw_error_code.value if hasattr(raw_error_code, "value") else (raw_error_code or "none")
    )
    obs_metrics.HTTP_REQUEST_DURATION_SECONDS.labels(endpoint_group=endpoint_group).observe(elapsed)
    obs_metrics.HTTP_REQUESTS_TOTAL.labels(
        endpoint_group=endpoint_group, status_class=status_class, error_code=error_code_label
    ).inc()
    return response


app.include_router(routes_venues.router)
app.include_router(routes_markets.router)
app.include_router(routes_assets.router)
app.include_router(routes_alerts.router)
app.include_router(routes_agents.router)
app.include_router(routes_auth.router)
app.include_router(routes_wallets.router)
# Live-trading Plan 1: the legacy System B execution control plane
# (routes_execution) is UNMOUNTED. Its services (services/execution.py,
# services/reconciliation.py) are frozen donor code for Plan 2's venue
# gateway and must be unreachable from the public API until then. The
# release gate test_no_simulation_runtime.py asserts the routes stay off.
app.include_router(routes_marketplace.router)
app.include_router(v1_routes.router)
app.include_router(v1_routes.admin_router)
app.include_router(v1_admin_routes.admin_controls_router)
from .v1.admin_read_routes import admin_read_router as _admin_read_router  # noqa: E402
app.include_router(_admin_read_router)
app.include_router(v1_admin_login.router)
app.include_router(v1_public_routes.public_router)
app.include_router(v1_runtime_routes.router)
# Live-trading Plan 5: versioned live-agent HTTP surface exposing the Plan 3/4
# domain services (read projections + explicit commands with HTTP idempotency).
app.include_router(v1_live_read.router)
app.include_router(v1_live_proposals.router)
app.include_router(v1_live_strategy.router)
app.include_router(v1_live_risk.router)
app.include_router(v1_live_reconciliation.router)
app.include_router(v1_live_overview.router)
app.include_router(v1_live_portfolio.router)
app.include_router(v1_live_account.router)
app.include_router(v1_live_commands.router)
app.include_router(v1_live_governance.router)
app.include_router(v1_live_funding.router)
app.include_router(v1_live_emergency.router)
app.include_router(v1_live_comms.router)
# Live-trading Plan 6A: the ACTIVE testnet execution route -- an authenticated
# submit that flows request -> risk/preparation gate -> durable command ->
# private-signer dispatch -> order state machine. Fails closed with typed states.
app.include_router(routes_live_execution.router)
app.include_router(routes_launchpad.router)


#: D1 (approved spec): a caller presenting the wrong credential ("wrong
#: mechanism", e.g. an `Authorization` bearer/admin token but no valid
#: `X-Metrics-Token`) must be denied with the exact same response as a
#: missing or wrong metrics token -- nothing here ever inspects
#: `Authorization` or the admin token at all, so any request that does not
#: carry a *correct* `X-Metrics-Token` falls through to this one denial,
#: regardless of what other credential it happened to present.
_METRICS_DENIED_DETAIL = "metrics authentication failed"

#: Loopback addresses eligible for the dev-only unauthenticated exemption.
#: Checked against `request.client.host` -- the DIRECT peer address --
#: never a forwarded-for header (see `client_ip_of`'s docstring on why that
#: header is untrusted for anything security-sensitive: it is caller-supplied
#: and only meaningful behind a trusted proxy).
_METRICS_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})


def _metrics_denied() -> HTTPException:
    """One identical denial for every `/metrics` auth failure, of any kind.

    Missing token, wrong token, and "wrong mechanism" (e.g. only an
    `Authorization` header presented) are all indistinguishable from the
    outside -- this is the only response shape `/metrics` auth failure ever
    produces.
    """
    return HTTPException(status_code=401, detail=_METRICS_DENIED_DETAIL)


def require_metrics_access(
    request: Request,
    x_metrics_token: str | None = Header(default=None, alias="X-Metrics-Token"),
) -> None:
    """Gate `/metrics` behind `X-Metrics-Token` only, constant-time (D1).

    Auth is `X-Metrics-Token` ONLY. `Authorization` and the admin token are
    never read here -- a request that presents one of those instead of a
    valid `X-Metrics-Token` is denied via the exact same generic response as
    a missing or wrong token (non-revealing: nothing distinguishes "no
    credential", "wrong token", or "wrong mechanism" from one another).

    The token check is skipped ONLY when every one of three conditions
    holds: `settings.environment == "development"`,
    `settings.metrics_allow_unauthenticated_loopback` is True, and the
    DIRECT peer (`request.client.host`) is loopback. Missing any one of the
    three means the token is required exactly as it always is in
    staging/production (which additionally can never reach this code path
    without a token configured at all -- `validate_metrics_config` refuses
    to start otherwise). An empty `settings.metrics_token` outside that
    three-part exemption means every request is denied (the endpoint is
    effectively disabled), matching the `require_machine_admin` convention
    for `admin_token`.
    """
    client_host = request.client.host if request.client else None
    dev_loopback_exempt = (
        settings.environment == "development"
        and settings.metrics_allow_unauthenticated_loopback
        and client_host in _METRICS_LOOPBACK_HOSTS
    )
    if dev_loopback_exempt:
        return None

    if (
        not settings.metrics_token
        or not x_metrics_token
        or not hmac.compare_digest(x_metrics_token, settings.metrics_token)
    ):
        raise _metrics_denied()
    return None


@app.get("/metrics", include_in_schema=False)
def metrics_endpoint(_: None = Depends(require_metrics_access)) -> Response:
    """Prometheus scrape target (Phase 6 WS3 Task 5).

    Deliberately excluded from the OpenAPI contract (`include_in_schema=False`
    above) -- this is an operator/scrape surface, not a public API contract,
    and must never appear in `openapi/openapi.json`. See
    `require_metrics_access` for the auth model and `http_metrics_middleware`
    for why this path's own requests are excluded from
    `purp_http_requests_total`.
    """
    payload = generate_latest(obs_metrics.REGISTRY)
    return Response(content=payload, media_type=CONTENT_TYPE_LATEST)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok", "service": "purp.win", "venues": settings.venue_list}


@app.get("/health/credentials", tags=["meta"])
def credential_config_health():
    """Agent Kit runtime-credential configuration readiness (fail-closed).

    Refuses (``503``) when the credential *pepper* configuration is missing or
    internally inconsistent, so a readiness gate can deny credential issuance
    before a developer ever hits ``POST /v1/agents/{id}/keys`` and receives a
    surprise 503. Sanitized: it never surfaces the pepper value, its length, or
    any secret-derived material -- only a fixed operator-facing reason. This is
    component-level: read-only market data and the rest of the API stay up; only
    credential-config readiness is denied.
    """
    ok, reason = runtime_credential_config_status(settings)
    if ok:
        return {"status": "ok"}
    return JSONResponse(status_code=503, content={"status": "unavailable", "reason": reason})


@app.get("/health/venues", tags=["meta"])
def venue_health():
    """Per-venue status from the last collection, so the UI/ops can tell which
    sources are live vs degraded (a skipped venue reports ok=False)."""
    last = _collect_state.get("last") or {}
    from .services.queries import cache_age_seconds

    return {
        "venue_status": last.get("venue_status", {}),
        "last_collection_at": _collect_state.get("finished_at"),
        "data_age_seconds": cache_age_seconds(),
        # Surfaced because a storage failure is invisible in venue_status — a full
        # volume presents as every venue looking fine while nothing is written.
        "last_collect_ok": last.get("ok"),
        "last_collect_errors": last.get("errors") or [],
        "janitor": {
            "last_run_at": _janitor_state.get("finished_at"),
            "last": _janitor_state.get("last"),
        },
    }


@app.get("/health/worker", tags=["meta"])
def worker_health():
    """Fresh-heartbeat liveness for the worker process (fail-closed).

    Backs the live-trading readiness gate: API liveness alone does not prove the
    worker's agent loop is cycling, so this reads the Redis heartbeat the worker
    writes each cycle and refuses (``503``) unless it is present, well-formed,
    and fresh. Missing key, Redis outage, wrong schema, or an aged timestamp all
    deny readiness. Unauthenticated and sanitized — it never surfaces the Redis
    URL or any error text (see ``app.ops.worker_heartbeat``).
    """
    from .ops.worker_heartbeat import HEARTBEAT_SCHEMA, max_age_seconds, read_heartbeat

    beat = read_heartbeat()
    # A Redis failure resolves to ``None`` inside ``read_heartbeat`` and is
    # treated as "missing": fail closed rather than assume the worker is fine.
    if beat is None:
        return JSONResponse(status_code=503, content={"status": "missing_heartbeat"})
    if beat.get("schema") != HEARTBEAT_SCHEMA:
        return JSONResponse(status_code=503, content={"status": "invalid_heartbeat"})

    now = time.time()
    ts = beat.get("ts")
    if not isinstance(ts, (int, float)):
        return JSONResponse(status_code=503, content={"status": "invalid_heartbeat"})

    age = now - ts
    if age > max_age_seconds():
        return JSONResponse(
            status_code=503,
            content={"status": "stale_heartbeat", "heartbeat_age_seconds": round(age, 1)},
        )

    last_success_ts = beat.get("last_success_ts")
    last_error_ts = beat.get("last_error_ts")
    return {
        "status": "ok",
        "heartbeat_age_seconds": round(age, 1),
        "started_at": beat.get("started_at"),
        "loops": beat.get("loops"),
        "last_success_age_seconds": (
            round(now - last_success_ts, 1)
            if isinstance(last_success_ts, (int, float))
            else None
        ),
        "last_error_age_seconds": (
            round(now - last_error_ts, 1)
            if isinstance(last_error_ts, (int, float))
            else None
        ),
        "degraded_reason": beat.get("degraded_reason"),
        "submission_enabled": beat.get("submission_enabled"),
        "source_git_sha": beat.get("source_git_sha"),
    }


@app.get("/health/execution", tags=["meta"])
def execution_health(session=Depends(get_session)):
    """Read-only live-execution safety counts (fail-closed).

    Surfaces only non-negative counts — active halts, unknown-state orders,
    pending key registrations, submitted-but-unreconciled orders — so a
    readiness gate can block trading on any of them without exposing order
    details or error text. Any database error fails closed to ``503``: a query
    that cannot run must never be read as "all clear" (see
    ``app.ops.execution_health``).
    """
    from .ops.execution_health import execution_health_counts

    try:
        return execution_health_counts(session)
    except Exception:  # noqa: BLE001 - fail closed, and never leak the error text
        return JSONResponse(status_code=503, content={"status": "unavailable"})


@app.get("/health/build", tags=["meta"])
def build_health_endpoint():
    """Build provenance + runtime artifact self-verification.

    Returns the sanitized ``build_info.json`` fields alongside the hash of the
    *running* ``app/`` tree, and whether they match. Always ``200``: this is
    evidence for the readiness gate to judge, not a gate itself. ``tree_match``
    is ``False`` for the committed null placeholder and for any real drift (see
    ``app.ops.build_health``).
    """
    from .ops.build_health import load_build_info, runtime_tree

    build = load_build_info()
    runtime_hash, file_count = runtime_tree()
    tree_match = (
        build is not None
        and build.get("tree_sha256") == runtime_hash
        and file_count > 0
    )
    return {
        "build": build,
        "runtime_tree_sha256": runtime_hash,
        "runtime_tree_file_count": file_count,
        "tree_match": tree_match,
    }


def require_admin(
    principal: AdminPrincipal = Depends(require_machine_admin),
) -> AdminPrincipal:
    """Gate admin-only mutation endpoints behind the shared machine-admin token.

    Unset token = endpoint disabled (safer default than open). The token is sent
    via the X-Admin-Token header; never embed it in the public SPA. Delegates to
    `app.v1.admin_auth.require_machine_admin` -- the explicit machine-admin
    dependency -- rather than the retired ambiguous `Principal(is_admin=True)`
    path.
    """
    return principal


@app.post(
    "/jobs/collect-once",
    response_model=CollectResult,
    tags=["jobs"],
    dependencies=[Depends(require_admin)],
)
async def collect_once_endpoint():
    """Synchronously run one full collection + scoring pass (CLI/cron convenience).

    With the full multi-venue universe this can take minutes, so the UI uses the
    fire-and-forget /jobs/collect endpoint instead.
    """
    result = await collect_once()
    return CollectResult(
        ok=result["ok"],
        venues=result["venues"],
        markets_seen=result["markets_seen"],
        snapshots_written=result["snapshots_written"],
        scored=result["scored"],
        errors=result["errors"],
        duration_seconds=result["duration_seconds"],
    )


@app.post(
    "/jobs/retention-once",
    tags=["jobs"],
    dependencies=[Depends(require_admin)],
)
async def retention_once_endpoint():
    """Force a retention pass now (ops escape hatch for a filling volume)."""
    return await _run_janitor_once()


@app.get("/jobs/storage", tags=["jobs"], dependencies=[Depends(require_admin)])
async def storage_endpoint():
    """Bytes on disk, total and per table — i.e. what the volume is billed for."""
    from .database import engine
    from .services.retention import database_size

    def _work() -> dict:
        size = database_size(engine)
        total = size["total_bytes"]
        return {
            "total_bytes": total,
            "total_human": None if total is None else f"{total / 1e9:.2f} GB",
            "tables": {
                name: f"{b / 1e6:.1f} MB" for name, b in list(size["tables"].items())[:12]
            },
        }

    return await asyncio.to_thread(_work)


@app.post("/jobs/vacuum-full", tags=["jobs"], dependencies=[Depends(require_admin)])
async def vacuum_full_endpoint():
    """Return dead space to the OS (lowers billed volume usage).

    Blocking and lock-heavy: VACUUM FULL holds an ACCESS EXCLUSIVE lock per table,
    so the feed stalls while it runs. Intended as a deliberate one-time reclaim
    after a bloat incident, which is why it is a manual endpoint and not on the
    janitor's timer.
    """
    from .database import engine
    from .services.retention import vacuum_full

    result = await asyncio.to_thread(vacuum_full, engine)
    log_event(
        _log, "INFO", "job.vacuum_full.completed", "reclaimed disk space",
        job="vacuum_full", result="success",
        reclaimed_gb=round(result.get("reclaimed_bytes", 0) / 1e9, 2),
    )
    return result


@app.post(
    "/jobs/wallet-intelligence-once",
    tags=["jobs"],
    dependencies=[Depends(require_admin)],
)
async def wallet_intelligence_once_endpoint():
    """Run wallet observations, scoring and cohort maintenance now."""
    result = await collect_wallet_intelligence_once()
    return result


@app.post(
    "/jobs/agent-worker-once",
    tags=["jobs"],
    dependencies=[Depends(require_admin)],
)
async def agent_worker_once_endpoint():
    """Evaluate every due agent deployment now (ops/cron convenience)."""
    return await asyncio.to_thread(run_due_deployments_once)


# In-memory status for the fire-and-forget collector. Single-process only, which
# matches the current single Uvicorn worker; resets on restart.
_collect_state: dict = {"running": False, "started_at": None, "finished_at": None, "last": None}
_wallet_discovery_ready = asyncio.Event()


def _log_venue_status(result: dict, include_orderbook: bool) -> None:
    vs = result.get("venue_status") or {}
    if not vs:
        return
    live = [f"{v}={s.get('markets')}" for v, s in sorted(vs.items()) if s.get("ok")]
    degraded = [v for v, s in sorted(vs.items()) if not s.get("ok")]
    kind = "full" if include_orderbook else "fast"
    log_event(
        _log, "INFO", "job.collect.completed", "collection pass completed",
        job="collect", result="success", pass_kind=kind,
        duration_seconds=result.get("duration_seconds"),
        markets_seen=result.get("markets_seen"),
        live_venues=live, degraded_venues=degraded,
    )


async def _run_collection(include_orderbook: bool = True) -> None:
    job_started = time.perf_counter()
    job_result = "failure"
    try:
        result = await collect_once(include_orderbook=include_orderbook)
        _collect_state["last"] = result
        _log_venue_status(result, include_orderbook)
        # Warm the read cache so requests serve fresh data instantly.
        #
        # Retention deliberately does NOT run here. It used to, and that coupling
        # deadlocked production: a full volume made collect_once raise, so the
        # prune that would have freed the volume never ran. The janitor loop owns
        # retention now and runs whether or not collection is healthy.
        try:
            # Off the event loop, like the janitor and the marketplace refresh.
            # Rebuilding the rows read model is a blocking multi-second scan of
            # the snapshot history; run inline it froze the whole server for the
            # duration of every fast collect tick, so even routes that touch no
            # database at all (the marketplace list serves a pure in-memory
            # snapshot) intermittently took 10-20s instead of ~0.2s.
            def _post_process() -> None:
                from sqlmodel import Session

                from .database import engine
                from .services.queries import deactivate_stale_markets, refresh_rows_cache

                with Session(engine) as s:
                    # Drop delisted/halted markets that have gone quiet. Only when
                    # this pass actually wrote data, so a total outage can't mass-
                    # deactivate the universe (it would recover on the next pass).
                    if include_orderbook and result.get("snapshots_written", 0) > 0:
                        n = deactivate_stale_markets(
                            s, settings.inactive_market_after_hours * 3600
                        )
                        if n:
                            log_event(
                                _log, "INFO", "job.collect.deactivated_stale",
                                "deactivated stale market(s)",
                                job="collect", result="success", deactivated=n,
                            )
                    refresh_rows_cache(s)

            await asyncio.to_thread(_post_process)
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "WARNING", "job.collect.post_process_failed",
                str(exc), job="collect", result="warning",
                error_code=type(exc).__name__,
            )
        job_result = "success"
    except Exception as exc:  # noqa: BLE001
        _collect_state["last"] = {"ok": False, "errors": [f"collect: {exc}"]}
        log_event(
            _log, "ERROR", "job.collect.failed", str(exc),
            job="collect", result="failure", error_code=type(exc).__name__,
        )
    finally:
        _collect_state["running"] = False
        _collect_state["finished_at"] = time.time()
        _record_job_result(
            "collect", result=job_result, duration_seconds=time.perf_counter() - job_started
        )


async def _auto_collect_loop() -> None:
    """Keep the live ranking current and the history growing.

    Runs a cheap fast pass (tickers only) every fast_collect_interval_seconds and
    a full pass (with order books + pruning) every collect_interval_seconds. The
    first pass is full so a fresh deploy is immediately complete. Guards on
    _collect_state so it never overlaps a manual "Refresh data" run.
    """
    # Let the first janitor pass free space before the first write attempt, so a
    # deploy onto a full volume recovers on boot instead of failing every pass.
    if settings.retention_interval_seconds > 0:
        try:
            await asyncio.wait_for(_janitor_ready.wait(), timeout=_JANITOR_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            log_event(
                _log, "WARNING", "job.collect.janitor_wait_timeout",
                "janitor still running; starting collection anyway",
                job="collect", result="warning",
            )

    fast = settings.fast_collect_interval_seconds
    full = settings.collect_interval_seconds
    # First pass is fast (tickers only) so the feed populates within seconds on a
    # fresh deploy; the first full pass (order books) follows one `full` later.
    last_full = time.time() if fast > 0 else 0.0
    while True:
        if not _collect_state["running"]:
            do_full = (time.time() - last_full) >= full
            _collect_state.update(running=True, started_at=time.time(), finished_at=None)
            await _run_collection(include_orderbook=do_full)
            if do_full:
                last_full = time.time()
        # Cadence is the fast interval; the full pass fires on its own multiple.
        tick = fast if fast > 0 else full
        if tick <= 0:
            return
        await asyncio.sleep(tick)


_janitor_state: dict = {"last": None, "finished_at": None}

# Set once the first retention pass has finished. The collector waits on this so
# that a deploy landing on a full volume prunes before it tries to write.
_janitor_ready = asyncio.Event()

# Upper bound on that wait, so a slow or stuck janitor can never be the reason the
# feed has no data. Collection proceeds regardless once this elapses.
_JANITOR_WAIT_TIMEOUT = 180.0


async def _run_janitor_once() -> dict:
    """One retention pass, off the event loop (the DELETEs are blocking)."""
    from sqlmodel import Session

    from .database import engine
    from .services.retention import run_retention

    def _work() -> dict:
        with Session(engine) as s:
            return run_retention(
                s,
                engine,
                keep_days=settings.snapshot_retention_days,
                keep_per_market=settings.snapshot_retention_per_market,
                alert_keep_hours=settings.alert_retention_hours,
                wallet_history_days=settings.wallet_history_days,
                wallet_min_keep=settings.wallet_min_observations,
                agent_runtime_days=settings.agent_runtime_retention_days,
                agent_metric_days=settings.agent_metric_retention_days,
                do_vacuum=settings.vacuum_after_prune,
            )

    stats = await asyncio.to_thread(_work)
    _janitor_state["last"] = stats
    _janitor_state["finished_at"] = time.time()
    total = (
        stats["alerts"] + stats["aged"] + stats["capped"] + stats["wallet_scores"]
        + stats["wallet_history"] + stats.get("agent_runtime", 0)
    )
    if total or stats["errors"]:
        log_event(
            _log,
            "ERROR" if stats["errors"] else "INFO",
            "job.janitor.completed",
            "retention pass completed",
            job="janitor",
            result="failure" if stats["errors"] else "success",
            pruned_total=total,
            alerts=stats["alerts"],
            aged=stats["aged"],
            capped=stats["capped"],
            wallet_scores=stats["wallet_scores"],
            wallet_history=stats["wallet_history"],
            agent_runtime=stats.get("agent_runtime", 0),
            vacuumed=stats["vacuumed"],
            errors=stats["errors"][:5],
        )
    return stats


async def _janitor_loop() -> None:
    """Keep storage bounded, always.

    Runs once at startup BEFORE any collection: if a deploy comes up against a
    volume that is already full, this is what frees it so the collector can write
    again. Then repeats on its own cadence, independent of collection health — a
    failing collector must never be able to stop retention.
    """
    while True:
        job_started = time.perf_counter()
        job_result = "failure"
        try:
            await _run_janitor_once()
            job_result = "success"
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "ERROR", "job.janitor.loop_warning", str(exc),
                job="janitor", result="failure", error_code=type(exc).__name__,
            )
        finally:
            # Release the collector even if the pass failed: a broken janitor must
            # not also mean a frozen feed.
            _janitor_ready.set()
            _record_job_result(
                "janitor", result=job_result, duration_seconds=time.perf_counter() - job_started
            )
        await asyncio.sleep(settings.retention_interval_seconds)


async def _wallet_intelligence_loop() -> None:
    if settings.wallet_discovery_enabled:
        try:
            await asyncio.wait_for(_wallet_discovery_ready.wait(), timeout=180)
        except asyncio.TimeoutError:
            log_event(
                _log, "WARNING", "job.wallets.discovery_wait_timeout",
                "discovery still running; reconciling the prior roster",
                job="wallet_intelligence", result="warning",
            )
    while True:
        job_started = time.perf_counter()
        job_result = "failure"
        try:
            result = await collect_wallet_intelligence_once()
            log_event(
                _log, "INFO", "job.wallets.completed", "wallet intelligence pass completed",
                job="wallet_intelligence", result="success",
                observed=result["wallets_observed"],
                cashflows=result["cashflows_recorded"],
                fills=result["fills_recorded"],
                vault_ticks=result["vaults_ticked"],
            )
            job_result = "success"
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "ERROR", "job.wallets.loop_warning", str(exc),
                job="wallet_intelligence", result="failure", error_code=type(exc).__name__,
            )
        finally:
            _record_job_result(
                "wallet_intelligence", result=job_result, duration_seconds=time.perf_counter() - job_started
            )
        await asyncio.sleep(settings.wallet_collect_interval_seconds)


async def _wallet_discovery_loop() -> None:
    """Refresh the active Hyperliquid/Lighter roster, then repeat every six hours."""
    while True:
        job_started = time.perf_counter()
        job_result = "failure"
        try:
            result = await discover_wallets_once()
            log_event(
                _log, "INFO", "job.wallet_discovery.completed",
                "wallet discovery pass completed",
                job="wallet_discovery", result="success",
                active=result["active"], created=result["created"],
                reactivated=result["reactivated"], retired=result["retired"],
                shortlisted=result["shortlisted"], venues=result["venues"],
                errors=len(result["errors"]),
            )
            job_result = "success"
        except Exception as exc:  # noqa: BLE001
            # A failed/partial discovery never mutates the last known-good roster.
            log_event(
                _log, "ERROR", "job.wallet_discovery.loop_warning",
                f"keeping prior roster: {exc}",
                job="wallet_discovery", result="failure", error_code=type(exc).__name__,
            )
        finally:
            _wallet_discovery_ready.set()
            _record_job_result(
                "wallet_discovery", result=job_result,
                duration_seconds=time.perf_counter() - job_started,
            )
        await asyncio.sleep(settings.wallet_discovery_interval_seconds)


async def _wallet_event_stream_after_discovery() -> None:
    if settings.wallet_discovery_enabled:
        try:
            await asyncio.wait_for(_wallet_discovery_ready.wait(), timeout=180)
        except asyncio.TimeoutError:
            log_event(
                _log, "WARNING", "job.wallet_events.discovery_wait_timeout",
                "discovery still running; using the prior roster",
                job="wallet_events", result="warning",
            )
    await wallet_event_stream_loop()


async def _source_refresh_loop() -> None:
    """Keep attached URL sources from silently going stale.

    A link attached once and never re-read is a permanent snapshot: an agent
    citing a page that has since been rewritten would show the old text with a
    current retrieval time. Changed pages become new source records rather than
    edits, so a decision that already cited the old one keeps meaning what it
    said.
    """
    from sqlmodel import Session

    from .database import engine
    from .services import source_ingestion

    while True:
        job_started = time.perf_counter()
        job_result = "failure"
        try:
            with Session(engine) as session:
                result = await source_ingestion.refresh_due_sources(
                    session,
                    max_age_seconds=settings.agent_source_max_age_seconds,
                    limit=settings.agent_source_refresh_batch,
                )
            if result["refreshed"] or result["failed"]:
                log_event(
                    _log, "INFO", "job.sources.refresh_completed",
                    "source refresh pass completed",
                    job="sources", result="success",
                    due=result["due"], refreshed=result["refreshed"],
                    changed=result["changed"], failed=result["failed"],
                )
            job_result = "success"
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "ERROR", "job.sources.loop_warning", str(exc),
                job="sources", result="failure", error_code=type(exc).__name__,
            )
        finally:
            _record_job_result(
                "source_refresh", result=job_result,
                duration_seconds=time.perf_counter() - job_started,
            )
        await asyncio.sleep(settings.agent_source_refresh_interval_seconds)


async def _vault_accounting_loop() -> None:
    """Keep the public marketplace-metrics snapshot from going empty.

    `/v1/explore/agents` INNER JOINs `vault_marketplace_metrics`; a row that is
    never written makes the whole explore surface disappear rather than merely
    show stale numbers. `run_vault_accounting_cycle` is the only writer, and
    nothing else in the process schedules it, so this loop is what stands
    between "the marketplace exists" and "the marketplace is permanently
    empty". The cycle is an idempotent upsert, so a failed pass loses nothing
    but a single interval; the loop therefore swallows every error, records the
    outcome, and always sleeps before retrying rather than dying and taking the
    marketplace down until the next deploy.
    """
    from datetime import datetime, timezone

    from sqlmodel import Session

    from .database import engine
    from .jobs.vault_accounting import run_vault_accounting_cycle

    while True:
        job_started = time.perf_counter()
        job_result = "failure"
        try:
            # `run_vault_accounting_cycle` is synchronous and commits its own
            # transaction, so it runs directly (no await) and the loop does not
            # commit again -- doing so would be a redundant no-op commit.
            with Session(engine) as session:
                report = run_vault_accounting_cycle(
                    session, now=datetime.now(timezone.utc)
                )
            log_event(
                _log, "INFO", "job.vault_accounting.cycle_completed",
                "vault accounting cycle completed",
                job="vault_accounting", result="success",
                marketplace_metrics=report["marketplace_metrics"],
                snapshot_interval=report["snapshot_interval"],
                snapshot_daily=report["snapshot_daily"],
                fee_settlement=report["fee_settlement"],
                invariant_checks=report["invariant_checks"],
            )
            job_result = "success"
        except Exception as exc:  # noqa: BLE001
            log_event(
                _log, "ERROR", "job.vault_accounting.loop_warning", str(exc),
                job="vault_accounting", result="failure",
                error_code=type(exc).__name__,
            )
        finally:
            _record_job_result(
                "vault_accounting", result=job_result,
                duration_seconds=time.perf_counter() - job_started,
            )
        await asyncio.sleep(settings.v1_vault_accounting_interval_seconds)


@app.post("/jobs/collect", tags=["jobs"])
async def collect_async_endpoint():
    """Kick off a collection in the background and return immediately.

    The UI's "Refresh data" calls this so it never blocks on the multi-minute
    full run; it then reloads markets once the job reports done.
    """
    if _collect_state["running"]:
        return {"started": False, "running": True, "started_at": _collect_state["started_at"]}
    # Cooldown: refuse to kick another full multi-venue scrape if one just ran.
    # Bounds abuse (amplification against exchange APIs) while keeping the UI's
    # "Refresh data" usable; the auto-loop covers routine freshness regardless.
    finished = _collect_state.get("finished_at")
    if finished and (time.time() - finished) < settings.manual_collect_cooldown_seconds:
        retry_after = settings.manual_collect_cooldown_seconds - (time.time() - finished)
        return {"started": False, "running": False, "cooldown": True, "retry_after": round(retry_after, 1)}
    _collect_state.update(running=True, started_at=time.time(), finished_at=None)
    asyncio.create_task(_run_collection())
    return {"started": True, "running": True, "started_at": _collect_state["started_at"]}


@app.get("/jobs/collect/status", tags=["jobs"])
async def collect_status_endpoint():
    """Report whether a background collection is in progress and its last result."""
    last = _collect_state["last"] or {}
    return {
        "running": _collect_state["running"],
        "started_at": _collect_state["started_at"],
        "finished_at": _collect_state["finished_at"],
        "last": {
            "ok": last.get("ok"),
            "markets_seen": last.get("markets_seen"),
            "scored": last.get("scored"),
            "venue_status": last.get("venue_status", {}),
            "degraded": sorted(
                v for v, s in (last.get("venue_status") or {}).items() if not s.get("ok")
            ),
            "errors": last.get("errors"),
            "duration_seconds": last.get("duration_seconds"),
        }
        if last
        else None,
    }
