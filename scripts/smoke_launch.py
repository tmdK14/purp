"""Phase 6 WS6 launch smoke test for Purp.

Safe, LOCAL-only. Nineteen ordered checks exercise the paper-only launch
surface end to end. By default (``base_url is None``) the FastAPI app is built
in-process and driven over ``httpx.ASGITransport`` -- no real socket, port, or
thread is opened, so the run is fast, deterministic, and importable from a
pytest release gate. Pass ``base_url`` to drive a running loopback server
instead (that server must be started against the same ``PURP_*`` environment
this script configures -- same temp SQLite database and credential pepper --
so the seeded credential and agent resolve; see ``_configure_database``).

The seeded runtime credential exists only inside this Python process (and, in
live mode, the ``Authorization`` header sent to the loopback server). It is
NEVER printed, logged, or placed in any check detail; check 19 proves that by
scanning the whole accumulated report for every encoding of the plaintext.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable
from urllib.parse import quote

import httpx


ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "apps" / "api"
COMMITTED_OPENAPI = ROOT / "openapi" / "openapi.json"
sys.path.insert(0, str(API_ROOT))


# --- report model -----------------------------------------------------------


@dataclass(frozen=True)
class SmokeCheck:
    name: str
    passed: bool
    detail: str


@dataclass
class SmokeReport:
    checks: list[SmokeCheck] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)


# --- credential redaction (mirrors verify_live_sdk._credential_representations) ---


def _credential_representations(credential: str) -> frozenset[str]:
    raw = credential.encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    standard = base64.b64encode(raw).decode("ascii")
    urlsafe = base64.urlsafe_b64encode(raw).decode("ascii")
    digest_standard = base64.b64encode(digest).decode("ascii")
    digest_urlsafe = base64.urlsafe_b64encode(digest).decode("ascii")
    return frozenset(
        {
            credential,
            quote(credential, safe="~()*!.'-_"),
            quote(credential, safe=";/?:@&=+$,-_.!~*'()#"),
            standard,
            standard.rstrip("="),
            urlsafe,
            urlsafe.rstrip("="),
            raw.hex(),
            raw.hex().upper(),
            digest.hex(),
            digest.hex().upper(),
            digest_standard,
            digest_standard.rstrip("="),
            digest_urlsafe,
            digest_urlsafe.rstrip("="),
        }
    )


# --- environment + schema (mirrors verify_live_sdk._configure_database) ------


def _configure_database(temp: Path) -> dict[str, str]:
    """Set the safe, local-only PURP_* environment and migrate a temp SQLite DB.

    Same safe posture as ``verify_live_sdk._configure_database`` (Redis, the
    agent worker, collectors, and execution all OFF; a throwaway SQLite file so
    ``apps/api/purp.db`` is never touched), PLUS three launch-check knobs:
    ``PURP_ENVIRONMENT=development``, a test ``PURP_METRICS_TOKEN`` (check 15),
    and a test ``PURP_ADMIN_ADDRESSES`` allowlist (checks 16/17). The runtime
    protocol/SDK pair is deliberately left at the committed defaults (3.0 /
    0.3.0) so the in-process app serves exactly the frozen contract.
    """
    database = (temp / "smoke-launch.db").as_posix()
    env = os.environ.copy()
    env.update(
        {
            "PURP_DATABASE_URL": f"sqlite:///{database}",
            "PURP_ENVIRONMENT": "development",
            "PURP_METRICS_TOKEN": "smoke-launch-metrics-token",
            # A single well-formed wallet so `admin_address_list` never raises.
            "PURP_ADMIN_ADDRESSES": "0x" + "a" * 40,
            "PURP_AGENT_KEY_PEPPER": "smoke-launch-test-pepper",
            "PURP_AGENT_KEY_PEPPER_VERSION": "91",
            "PURP_AGENT_KEY_PREVIOUS_PEPPERS_JSON": "{}",
            "PURP_RUNTIME_REDIS_URL": "",
            "PURP_RUNTIME_REQUIRE_REDIS": "false",
            "PURP_RETENTION_INTERVAL_SECONDS": "0",
            "PURP_AUTO_COLLECT": "false",
            "PURP_WALLET_AUTO_COLLECT": "false",
            "PURP_WALLET_DISCOVERY_ENABLED": "false",
            "PURP_WALLET_EVENT_STREAM": "false",
            "PURP_EXECUTION_ENABLED": "false",
            "PURP_LAUNCHPAD_ENABLED": "false",
            "PURP_AGENT_WORKER_ENABLED": "false",
            "PURP_RUNTIME_MONITOR_SECONDS": "0",
            "PURP_AGENT_SOURCE_REFRESH_ENABLED": "false",
            "PURP_AGENT_LIVE_TRADING_ENABLED": "false",
        }
    )
    # Apply to THIS process's environment before any `app.*` import so the
    # settings singleton (built at first import) reflects the safe values.
    os.environ.update({k: v for k, v in env.items() if k.startswith("PURP_")})
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return env


# --- seed (reuses verify_live_sdk._seed_runtime's graph) ---------------------


@dataclass(frozen=True)
class SeededRuntime:
    credential: str
    agent_id: int
    version_id: int
    deployment_id: int
    credential_id: int
    vault_id: int


def _seed_runtime() -> SeededRuntime:
    """Seed the live-testnet agent graph the checks need.

    Reuses ``verify_live_sdk._seed_runtime``'s
    User -> StrategyAgent -> AgentVersion -> Vault -> VaultRiskLimits ->
    AgentDeployment -> Venue -> Market -> MarketSnapshot -> AgentApiKey chain,
    then adds what a launch smoke test additionally requires: the agent is made
    PUBLIC (``visibility='public'``, ``published_at`` set, not archived) and a
    ``VaultMarketplaceMetrics`` row is upserted so the vault surfaces on the
    public marketplace (check 14). The credential plaintext is returned for
    in-process header use only and is never persisted or printed.
    """
    from sqlmodel import Session

    from app.config import settings
    from app.database import engine
    from app.models import AgentDeployment, Market, MarketSnapshot, StrategyAgent, Venue
    from app.v1.credentials import CANONICAL_RUNTIME_SCOPES, generate_agent_key
    from app.v1.models import (
        AgentApiKey,
        AgentVersion,
        User,
        Vault,
        VaultMarketplaceMetrics,
        VaultRiskLimits,
    )

    now = datetime.now(timezone.utc)
    owner = "0x" + "7" * 40
    with Session(engine) as session:
        user = User(wallet_address=owner)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=owner,
            owner_wallet_address=owner,
            owner_user_id=user.id,
            name="Smoke Launch Agent",
            slug="smoke-launch-agent",
            ticker="SMOKE",
            status="restricted_live",
            visibility="public",
            published_at=now,
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version=settings.runtime_protocol_supported,
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Smoke Launch Vault",
            mode="restricted_live",
            status="active",
            capacity=Decimal("10000"),
            net_asset_value=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("2"),
            max_order_notional=Decimal("100"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="smoke-launch",
            owner_address=owner,
            idempotency_key="smoke-launch-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all([agent, limits, deployment])
        session.flush()
        venue = Venue(name="Smoke gate", slug="smoke-gate", type="DEX")
        session.add(venue)
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                timestamp=now,
                mark_price=60_000,
                volume_24h=1_000_000,
            )
        )
        # Public marketplace read model: one eligible-vault row so the seeded
        # public agent is returned by GET /v1/explore/agents.
        session.add(
            VaultMarketplaceMetrics(
                vault_id=vault.id,
                agent_id=agent.id,
                mode="restricted_live",
                nav_status="unavailable",
                deposits_open=False,
            )
        )
        generated = generate_agent_key("restricted_live", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        return SeededRuntime(
            credential=generated.plaintext,
            agent_id=agent.id,
            version_id=version.id,
            deployment_id=deployment.id,
            credential_id=credential.id,
            vault_id=vault.id,
        )


# --- check runner -----------------------------------------------------------


class _CheckRunner:
    def __init__(self) -> None:
        self.checks: list[SmokeCheck] = []

    def run(self, name: str, fn: Callable[[], str]) -> None:
        try:
            detail = fn()
            self.checks.append(SmokeCheck(name=name, passed=True, detail=detail))
        except AssertionError as error:
            self.checks.append(SmokeCheck(name=name, passed=False, detail=str(error)))
        except Exception as error:  # noqa: BLE001 - any error is a failed check
            self.checks.append(
                SmokeCheck(
                    name=name,
                    passed=False,
                    detail=f"{type(error).__name__}: {error}",
                )
            )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


class _ASGISyncClient:
    """Synchronous facade over an in-process ASGI app.

    ``httpx.ASGITransport`` is async-only, so it cannot back a synchronous
    ``httpx.Client``. Each request here is dispatched through a fresh
    ``httpx.AsyncClient`` + ``ASGITransport`` inside ``asyncio.run`` -- the app
    is exercised entirely in-process with NO real socket, port, or persistent
    thread, exactly the deterministic, test-friendly transport the gate needs.
    ``.get``/``.post`` return real ``httpx.Response`` objects so the checks are
    identical whether they run in-process or against a live ``base_url``.
    """

    def __init__(self, app: Any, base_url: str = "http://smoke") -> None:
        self._app = app
        self._base_url = base_url

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport, base_url=self._base_url
            ) as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(_go())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._request("POST", url, **kwargs)

    def __enter__(self) -> "_ASGISyncClient":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


# --- the 19 checks ----------------------------------------------------------


def _run_checks(
    client: Any, seeded: SeededRuntime, engine: Any
) -> list[SmokeCheck]:
    from sqlmodel import Session

    from app.config import settings
    from app.models import AgentDeployment
    from app.v1.credentials import CANONICAL_RUNTIME_SCOPES

    runner = _CheckRunner()

    runtime_headers = {
        "Authorization": f"Bearer {seeded.credential}",
        "X-Purp-Protocol-Version": settings.runtime_protocol_supported,
        "X-Purp-SDK-Version": settings.runtime_sdk_supported,
        "X-Purp-Runtime-Version": "smoke-launch/1.0",
        "X-Purp-Agent-Version": "1",
    }
    canonical_scopes = sorted(CANONICAL_RUNTIME_SCOPES)

    # 1 -----------------------------------------------------------------
    def check_health() -> str:
        resp = client.get("/health")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        body = resp.json()
        _require(body.get("status") == "ok", f"status not ok: {body.get('status')!r}")
        return "GET /health 200 status=ok"

    runner.run("01_health", check_health)

    # 2 -----------------------------------------------------------------
    def check_health_venues() -> str:
        resp = client.get("/health/venues")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        body = resp.json()
        # This endpoint returns a per-venue STATUS OBJECT (venue_status map),
        # not a bare list; assert the documented shape rather than a list.
        _require(isinstance(body, dict), "body is not a JSON object")
        _require("venue_status" in body, "venue_status key missing")
        return "GET /health/venues 200 venue_status present"

    runner.run("02_health_venues", check_health_venues)

    # 3 -----------------------------------------------------------------
    def check_openapi() -> str:
        resp = client.get("/openapi.json")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        served = resp.json()
        _require(COMMITTED_OPENAPI.exists(), f"committed spec missing: {COMMITTED_OPENAPI}")
        committed = json.loads(COMMITTED_OPENAPI.read_text(encoding="utf-8"))
        # Compare parsed documents (formatting of the committed file uses
        # sort_keys+indent, the served body does not) -- a semantic mismatch
        # means the checked-in contract drifted from the live app.
        if served != committed:
            served_paths = set(served.get("paths", {}))
            committed_paths = set(committed.get("paths", {}))
            only_served = sorted(served_paths - committed_paths)[:5]
            only_committed = sorted(committed_paths - served_paths)[:5]
            raise AssertionError(
                "served /openapi.json does not match committed openapi/openapi.json; "
                f"paths only-served={only_served} only-committed={only_committed}; "
                "run `python scripts/export_openapi.py` and commit"
            )
        return f"served /openapi.json matches committed spec ({len(served.get('paths', {}))} paths)"

    runner.run("03_openapi_matches_committed", check_openapi)

    # 4 -----------------------------------------------------------------
    # Agent creation via POST /v1/agents requires a wallet-signed session
    # (nonce -> signature -> bearer), which is heavy and orthogonal to launch
    # readiness, so the agent is SEEDED and its existence is asserted through a
    # REAL public read endpoint (GET /v1/public/agents/{id}).
    def check_agent_created() -> str:
        resp = client.get(f"/v1/public/agents/{seeded.agent_id}")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        body = resp.json()
        _require(
            body["agent"]["id"] == seeded.agent_id,
            f"agent id mismatch: {body['agent'].get('id')}",
        )
        return f"seeded agent id={seeded.agent_id} readable via GET /v1/public/agents/{{id}}"

    runner.run("04_agent_created", check_agent_created)

    # 5 -----------------------------------------------------------------
    # AgentVersion is SEEDED (activated); verified via the real public
    # versions endpoint, which only lists activated versions.
    def check_version_activated() -> str:
        resp = client.get(f"/v1/public/agents/{seeded.agent_id}/versions")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        items = resp.json()["items"]
        match = [v for v in items if v["version"] == 1 and v["activated_at"]]
        _require(bool(match), f"no activated version 1 in {items}")
        return "seeded AgentVersion v1 activated (GET /v1/public/agents/{id}/versions)"

    runner.run("05_version_activated", check_version_activated)

    # 6 -----------------------------------------------------------------
    # AgentDeployment is SEEDED; verified against the durable row (a
    # restricted_live, running, version-bound deployment). It is additionally exercised live by
    # the runtime credential in checks 8-11 (every runtime call resolves it).
    def check_deployment() -> str:
        with Session(engine) as session:
            dep = session.get(AgentDeployment, seeded.deployment_id)
            _require(dep is not None, "deployment row missing")
            _require(dep.status == "running", f"status={dep.status!r}")
            _require(dep.environment == "restricted_live", f"environment={dep.environment!r}")
            _require(
                dep.agent_version_id == seeded.version_id,
                "deployment not bound to seeded version",
            )
        return f"seeded AgentDeployment id={seeded.deployment_id} restricted_live/running/version-bound"

    runner.run("06_deployment", check_deployment)

    # 7 -----------------------------------------------------------------
    # Runtime credential is SEEDED via generate_agent_key (deployment-bound,
    # canonical scopes). Its functional validity is proven by checks 8-11; here
    # the durable binding + scope grant is asserted. Plaintext never surfaces.
    def check_credential() -> str:
        from app.v1.models import AgentApiKey

        with Session(engine) as session:
            record = session.get(AgentApiKey, seeded.credential_id)
            _require(record is not None, "credential row missing")
            _require(
                record.deployment_id == seeded.deployment_id,
                "credential not bound to deployment",
            )
            _require(
                sorted(record.scopes) == canonical_scopes,
                "credential scopes are not the canonical set",
            )
            _require(record.environment == "restricted_live", f"environment={record.environment!r}")
        return "seeded deployment-bound runtime credential with canonical scopes"

    runner.run("07_runtime_credential", check_credential)

    # 8 -----------------------------------------------------------------
    def check_capabilities() -> str:
        resp = client.get("/v1/runtime/capabilities", headers=runtime_headers)
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        body = resp.json()
        _require(
            body["allowed_scopes"] == canonical_scopes,
            f"allowed_scopes != canonical: {body['allowed_scopes']}",
        )
        _require(
            body["effective_scopes"] == canonical_scopes,
            f"effective_scopes != canonical: {body['effective_scopes']}",
        )
        _require(body["compatibility"] == "SUPPORTED", f"compat={body['compatibility']}")
        _require(body["execution_enabled"] is False, "execution_enabled must be False")
        return "GET /v1/runtime/capabilities 200 canonical scopes, execution disabled"

    runner.run("08_capabilities", check_capabilities)

    # 9 -----------------------------------------------------------------
    def check_context() -> str:
        resp = client.get("/v1/runtime/context", headers=runtime_headers)
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        return "GET /v1/runtime/context 200"

    runner.run("09_context", check_context)

    # 10 ----------------------------------------------------------------
    def check_heartbeat() -> str:
        resp = client.post(
            "/v1/runtime/heartbeat",
            headers=runtime_headers,
            json={
                "runtime_boot_id": "smoke-launch-boot-0001",
                "sequence": 0,
                "runtime_status": "healthy",
                "runtime_language": "python",
                "uptime_seconds": 1,
            },
        )
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        return "POST /v1/runtime/heartbeat 200"

    runner.run("10_heartbeat", check_heartbeat)

    # 11 ----------------------------------------------------------------
    # A paper trade intent through the execution-disabled structural path.
    # NOTE: `ErrorCode.EXECUTION_DISABLED` DOES exist (app/v1/errors.py) and is
    # raised by the execution interface, but the runtime trade-intents path does
    # NOT return it: the Phase-2 paper-only behavior is to "record a structured
    # intent, never execute", so the endpoint returns a 201 structured
    # acceptance (id + status=received) with `execution_enabled=False` and NO
    # order and NO fill. A readiness run is started, then the intent carries its id.
    state: dict[str, Any] = {}

    def check_trade_intent() -> str:
        start = client.post(
            "/v1/runtime/readiness-runs",
            headers={**runtime_headers, "Idempotency-Key": "smoke-readiness-0001"},
        )
        _require(start.status_code == 201, f"readiness start {start.status_code}")
        run_id = start.json()["id"]
        state["readiness_run_id"] = run_id

        body = {
            "client_intent_id": "smoke-ci-0001",
            "market": "BTC-PERP",
            "action": "open",
            "side": "long",
            "notional_usd": "1",
            "readiness_run_id": run_id,
        }
        state["intent_body"] = body
        resp = client.post(
            "/v1/runtime/trade-intents",
            headers={**runtime_headers, "Idempotency-Key": "smoke-intent-0001"},
            json=body,
        )
        _require(resp.status_code == 201, f"expected 201, got {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        _require("id" in payload, "response missing intent id")
        _require(payload.get("status") == "received", f"status={payload.get('status')!r}")
        _require(
            payload.get("execution_enabled") is False,
            "execution_enabled must be False (no execution)",
        )
        # Structured acceptance shape only: never an order/fill body.
        _require("order_id" not in payload, "structural acceptance must not carry an order")
        state["intent_id"] = payload["id"]
        return (
            f"POST /v1/runtime/trade-intents 201 structured intent id={payload['id']}, "
            "execution_enabled=False, no fill"
        )

    runner.run("11_trade_intent_execution_disabled", check_trade_intent)

    # 12 ----------------------------------------------------------------
    def check_idempotency_replay() -> str:
        _require("intent_id" in state, "prerequisite check 11 did not record an intent")
        resp = client.post(
            "/v1/runtime/trade-intents",
            headers={**runtime_headers, "Idempotency-Key": "smoke-intent-0001"},
            json=state["intent_body"],
        )
        # A completed idempotency claim replays as 409 IDEMPOTENCY_REPLAY that
        # references the SAME resource -- proving no second intent was created.
        _require(resp.status_code == 409, f"expected 409 replay, got {resp.status_code}")
        body = resp.json()
        _require(
            body.get("code") == "IDEMPOTENCY_REPLAY",
            f"expected IDEMPOTENCY_REPLAY, got {body.get('code')}",
        )
        resource_id = str(body.get("details", {}).get("resource_id"))
        _require(
            resource_id == str(state["intent_id"]),
            f"replay resource_id {resource_id} != original {state['intent_id']}",
        )
        return "replay with same Idempotency-Key -> 409 IDEMPOTENCY_REPLAY, same resource (no double effect)"

    runner.run("12_idempotency_replay", check_idempotency_replay)

    # 13 ----------------------------------------------------------------
    def check_read_intent() -> str:
        _require("intent_id" in state, "prerequisite check 11 did not record an intent")
        resp = client.get(
            f"/v1/runtime/trade-intents/{state['intent_id']}", headers=runtime_headers
        )
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        body = resp.json()
        _require(body["id"] == state["intent_id"], "intent id mismatch on read-back")
        _require(body["market"] == "BTC-PERP", f"market={body['market']!r}")
        _require(body["action"] == "open" and body["side"] == "long", "action/side mismatch")
        _require(body.get("order_id") is None, "structural intent must have no order")
        return "GET /v1/runtime/trade-intents/{id} 200 consistent, no order"

    runner.run("13_read_intent", check_read_intent)

    # 14 ----------------------------------------------------------------
    def check_marketplace() -> str:
        resp = client.get("/v1/explore/agents")
        _require(resp.status_code == 200, f"expected 200, got {resp.status_code}")
        items = resp.json()["items"]
        match = [c for c in items if c["agent_id"] == seeded.agent_id]
        _require(bool(match), f"seeded public agent {seeded.agent_id} absent from marketplace")
        return f"GET /v1/explore/agents returns seeded public agent id={seeded.agent_id}"

    runner.run("14_marketplace", check_marketplace)

    # 15 ----------------------------------------------------------------
    def check_metrics() -> str:
        ok = client.get("/metrics", headers={"X-Metrics-Token": settings.metrics_token})
        _require(ok.status_code == 200, f"with token expected 200, got {ok.status_code}")
        denied = client.get("/metrics")
        _require(
            denied.status_code in (401, 403),
            f"without token expected 401/403, got {denied.status_code}",
        )
        return f"GET /metrics with X-Metrics-Token 200; without -> {denied.status_code}"

    runner.run("15_metrics_auth", check_metrics)

    # 16 ----------------------------------------------------------------
    def check_admin_denied() -> str:
        # A runtime credential (Authorization: Bearer purp_test_...) is resolved
        # on the admin surface as a would-be human-admin session; it fails the
        # admin token/allowlist and is denied -- no privilege escalation.
        resp = client.post(
            f"/v1/admin/agents/{seeded.agent_id}/pause",
            headers={"Authorization": f"Bearer {seeded.credential}"},
            json={"reason": "smoke launch privilege probe", "confirm": True},
        )
        _require(
            resp.status_code in (401, 403),
            f"expected 401/403, got {resp.status_code}",
        )
        return f"runtime credential -> POST /v1/admin/agents/{{id}}/pause {resp.status_code} (denied)"

    runner.run("16_admin_no_escalation", check_admin_denied)

    # 17 ----------------------------------------------------------------
    def check_forbidden_capability() -> str:
        # Concrete forbidden capability: revoking an agent's runtime key is an
        # admin-only control; the runtime credential cannot reach it.
        resp = client.post(
            f"/v1/admin/agents/{seeded.agent_id}/keys/{seeded.credential_id}/revoke",
            headers={"Authorization": f"Bearer {seeded.credential}"},
            json={"reason": "smoke launch forbidden probe", "confirm": True},
        )
        _require(
            resp.status_code in (401, 403),
            f"expected 401/403, got {resp.status_code}",
        )
        return f"runtime credential -> POST /v1/admin/.../keys/{{id}}/revoke {resp.status_code} (blocked)"

    runner.run("17_forbidden_capability", check_forbidden_capability)

    # 18 ----------------------------------------------------------------
    def check_release_flags() -> str:
        _require(
            settings.restricted_live_enabled is False,
            "restricted_live_enabled must be False",
        )
        _require(
            settings.public_live_enabled is False,
            "public_live_enabled must be False",
        )
        return "restricted_live_enabled=False and public_live_enabled=False (no live execution)"

    runner.run("18_release_flags", check_release_flags)

    # 19 ----------------------------------------------------------------
    def check_credential_redaction() -> str:
        # Scan every prior check's name + detail for any encoding of the
        # plaintext credential. `_credential_representations` covers raw,
        # URL/percent, base64 (std + urlsafe, padded + stripped), hex, and the
        # sha256 digest in each of those encodings.
        accumulated = "\n".join(f"{c.name}: {c.detail}" for c in runner.checks)
        leaked = [
            rep
            for rep in _credential_representations(seeded.credential)
            if rep and rep in accumulated
        ]
        _require(not leaked, "credential material leaked into report output")
        return "no credential representation appears in any check output/detail"

    runner.run("19_credential_redaction", check_credential_redaction)

    return runner.checks


# --- orchestration ----------------------------------------------------------


def _print_report(report: SmokeReport) -> None:
    name_width = max((len(c.name) for c in report.checks), default=4)
    print("=" * 72)
    print("Purp launch smoke test")
    print("=" * 72)
    for check in report.checks:
        status = "PASS" if check.passed else "FAIL"
        print(f"[{status}] {check.name.ljust(name_width)}  {check.detail}")
    print("-" * 72)
    passed = sum(1 for c in report.checks if c.passed)
    print(f"{passed}/{len(report.checks)} checks passed -- {'OK' if report.ok else 'FAILED'}")
    print("=" * 72)


def run_smoke(base_url: str | None = None) -> SmokeReport:
    """Run the 19-check launch smoke test and return a :class:`SmokeReport`.

    ``base_url is None`` (default; used by the release gate): the FastAPI app is
    built in-process and driven over an ASGI transport -- no socket/port/thread.
    A ``base_url`` drives that running loopback server instead (it must share
    the ``PURP_*`` environment this configures; see ``_configure_database``).
    """
    with TemporaryDirectory(prefix="purp-smoke-launch-") as directory:
        temp = Path(directory)
        _configure_database(temp)
        seeded = _seed_runtime()

        from app.database import engine

        try:
            if base_url is None:
                from app.main import app

                # In-process ASGI dispatch: no real socket/port/thread. Each
                # request runs the app via ASGITransport under asyncio.run.
                with _ASGISyncClient(app, base_url="http://smoke") as client:
                    checks = _run_checks(client, seeded, engine)
            else:
                with httpx.Client(base_url=base_url, timeout=30.0) as client:
                    checks = _run_checks(client, seeded, engine)
        finally:
            engine.dispose()

    return SmokeReport(checks=checks)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=None,
        help="Drive a running loopback server instead of the in-process app.",
    )
    args = parser.parse_args()
    report = run_smoke(base_url=args.base_url)
    _print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
