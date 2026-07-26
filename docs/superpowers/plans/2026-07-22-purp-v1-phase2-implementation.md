# Purp Agent Vaults V1 Phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver the complete paper-only developer path from transactional agent creation through authenticated custom-runtime connectivity, locally packed TypeScript SDK/CLI packages, readiness evidence, and static developer UI.

**Architecture:** Extend the existing FastAPI control plane with strictly separated wallet and runtime principals, PostgreSQL-authoritative lifecycle/idempotency/readiness state, Redis-backed hot limits, and cached normalized market reads. Generate `@purp/protocol` from OpenAPI, layer `@purp/sdk` and `@purp/cli` above it, and consume the same generated contracts in isolated static Next.js developer routes.

**Tech Stack:** Python 3.12+, FastAPI, SQLModel/SQLAlchemy, Alembic, PostgreSQL, SQLite tests, Redis 5+, pytest, TypeScript 5.5, Node.js 20+, npm workspaces, openapi-typescript 7.13, tsup, Vitest, Playwright, Next.js 14.

## Global Constraints

- Runtime protocol version is `2.0`; protocol `1.0` is `DEPRECATED`, not authorization input.
- Protocol, SDK, and CLI package versions are exactly `0.2.0`; nothing is published to npm.
- New keys use unpadded base64url components: an 8-byte prefix encoded to exactly 11 characters and a 32-byte secret encoded to exactly 43 characters.
- Key syntax is exactly `purp_(test|live)_[A-Za-z0-9_-]{11}_[A-Za-z0-9_-]{43}`.
- The visible `test`/`live` marker is informational; stored environment, deployment, and scopes are authoritative.
- New keys use `credential_schema_version = 2`, `digest_algorithm = HMAC_SHA256`, and a stored pepper version.
- Wallet bearer sessions never authenticate runtime routes; runtime keys never authenticate management/admin routes.
- Redis is required when `PURP_RUNTIME_REQUIRE_REDIS=true`; local in-process limiting is allowed only when that flag is false.
- Durable PostgreSQL idempotency, operational deduplication, and database uniqueness remain separate.
- Runtime trade intents are structural, paper-only, excluded from performance, and never execute in Phase 2.
- Existing plaintext credentials are never retrievable; owner lists expose metadata only.
- `purp-app` remains a static export; credentials live only in React memory and never enter browser persistence or telemetry.
- Packed manifests contain exact `0.2.0` dependencies and no `workspace:`, `file:`, absolute path, or development-only runtime dependency.
- Preserve all user-owned uncommitted `purp-app` changes and stage Phase 2 paths/hunks selectively.

## File and Responsibility Map

### `purp`

| File | Responsibility |
| --- | --- |
| `apps/api/app/v1/models.py` | Credential extensions, durable idempotency/readiness models, and runtime-event evidence fields. |
| `apps/api/app/models.py` | Deployment heartbeat projection fields. |
| `apps/api/alembic/versions/20260722_0400_phase2_runtime_protocol.py` | Additive Phase 2 schema revision `74ac0c85427e`. |
| `apps/api/app/v1/errors.py` | Stable error codes/envelope and request-ID helpers. |
| `apps/api/app/v1/redaction.py` | Backend secret redaction and bounded text/JSON validation. |
| `apps/api/app/v1/rate_limit.py` | Redis hot limiter plus explicit local-only fallback. |
| `apps/api/app/v1/idempotency.py` | Durable request claim, hash conflict, completion, and replay metadata. |
| `apps/api/app/v1/credentials.py` | Key encoding, peppered digest, lifecycle, scope normalization. |
| `apps/api/app/v1/lifecycle.py` | Transactional aggregate creation and owner lifecycle operations. |
| `apps/api/app/v1/runtime_auth.py` | Runtime principal dependency and absolute auth separation. |
| `apps/api/app/v1/compatibility.py` | Protocol/SDK/version-claim classification. |
| `apps/api/app/v1/runtime_context.py` | Bounded context, positions, and risk projections. |
| `apps/api/app/v1/runtime_market_data.py` | Cached normalized runtime market reads and freshness. |
| `apps/api/app/v1/heartbeat.py` | Heartbeat projection, restoration graph, transition events. |
| `apps/api/app/jobs/runtime_health.py` | Multi-worker-safe degradation/disconnection monitor. |
| `apps/api/app/v1/runtime_telemetry.py` | Decisions, log batches, structural intents, evidence hooks. |
| `apps/api/app/v1/readiness.py` | Immutable runs/results, server attestation, current staleness. |
| `apps/api/app/v1/sse.py` | V1 adapter over existing single-use stream-ticket convention. |
| `apps/api/app/v1/schemas.py` | Generated-contract source for all management/runtime DTOs. |
| `apps/api/app/v1/routes.py` | Wallet-management endpoints and deprecated key adapters. |
| `apps/api/app/v1/runtime_routes.py` | Runtime-only routes. |
| `apps/api/app/config.py`, `.env.example` | Security, Redis, compatibility, heartbeat, payload, and risk settings. |
| `apps/api/app/main.py` | Error/request-ID middleware and runtime-health lifespan task. |

### `purp-agent-kit`

| Path | Responsibility |
| --- | --- |
| `packages/protocol` | Generated schemas/types plus curated errors, headers, compatibility. |
| `packages/sdk-typescript` | Dual-module `@purp/sdk` transport and heartbeat lifecycle. |
| `packages/cli` | Cross-platform `purp` commands and starter generator. |
| `examples/basic-agent` | Deterministic SDK-only sample runtime. |
| `apps/desktop` | Minimal documented shell only. |
| `scripts/generate-protocol.mjs` | OpenAPI-to-protocol generation. |
| `scripts/verify-packed.mjs` | External manifest, install, module, CLI, and starter verification. |

### `purp-app`

| Path | Responsibility |
| --- | --- |
| `lib/api.ts` | Generated-type management wrappers with mutation no-retry semantics. |
| `app/developer/create/page.tsx` | Static aggregate-creation wizard. |
| `app/developer/agent/page.tsx` | Static query-param setup/runtime/readiness workspace. |
| `components/v1/*` | Checklist, credentials, runtime status, readiness history, paper labels. |
| `e2e/developer-onboarding.spec.ts` | Browser creation and memory-only credential flow. |

---

### Task 1: Add the Phase 2 database schema and safe migration

**Files:**
- Modify: `purp/apps/api/app/v1/models.py`
- Modify: `purp/apps/api/app/models.py`
- Create: `purp/apps/api/alembic/versions/20260722_0400_phase2_runtime_protocol.py`
- Create: `purp/apps/api/app/tests/test_v2_models.py`
- Create: `purp/apps/api/app/tests/test_v2_migration.py`

**Interfaces:**
- Produces: `IdempotencyRecord`, `ReadinessRun`, `ReadinessResult`; extended `AgentApiKey`, `AgentDeployment`, `RuntimeEvent`, and readiness-isolated `TradeIntent`.
- Consumes: Phase 1 revision `4352f7392ef0` and existing SQLModel metadata.

- [ ] **Step 1: Write failing model and migration tests**

```python
def test_phase2_credential_and_deployment_fields_exist():
    assert {
        "digest_algorithm", "pepper_version", "credential_schema_version",
        "legacy_scope_version", "replacement_key_id", "replaced_key_id",
    } <= set(AgentApiKey.__table__.c.keys())
    assert {
        "state_version", "heartbeat_sequence", "runtime_boot_id",
        "runtime_protocol_version", "sdk_version", "runtime_version",
        "runtime_language", "runtime_metadata", "last_heartbeat_persisted_at",
        "last_healthy_sample_at",
    } <= set(AgentDeployment.__table__.c.keys())


def test_readiness_evidence_tables_are_registered():
    assert {"idempotency_records", "readiness_runs", "readiness_results"} <= {
        IdempotencyRecord.__tablename__, ReadinessRun.__tablename__, ReadinessResult.__tablename__
    }


def test_runtime_event_can_reference_attested_and_deduplicated_work():
    assert {
        "credential_id", "request_id", "readiness_run_id", "log_batch_id",
        "transition_from", "transition_to", "state_version",
    } <= set(RuntimeEvent.__table__.c.keys())


def test_trade_intent_has_queryable_readiness_isolation():
    assert {"readiness_run_id", "is_readiness_test"} <= set(TradeIntent.__table__.c.keys())
```

- [ ] **Step 2: Run tests and confirm the missing-schema failure**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_models.py app/tests/test_v2_migration.py -q`

Expected: FAIL because Phase 2 models and revision `74ac0c85427e` do not exist.

- [ ] **Step 3: Add exact model fields and constraints**

```python
class IdempotencyRecord(SQLModel, table=True):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        Index("uq_idempotency_principal_endpoint_key", "principal_type", "principal_id", "endpoint", "idempotency_key", unique=True),
        Index("ix_idempotency_expires", "expires_at"),
    )
    id: int | None = Field(default=None, primary_key=True)
    principal_type: str
    principal_id: str
    endpoint: str
    idempotency_key: str
    request_hash: str
    status: str = "processing"
    response_status: int | None = None
    response_body: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    resource_type: str = ""
    resource_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None
    expires_at: datetime


class ReadinessRun(SQLModel, table=True):
    __tablename__ = "readiness_runs"
    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    agent_version_id: int = Field(foreign_key="agent_versions.id")
    credential_id: int = Field(foreign_key="agent_api_keys.id")
    status: str = "running"
    protocol_version: str
    sdk_version: str
    runtime_version: str
    validity_fingerprint: str
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None


class ReadinessResult(SQLModel, table=True):
    __tablename__ = "readiness_results"
    __table_args__ = (Index("uq_readiness_run_test", "readiness_run_id", "test_name", unique=True),)
    id: int | None = Field(default=None, primary_key=True)
    readiness_run_id: int = Field(foreign_key="readiness_runs.id", index=True)
    test_name: str
    status: str
    deployment_id: int
    agent_version_id: int
    credential_id: int
    protocol_version: str
    sdk_version: str
    runtime_version: str
    request_id: str = ""
    referenced_resource_type: str = ""
    referenced_resource_id: str = ""
    failure_code: str = ""
    diagnostic_details: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime
```

Extend the existing records with these exact persistence fields and nullability rules:

```python
# AgentApiKey additions
digest_algorithm: str = "sha256_legacy"
pepper_version: int | None = None
credential_schema_version: int = 1
legacy_scope_version: int = 1
replacement_key_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")
replaced_key_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")

# AgentDeployment additions
state_version: int = 0
heartbeat_sequence: int | None = None
runtime_boot_id: str = ""
runtime_protocol_version: str = ""
sdk_version: str = ""
runtime_version: str = ""
runtime_language: str = ""
runtime_metadata: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
last_heartbeat_persisted_at: datetime | None = None
last_healthy_sample_at: datetime | None = None

# RuntimeEvent additions; nullable values avoid collisions for unrelated events
credential_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")
request_id: str = ""
readiness_run_id: int | None = Field(default=None, foreign_key="readiness_runs.id")
log_batch_id: str | None = None
transition_from: str = ""
transition_to: str = ""
state_version: int | None = None

# TradeIntent additions; public/performance queries always exclude this class
readiness_run_id: int | None = Field(default=None, foreign_key="readiness_runs.id", index=True)
is_readiness_test: bool = Field(default=False, index=True)
```

Add migration revision `74ac0c85427e`, down revision `4352f7392ef0`, named constraints, legacy defaults (`sha256_legacy`, schema `1`, scope version `1`), a unique `(credential_id, log_batch_id)` index for non-null batches, and a unique `(deployment_id, event_type, state_version)` index for non-null transition versions. Before dropping Phase 2 structures, the downgrade must execute explicit `SELECT EXISTS` checks and raise `RuntimeError("Phase 2 credential or readiness evidence requires a forward fix")` if any schema-v2 credential, readiness run, or readiness result exists.

- [ ] **Step 4: Run schema and upgrade/down/upgrade tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_models.py app/tests/test_v2_migration.py -q`

Expected: PASS, including empty-fixture downgrade and populated-evidence refusal.

- [ ] **Step 5: Commit the schema slice**

```bash
git add apps/api/app/models.py apps/api/app/v1/models.py apps/api/alembic/versions/20260722_0400_phase2_runtime_protocol.py apps/api/app/tests/test_v2_models.py apps/api/app/tests/test_v2_migration.py
git commit -m "feat(v2): add runtime credential and readiness schema"
```

### Task 2: Add stable errors, durable idempotency, redaction, Redis limiting, and configuration

**Files:**
- Modify: `purp/apps/api/app/config.py`
- Modify: `purp/apps/api/app/main.py`
- Modify: `purp/apps/api/requirements.txt`
- Modify: `purp/.env.example`
- Create: `purp/apps/api/app/v1/errors.py`
- Create: `purp/apps/api/app/v1/redaction.py`
- Create: `purp/apps/api/app/v1/rate_limit.py`
- Create: `purp/apps/api/app/v1/idempotency.py`
- Create: `purp/apps/api/app/tests/test_v2_security_infrastructure.py`

**Interfaces:**
- Produces: `V1Error`, `ErrorCode`, `request_id(request)`, `redact_secrets(value)`, `RuntimeRateLimiter.hit()`, `claim_idempotency()`, and `complete_idempotency()`.
- Consumes: FastAPI request middleware and settings singleton.

- [ ] **Step 1: Write failing security-infrastructure tests**

```python
def test_redaction_covers_runtime_and_provider_secrets():
    text = "Authorization: Bearer abc purp_test_abcdefghijk_" + "x" * 43 + " OPENAI_API_KEY=sk-test"
    redacted = redact_secrets(text)
    assert "Bearer abc" not in redacted
    assert "purp_test_" not in redacted
    assert "sk-test" not in redacted


def test_v1_error_has_stable_bounded_envelope(client):
    response = client.get("/v1/runtime/context")
    assert response.status_code == 401
    assert set(response.json()) == {"code", "message", "request_id", "details"}
    assert response.headers["x-request-id"] == response.json()["request_id"]


def test_durable_idempotency_rejects_a_changed_payload(session):
    claim_idempotency(session, "wallet", "0xabc", "agents.create", "same-key", {"name": "one"})
    with pytest.raises(V1Error) as exc:
        claim_idempotency(session, "wallet", "0xabc", "agents.create", "same-key", {"name": "two"})
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
```

- [ ] **Step 2: Verify the tests fail before infrastructure exists**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_security_infrastructure.py -q`

Expected: FAIL on missing modules and legacy string-only HTTP errors.

- [ ] **Step 3: Implement the stable security interfaces**

```python
class ErrorCode(StrEnum):
    RUNTIME_AUTH_REQUIRED = "RUNTIME_AUTH_REQUIRED"
    INVALID_CREDENTIAL = "INVALID_CREDENTIAL"
    CREDENTIAL_REVOKED = "CREDENTIAL_REVOKED"
    CREDENTIAL_EXPIRED = "CREDENTIAL_EXPIRED"
    SCOPE_DENIED = "SCOPE_DENIED"
    ENVIRONMENT_DENIED = "ENVIRONMENT_DENIED"
    DEPLOYMENT_UNAVAILABLE = "DEPLOYMENT_UNAVAILABLE"
    UPGRADE_REQUIRED = "UPGRADE_REQUIRED"
    AGENT_VERSION_MISMATCH = "AGENT_VERSION_MISMATCH"
    RATE_LIMITED = "RATE_LIMITED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNSUPPORTED_MARKET = "UNSUPPORTED_MARKET"
    MARKET_UNAVAILABLE = "MARKET_UNAVAILABLE"
    MARKET_STALE = "MARKET_STALE"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    IDEMPOTENCY_REPLAY = "IDEMPOTENCY_REPLAY"
    READINESS_RESTRICTED = "READINESS_RESTRICTED"
    EXECUTION_DISABLED = "EXECUTION_DISABLED"


class V1Error(Exception):
    def __init__(self, status_code: int, code: ErrorCode, message: str, details: dict | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = redact_bounded_details(details or {})


@dataclass(frozen=True)
class IdempotencyClaim:
    record: IdempotencyRecord


def canonical_request_hash(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def claim_idempotency(
    session: Session,
    principal_type: str,
    principal_id: str,
    endpoint: str,
    key: str,
    payload: object,
) -> IdempotencyClaim:
    """Insert a processing claim or raise typed replay/conflict errors."""
    request_hash = canonical_request_hash(payload)
    existing = load_claim(session, principal_type, principal_id, endpoint, key)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "Idempotency key was used with another payload")
        if existing.status == "completed":
            raise V1Error(409, ErrorCode.IDEMPOTENCY_REPLAY, "Operation already completed", {
                "response_status": existing.response_status,
                "resource_type": existing.resource_type,
                "resource_id": existing.resource_id,
            })
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "Operation with this key is in progress")
    record = IdempotencyRecord(
        principal_type=principal_type, principal_id=principal_id, endpoint=endpoint,
        idempotency_key=key, request_hash=request_hash,
        expires_at=utcnow() + timedelta(hours=24),
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        return claim_idempotency(session, principal_type, principal_id, endpoint, key, payload)
    return IdempotencyClaim(record)


def complete_idempotency(
    session: Session,
    claim: IdempotencyClaim,
    response_status: int,
    resource_type: str,
    resource_id: str,
    response_body: dict,
) -> None:
    claim.record.status = "completed"
    claim.record.response_status = response_status
    claim.record.resource_type = resource_type
    claim.record.resource_id = resource_id
    claim.record.response_body = redact_bounded_details(response_body)
    claim.record.completed_at = utcnow()
    session.add(claim.record)
```

Add `redis>=5.0,<6`, request-ID middleware using `req_` plus 16 random bytes, Redis `INCR`/expiry windows, and an in-memory limiter that raises during startup when distributed mode is required.

Use exact defaults: heartbeat request interval 15s, projection persistence 30s, healthy sample 300s, degraded 45s, disconnected 120s, monitor 10s, credential last-used persistence 300s, decision payload 32 KiB, log batch 64 KiB/100 items, and market candle limit 500.

Expose these settings in `Settings` and `.env.example`; the pepper remains blank in the example so production validation, rather than a committed secret, supplies it:

```dotenv
PURP_AGENT_KEY_PEPPER=
PURP_AGENT_KEY_PEPPER_VERSION=1
PURP_AGENT_KEY_PREVIOUS_PEPPERS_JSON={}
PURP_RUNTIME_REDIS_URL=redis://localhost:6379/0
PURP_RUNTIME_REQUIRE_REDIS=false
PURP_RUNTIME_PROTOCOL_SUPPORTED=2.0
PURP_RUNTIME_PROTOCOL_DEPRECATED=1.0
PURP_RUNTIME_SDK_SUPPORTED=0.2.0
PURP_RUNTIME_HEARTBEAT_INTERVAL_SECONDS=15
PURP_RUNTIME_HEARTBEAT_PERSIST_SECONDS=30
PURP_RUNTIME_HEALTHY_SAMPLE_SECONDS=300
PURP_RUNTIME_DEGRADED_SECONDS=45
PURP_RUNTIME_DISCONNECTED_SECONDS=120
PURP_RUNTIME_MONITOR_SECONDS=10
PURP_RUNTIME_LAST_USED_PERSIST_SECONDS=300
PURP_RUNTIME_DECISION_MAX_BYTES=32768
PURP_RUNTIME_LOG_BATCH_MAX_BYTES=65536
PURP_RUNTIME_LOG_BATCH_MAX_ITEMS=100
PURP_RUNTIME_MARKET_CANDLE_LIMIT=500
PURP_READINESS_MARKET=BTC-PERP
PURP_READINESS_NOTIONAL=1
```

- [ ] **Step 4: Run focused tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_security_infrastructure.py -q`

Expected: PASS for request IDs, envelopes, canonical request hashing, replay/conflict handling, redaction, local limits, and required-Redis failure.

- [ ] **Step 5: Commit infrastructure**

```bash
git add .env.example apps/api/requirements.txt apps/api/app/config.py apps/api/app/main.py apps/api/app/v1/errors.py apps/api/app/v1/idempotency.py apps/api/app/v1/redaction.py apps/api/app/v1/rate_limit.py apps/api/app/tests/test_v2_security_infrastructure.py
git commit -m "feat(v2): add runtime security infrastructure"
```

### Task 3: Replace credential issuance with versioned peppered keys

**Files:**
- Create: `purp/apps/api/app/v1/credentials.py`
- Modify: `purp/apps/api/app/v1/services.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/routes.py`
- Create: `purp/apps/api/app/tests/test_v2_credentials.py`
- Modify: `purp/apps/api/app/tests/test_v1_services.py`
- Modify: `purp/apps/api/app/tests/test_v1_routes.py`

**Interfaces:**
- Produces: `parse_agent_key(raw) -> ParsedAgentKey`, `issue_credential`, `verify_credential_digest`, `rotate_credential`, `revoke_credential`, `list_credentials`.
- Consumes: `AgentApiKey`, `claim_idempotency`, `complete_idempotency`, `record_audit_event`, settings pepper registry.

- [ ] **Step 1: Write failing entropy, pepper, lifecycle, and metadata tests**

```python
def test_generated_key_has_fixed_unambiguous_components(settings):
    issued = generate_agent_key("paper", settings.pepper_registry)
    parsed = parse_agent_key(issued.plaintext)
    assert parsed.marker == "test"
    assert len(parsed.prefix) == 11
    assert len(parsed.secret) == 43
    assert issued.digest_algorithm == "HMAC_SHA256"
    assert issued.credential_schema_version == 2


def test_listing_never_returns_plaintext(client, owner_headers, created_key):
    response = client.get(f"/v1/agents/{created_key.agent_id}/keys", headers=owner_headers)
    assert response.status_code == 200
    assert "plaintext" not in response.text.lower()
    assert created_key.key_prefix in response.text


def test_forbidden_scope_is_rejected_before_key_generation(client, owner_headers, agent):
    response = client.post(
        f"/v1/agents/{agent.id}/keys",
        headers={**owner_headers, "Idempotency-Key": "forbidden-key-scope"},
        json={"deployment_id": agent.deployment_id, "scopes": ["withdraw"]},
    )
    assert response.status_code == 422
```

- [ ] **Step 2: Run credential tests and see legacy generation fail**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_credentials.py -q`

Expected: FAIL because Phase 1 uses an unpeppered variable-format SHA-256 key.

- [ ] **Step 3: Implement fixed encoding and HMAC verification**

```python
KEY_PATTERN = re.compile(r"^purp_(test|live)_([A-Za-z0-9_-]{11})_([A-Za-z0-9_-]{43})$")
LEGACY_KEY_PATTERN = re.compile(r"^(purp_[0-9a-f]{8})\.([A-Za-z0-9_-]{43})$")

CANONICAL_RUNTIME_SCOPES = frozenset({
    "market:read", "vault:read", "positions:read", "risk:read",
    "trade:propose", "decision:write", "logs:write",
    "credits:read", "credits:use", "heartbeat:write",
})
FORBIDDEN_RUNTIME_SCOPES = frozenset({
    "withdraw", "transfer", "vault:admin", "risk:increase",
    "key:create", "key:rotate", "fee:update", "owner:update",
})
LEGACY_SCOPE_MAPS = {
    1: {
        "runtime:read": frozenset({"market:read"}),
        "runtime:heartbeat": frozenset({"heartbeat:write"}),
        "runtime:intents:write": frozenset({"trade:propose"}),
        "runtime:events:write": frozenset({"logs:write"}),
    },
}


@dataclass(frozen=True)
class ParsedAgentKey:
    marker: str
    prefix: str
    secret: str


@dataclass(frozen=True)
class GeneratedKey:
    plaintext: str
    prefix: str
    digest: str
    pepper_version: int
    digest_algorithm: str
    credential_schema_version: int


@dataclass(frozen=True)
class PepperRegistry:
    current_version: int
    secrets: Mapping[int, bytes]

    @property
    def current_secret(self) -> bytes:
        return self.secrets[self.current_version]

    def secret_for(self, version: int | None) -> bytes:
        if version is None or version not in self.secrets:
            raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Credential pepper is unavailable")
        return self.secrets[version]


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def parse_agent_key(raw: str) -> ParsedAgentKey:
    match = KEY_PATTERN.fullmatch(raw)
    if match is None:
        raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Credential format is invalid")
    marker, prefix, secret = match.groups()
    return ParsedAgentKey(marker=marker, prefix=prefix, secret=secret)


def extract_candidate_prefix(raw: str) -> str:
    current = KEY_PATTERN.fullmatch(raw)
    if current is not None:
        return current.group(2)
    legacy = LEGACY_KEY_PATTERN.fullmatch(raw)
    if legacy is not None:
        return legacy.group(1)
    raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Credential format is invalid")


def generate_agent_key(environment: str, registry: PepperRegistry) -> GeneratedKey:
    marker = "live" if environment == "restricted_live" else "test"
    prefix = _base64url(secrets.token_bytes(8))
    secret = _base64url(secrets.token_bytes(32))
    plaintext = f"purp_{marker}_{prefix}_{secret}"
    digest = hmac.new(registry.current_secret, plaintext.encode(), hashlib.sha256).hexdigest()
    return GeneratedKey(plaintext, prefix, digest, registry.current_version, "HMAC_SHA256", 2)


def verify_credential_digest(raw: str, record: AgentApiKey, registry: PepperRegistry) -> bool:
    if record.digest_algorithm == "HMAC_SHA256":
        secret = registry.secret_for(record.pepper_version)
        candidate = hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
    elif record.digest_algorithm == "sha256_legacy":
        candidate = hashlib.sha256(raw.encode()).hexdigest()
    else:
        return False
    return hmac.compare_digest(candidate, record.key_hash)
```

Implement canonical `/keys` create/list/rotate/revoke, separate create versus metadata output schemas, immutable canonical scopes, rejection of all forbidden scopes, atomic old-key revocation/new-key creation, expiration, last-used metadata, replacement lineage, audit entries without secrets, and deprecated `/api-keys` adapters that emit narrowing deprecation metadata. Creation and rotation claim durable idempotency before producing a credential and store only response metadata, never the plaintext, in the replay record; a same-key replay therefore returns `IDEMPOTENCY_REPLAY` and instructs the owner to use the already issued key or rotate again.

```python
class AgentApiKeyCreateRequest(BaseModel):
    deployment_id: int
    scopes: list[str] = Field(min_length=1, max_length=10)
    expires_at: datetime | None = None


class AgentApiKeyMetadataOut(BaseModel):
    id: int
    agent_id: int
    deployment_id: int
    key_prefix: str
    scopes: list[str]
    environment: str
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    replacement_key_id: int | None
    replaced_key_id: int | None


class AgentApiKeyCreatedOut(AgentApiKeyMetadataOut):
    plaintext: str = Field(description="Show-once credential; never persisted or replayed")
```

The canonical request never accepts an authoritative environment, agent ID, or version ID: it loads the owner-scoped deployment, derives its agent/environment/active immutable version, normalizes and freezes the requested canonical scopes, and rejects a deployment that is archived or terminal. Deprecated adapter payloads may still contain the Phase 1 environment field, but it must equal the server-derived deployment environment and cannot widen the translated legacy scopes.

- [ ] **Step 4: Run credential and Phase 1 compatibility tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_credentials.py app/tests/test_v1_services.py app/tests/test_v1_routes.py -q`

Expected: PASS; rotation invalidates the old key, and replay never redisplays plaintext.

- [ ] **Step 5: Commit credentials**

```bash
git add apps/api/app/v1/credentials.py apps/api/app/v1/services.py apps/api/app/v1/schemas.py apps/api/app/v1/routes.py apps/api/app/tests/test_v2_credentials.py apps/api/app/tests/test_v1_services.py apps/api/app/tests/test_v1_routes.py
git commit -m "feat(v2): secure runtime credential lifecycle"
```

### Task 4: Make agent creation transactional and complete the owner lifecycle API

**Files:**
- Create: `purp/apps/api/app/v1/lifecycle.py`
- Modify: `purp/apps/api/app/v1/domain.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/routes.py`
- Create: `purp/apps/api/app/tests/test_v2_lifecycle.py`

**Interfaces:**
- Produces: `create_agent_aggregate(session, principal, request, idempotency_key) -> AgentAggregateOut`; owner read/list/create/pause/resume operations.
- Consumes: Phase 1 user, agent, version, vault, risk-limit, deployment models, `claim_idempotency`, `complete_idempotency`, and platform maxima settings.

- [ ] **Step 1: Write failing aggregate rollback and authorization tests**

```python
def test_aggregate_creation_rolls_back_every_row_on_invalid_risk(client, auth_headers, session):
    payload = aggregate_payload(max_leverage="999")
    response = client.post("/v1/agents", json=payload, headers={**auth_headers, "Idempotency-Key": "aggregate-risk-fail"})
    assert response.status_code == 422
    assert session.exec(select(StrategyAgent)).all() == []
    assert session.exec(select(AgentVersion)).all() == []
    assert session.exec(select(Vault)).all() == []
    assert session.exec(select(AgentDeployment)).all() == []


def test_other_owner_cannot_patch_agent(client, other_headers, agent):
    response = client.patch(
        f"/v1/agents/{agent.id}", json={"name": "stolen"},
        headers={**other_headers, "Idempotency-Key": "other-owner-edit"},
    )
    assert response.status_code == 404
```

- [ ] **Step 2: Run lifecycle tests and confirm partial Phase 1 behavior fails**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_lifecycle.py -q`

Expected: FAIL because `POST /v1/agents` returns only an agent and does not create the aggregate.

- [ ] **Step 3: Implement aggregate request/output and lifecycle service**

```python
class AgentAggregateCreateRequest(BaseModel):
    identity: AgentIdentityCreate
    version: InitialAgentVersionCreate
    vault: PaperVaultCreate
    risk_limits: VaultRiskLimitsRequest
    deployment: DraftDeploymentCreate


class AgentAggregateOut(BaseModel):
    agent: AgentOut
    version: AgentVersionOut
    vault: VaultOut
    risk_limits: VaultRiskLimitsOut
    deployment: DeploymentOut


def create_agent_aggregate(session: Session, principal: Principal, request: AgentAggregateCreateRequest, idempotency_key: str) -> AgentAggregate:
    claim = claim_idempotency(
        session, "wallet", principal.address, "agents.create", idempotency_key,
        request.model_dump(mode="json"),
    )
    validate_identity_and_platform_limits(session, request)
    user = get_or_create_user(session, principal.address)
    agent = build_agent(user, request.identity)
    session.add(agent)
    session.flush()
    version = build_initial_version(agent, user, request.version)
    vault = build_paper_vault(agent, request.vault)
    session.add_all([version, vault])
    session.flush()
    limits = build_risk_limits(vault, request.risk_limits)
    deployment = build_draft_deployment(agent, version, request.deployment)
    session.add_all([limits, deployment])
    append_aggregate_audits(session, principal.address, idempotency_key, agent, version, vault, limits, deployment)
    complete_idempotency(
        session, claim, 201, "agent", str(agent.id),
        {"agent_id": agent.id, "deployment_id": deployment.id},
    )
    session.commit()
    return AgentAggregate(agent, version, vault, limits, deployment)
```

Add these exact lifecycle endpoints, retaining established route conventions for principal loading and 404-on-foreign-owner behavior:

```text
POST  /v1/agents
GET   /v1/agents/{agent_id}
PATCH /v1/agents/{agent_id}
GET   /v1/agents/{agent_id}/versions
POST  /v1/agents/{agent_id}/versions
POST  /v1/agents/{agent_id}/versions/{version_id}/activate
GET   /v1/agents/{agent_id}/deployments
POST  /v1/agents/{agent_id}/deployments
POST  /v1/agents/{agent_id}/pause
POST  /v1/agents/{agent_id}/resume
```

The create/version/deployment/activation/pause/resume mutations require durable idempotency. Extend transitions so a valid first heartbeat may move `pending -> running`; owner pause accepts `running|degraded|disconnected -> paused`; owner resume moves `paused -> starting`. Public reads return only published public agents, owner/admin reads follow the existing principal helpers, and activated version payloads are immutable.

- [ ] **Step 4: Run lifecycle tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_lifecycle.py app/tests/test_v1_domain.py app/tests/test_v1_routes.py -q`

Expected: PASS for transactional creation, idempotency, public reads, ownership, immutable activation, deployment creation, pause, and resume.

- [ ] **Step 5: Commit lifecycle**

```bash
git add apps/api/app/v1/lifecycle.py apps/api/app/v1/domain.py apps/api/app/v1/schemas.py apps/api/app/v1/routes.py apps/api/app/tests/test_v2_lifecycle.py
git commit -m "feat(v2): create complete agent aggregates"
```

### Task 5: Implement runtime authentication and compatibility enforcement

**Files:**
- Create: `purp/apps/api/app/v1/runtime_auth.py`
- Create: `purp/apps/api/app/v1/compatibility.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/runtime_routes.py`
- Create: `purp/apps/api/app/tests/test_v2_runtime_auth.py`

**Interfaces:**
- Produces: `RuntimePrincipal`, `require_runtime_scope(scope)`, `CompatibilityStatus`, `evaluate_compatibility()`.
- Consumes: credential verification, rate limiter, server-side deployment/version records, required version headers.

- [ ] **Step 1: Write failing auth-boundary and compatibility tests**

```python
def test_wallet_token_is_rejected_on_runtime_route(client, wallet_token):
    response = client.get("/v1/runtime/context", headers=runtime_headers(wallet_token))
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_CREDENTIAL"


def test_agent_version_claim_cannot_change_attribution(client, runtime_key):
    headers = runtime_headers(runtime_key, agent_version="2")
    response = client.get("/v1/runtime/context", headers=headers)
    assert response.status_code == 409
    assert response.json()["code"] == "AGENT_VERSION_MISMATCH"
    assert response.json()["details"] == {"reported_agent_version": 2, "expected_agent_version": 1}
```

- [ ] **Step 2: Run runtime-auth tests and confirm the missing dependency**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_auth.py -q`

Expected: FAIL because runtime routes are public capability-only routes.

- [ ] **Step 3: Implement principal derivation and version checks**

```python
@dataclass(frozen=True)
class RuntimePrincipal:
    credential_id: int
    key_prefix: str
    agent_id: int
    deployment_id: int
    environment: str
    scopes: frozenset[str]
    agent_version_id: int
    agent_version_number: int
    protocol_version: str
    sdk_version: str
    runtime_version: str


class CompatibilityStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    DEPRECATED = "DEPRECATED"
    UPGRADE_REQUIRED = "UPGRADE_REQUIRED"


def evaluate_compatibility(protocol: str, sdk: str) -> CompatibilityStatus:
    if protocol == "2.0" and sdk == "0.2.0":
        return CompatibilityStatus.SUPPORTED
    if protocol == "1.0":
        return CompatibilityStatus.DEPRECATED
    return CompatibilityStatus.UPGRADE_REQUIRED
```

Define the compatibility state and authenticated capabilities response explicitly:

```python
class RuntimeCapabilitiesOut(BaseModel):
    protocol_version: str
    minimum_protocol_version: str
    sdk_version: str
    recommended_sdk_version: str
    paper_only: bool
    compatibility: CompatibilityStatus
    environment: str
    allowed_scopes: list[str]
    forbidden_scopes: list[str]
    effective_scopes: list[str]
    execution_enabled: bool
    readiness_live_intents_enabled: bool


@router.get("/capabilities", response_model=RuntimeCapabilitiesOut)
def runtime_capabilities(principal: RuntimePrincipal = Depends(require_runtime_principal)):
    return RuntimeCapabilitiesOut(
        protocol_version="2.0",
        minimum_protocol_version="2.0",
        sdk_version="0.2.0",
        recommended_sdk_version="0.2.0",
        paper_only=True,
        compatibility=evaluate_compatibility(principal.protocol_version, principal.sdk_version),
        environment=principal.environment,
        allowed_scopes=sorted(CANONICAL_RUNTIME_SCOPES),
        forbidden_scopes=sorted(FORBIDDEN_RUNTIME_SCOPES),
        effective_scopes=sorted(principal.scopes),
        execution_enabled=False,
        readiness_live_intents_enabled=False,
    )
```

Parse new credentials only with the fixed v2 syntax. Through `0.2.x`, accept the exact Phase 1 locator syntax solely to extract its stored prefix, query one candidate, and let stored `digest_algorithm`, `credential_schema_version`, and `legacy_scope_version` choose digest verification and narrowing scope translation—never key length or digest shape. Then verify revocation/expiration/environment/deployment, compare the version header to the server version, enforce exact effective scope, persist `last_used_at` no more than every 300 seconds, and apply credential-keyed hot limits. Reject absent version headers before the handler; return HTTP 426 for `UPGRADE_REQUIRED`, compatibility metadata for `DEPRECATED`, and never use a claim to populate the principal's stored IDs or environment.

- [ ] **Step 4: Run authentication, authorization, expiration, and rate tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_auth.py app/tests/test_v2_credentials.py -q`

Expected: PASS for absolute principal separation, stable errors, compatibility states, scope denial, and throttled last-used writes.

- [ ] **Step 5: Commit runtime authentication**

```bash
git add apps/api/app/v1/runtime_auth.py apps/api/app/v1/compatibility.py apps/api/app/v1/schemas.py apps/api/app/v1/runtime_routes.py apps/api/app/tests/test_v2_runtime_auth.py
git commit -m "feat(v2): authenticate scoped custom runtimes"
```

### Task 6: Add bounded runtime context and cached normalized market reads

**Files:**
- Create: `purp/apps/api/app/v1/runtime_context.py`
- Create: `purp/apps/api/app/v1/runtime_market_data.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/runtime_routes.py`
- Create: `purp/apps/api/app/tests/test_v2_runtime_reads.py`

**Interfaces:**
- Produces: `build_runtime_context(session, principal)`, `read_runtime_market_data(session, principal, query)`.
- Consumes: existing `queries.get_rows`, market snapshots/orderbooks, V1 vault/risk/position/NAV models.

- [ ] **Step 1: Write failing context, query-bound, stale, and unavailable tests**

```python
def test_context_omits_owner_and_uses_bounded_queries(client, runtime_headers, query_counter):
    response = client.get("/v1/runtime/context", headers=runtime_headers)
    assert response.status_code == 200
    assert "owner" not in response.text.lower()
    assert response.json()["base_asset"] == "USDC"
    assert query_counter.count <= 8


def test_stale_market_is_explicit(client, runtime_headers, stale_market):
    response = client.get("/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=20", headers=runtime_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "MARKET_STALE"
```

- [ ] **Step 2: Run runtime-read tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_reads.py -q`

Expected: FAIL because context and runtime market-data endpoints do not exist.

- [ ] **Step 3: Implement bounded projections and freshness**

```python
class RuntimeMarketDataOut(BaseModel):
    market: str
    timeframe: str
    candles: list[RuntimeCandle]
    mark_price: str | None
    bid: str | None
    ask: str | None
    spread_bps: str | None
    recent_volume: str | None
    funding_rate: str | None
    open_interest: str | None
    price_change_pct: str | None
    timestamp: datetime
    source: str
    freshness_seconds: int
    freshness: Literal["fresh", "aging", "stale"]


class RuntimeCandle(BaseModel):
    timestamp: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str


class RuntimeContextOut(BaseModel):
    agent_id: int
    agent_name: str
    agent_version_id: int
    agent_version_number: int
    deployment_id: int
    deployment_mode: str
    deployment_status: str
    vault_id: int
    base_asset: Literal["USDC"]
    simulated_cash: str
    nav: str
    positions: list[RuntimePositionOut]
    risk_limits: RuntimeRiskLimitsOut
    allowed_markets: list[str]
    allowed_order_types: list[str]
    compatibility: CompatibilityStatus
    feature_flags: dict[str, bool]
    close_only: bool
    must_stop: bool
    server_time: datetime
```

Resolve allowed markets before reading, use `get_rows(session)` for shared latest data, query candles in one bounded query per requested market with at most 500 rows, serialize decimals as strings, and expose `GET /context`, `/market-data`, `/positions`, and `/risk-limits` with exact scopes.

- [ ] **Step 4: Run runtime-read tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_reads.py -q`

Expected: PASS for allowed markets, unsupported/unavailable/stale errors, shared-cache reuse, freshness, decimal strings, and query bounds.

- [ ] **Step 5: Commit runtime reads**

```bash
git add apps/api/app/v1/runtime_context.py apps/api/app/v1/runtime_market_data.py apps/api/app/v1/schemas.py apps/api/app/v1/runtime_routes.py apps/api/app/tests/test_v2_runtime_reads.py
git commit -m "feat(v2): expose runtime context and market data"
```

### Task 7: Implement throttled heartbeat and exactly-once health transitions

**Files:**
- Create: `purp/apps/api/app/v1/heartbeat.py`
- Create: `purp/apps/api/app/jobs/runtime_health.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/runtime_routes.py`
- Modify: `purp/apps/api/app/main.py`
- Create: `purp/apps/api/app/tests/test_v2_heartbeat.py`

**Interfaces:**
- Produces: `accept_heartbeat`, `transition_stale_deployments_once`, `runtime_health_loop`.
- Consumes: runtime principal, database server time, deployment `state_version`, settings thresholds.

**Restoration graph:**

| Current state | Valid heartbeat result |
| --- | --- |
| `pending` | `running` (first authenticated connection) |
| `starting` | `running` |
| `running` | `running` |
| `degraded` | `running` |
| `disconnected` | `running` |
| `paused` | remains `paused`, `close_only=true` |
| `stopping` | remains `stopping`, `must_stop=true` |
| `stopped` | reject with `DEPLOYMENT_UNAVAILABLE`; active keys are revoked |
| `killed` | reject with `DEPLOYMENT_UNAVAILABLE`; active keys are revoked |
| `failed` | reject with `DEPLOYMENT_UNAVAILABLE` |

Owner resume performs `paused -> starting`; only the next valid heartbeat produces `running`. The monitor performs only `running -> degraded` and `degraded -> disconnected`.

- [ ] **Step 1: Write failing heartbeat throttling and duplicate-transition tests**

```python
def test_degraded_heartbeat_restores_running(client, degraded_deployment, runtime_headers):
    response = client.post("/v1/runtime/heartbeat", headers=runtime_headers, json=heartbeat_payload(sequence=9))
    assert response.status_code == 200
    assert response.json()["deployment_state"] == "running"


def test_two_monitors_emit_one_transition(session, stale_running_deployment):
    first = transition_stale_deployments_once(session)
    second = transition_stale_deployments_once(session)
    assert first == 1
    assert second == 0
    events = session.exec(select(RuntimeEvent).where(RuntimeEvent.event_type == "deployment.degraded")).all()
    assert len(events) == 1
```

- [ ] **Step 2: Run heartbeat tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_heartbeat.py -q`

Expected: FAIL because heartbeat and monitor services do not exist.

- [ ] **Step 3: Implement guarded database-time transitions**

```python
RESTORE_ON_HEARTBEAT = {"pending", "starting", "degraded", "disconnected"}


class HeartbeatRequest(BaseModel):
    runtime_boot_id: str = Field(min_length=16, max_length=128)
    sequence: int = Field(ge=0)
    runtime_status: Literal["starting", "healthy", "degraded", "stopping"]
    runtime_language: str = Field(min_length=1, max_length=40)
    strategy_status: str = Field(default="", max_length=80)
    uptime_seconds: int = Field(ge=0)
    metadata: dict = Field(default_factory=dict)


class HeartbeatOut(BaseModel):
    next_heartbeat_seconds: int
    server_time: datetime
    deployment_state: str
    state_version: int
    close_only: bool
    must_stop: bool


def accept_heartbeat(session: Session, principal: RuntimePrincipal, request: HeartbeatRequest) -> HeartbeatOut:
    deployment = lock_deployment(session, principal.deployment_id)
    validate_boot_sequence(deployment, request.runtime_boot_id, request.sequence)
    now = database_now(session)
    target = "running" if deployment.status in RESTORE_ON_HEARTBEAT else deployment.status
    transition_if_changed(session, deployment, target, now)
    persist_projection_if_due(session, deployment, request, now)
    sample_healthy_if_due(session, deployment, principal, now)
    session.commit()
    return heartbeat_response(deployment, now)
```

Use conditional `UPDATE ... WHERE status=:expected AND state_version=:version RETURNING` on PostgreSQL and transactionally equivalent SQLite logic. Transition events include returned state version and a unique deployment/event/state constraint.

- [ ] **Step 4: Run heartbeat and lifecycle tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_heartbeat.py app/tests/test_v2_lifecycle.py -q`

Expected: PASS for the complete graph, database time, sequence handling, write throttling, state versions, and duplicate-safe monitors.

- [ ] **Step 5: Commit heartbeat health**

```bash
git add apps/api/app/v1/heartbeat.py apps/api/app/jobs/runtime_health.py apps/api/app/v1/schemas.py apps/api/app/v1/runtime_routes.py apps/api/app/main.py apps/api/app/tests/test_v2_heartbeat.py
git commit -m "feat(v2): monitor runtime heartbeat health"
```

### Task 8: Add decisions, redacted log batches, and structural trade intents

**Files:**
- Modify: `purp/apps/api/app/v1/idempotency.py`
- Create: `purp/apps/api/app/v1/runtime_telemetry.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/runtime_routes.py`
- Create: `purp/apps/api/app/tests/test_v2_runtime_writes.py`

**Interfaces:**
- Produces: `claim_idempotency`, `complete_idempotency`, `write_decision`, `write_log_batch`, `submit_structural_intent`.
- Consumes: V1 errors/redaction, runtime principal, V1 decision/event/intent models.

- [ ] **Step 1: Write failing payload, redaction, and duplicate-intent tests**

```python
def test_log_batch_redacts_key_before_storage(client, runtime_headers, session):
    secret = "purp_test_abcdefghijk_" + "z" * 43
    response = client.post(
        "/v1/runtime/logs", headers={**runtime_headers, "Idempotency-Key": "log-batch-0001"},
        json={"batch_id": "boot-1-batch-1", "logs": [{"level": "info", "message": secret, "metadata": {}}]},
    )
    assert response.status_code == 201
    assert secret not in json.dumps(session.exec(select(RuntimeEvent)).one().payload)


def test_duplicate_intent_creates_one_record(client, runtime_headers, session):
    headers = {**runtime_headers, "Idempotency-Key": "intent-duplicate-1"}
    assert client.post("/v1/runtime/trade-intents", headers=headers, json=intent_payload()).status_code == 201
    replay = client.post("/v1/runtime/trade-intents", headers=headers, json=intent_payload())
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert len(session.exec(select(TradeIntent)).all()) == 1
    assert session.exec(select(RiskDecision)).all() == []
    assert session.exec(select(Order)).all() == []
    assert session.exec(select(Fill)).all() == []
```

- [ ] **Step 2: Run runtime-write tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_writes.py -q`

Expected: FAIL because endpoints and durable idempotency service are missing.

- [ ] **Step 3: Implement bounded writes and structural-only intents**

```python
def submit_structural_intent(session: Session, principal: RuntimePrincipal, request: TradeIntentRequest, key: str) -> TradeIntentAcceptedOut:
    claim = claim_idempotency(session, "runtime", str(principal.credential_id), "runtime.trade-intents", key, request.model_dump(mode="json"))
    validate_paper_deployment(principal)
    market = require_allowed_fresh_market(session, principal, request.market)
    intent = TradeIntent(
        agent_id=principal.agent_id,
        agent_version_id=principal.agent_version_id,
        deployment_id=principal.deployment_id,
        vault_id=market.vault_id,
        client_intent_id=request.client_intent_id,
        idempotency_key=key,
        market=request.market,
        side=request.side,
        requested_notional=Decimal(request.requested_notional) if request.requested_notional else None,
        readiness_run_id=request.readiness_run_id,
        is_readiness_test=request.readiness_run_id is not None,
        status="received",
        metadata_={**request.metadata, "phase": "readiness" if request.readiness_run_id else "runtime", "execution_enabled": False},
    )
    session.add(intent)
    session.flush()
    complete_idempotency(session, claim, 201, "trade_intent", str(intent.id), {"execution_enabled": False})
    session.commit()
    return TradeIntentAcceptedOut(id=intent.id, status=intent.status, execution_enabled=False)
```

`write_decision` claims durable idempotency before inserting its row. Logs use `(credential_id, log_batch_id)` uniqueness and return an explicit replay response without creating a durable request-replay row. Store one `RuntimeEvent` per log batch, validate supported levels and sizes before persistence, redact on ingress and error emission, and never auto-retry writes. Every V1 public/performance query that can see `TradeIntent` must include `TradeIntent.is_readiness_test.is_(False)`; readiness cleanup deterministically marks the run's structural intents `cancelled`, retaining their server-evidence references while keeping them excluded from public performance.

- [ ] **Step 4: Run write tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_runtime_writes.py -q`

Expected: PASS for decision confidence/linkage, size limits, batch uniqueness, redaction, market rejection, idempotency replay/conflict, and execution-disabled responses.

- [ ] **Step 5: Commit runtime writes**

```bash
git add apps/api/app/v1/idempotency.py apps/api/app/v1/runtime_telemetry.py apps/api/app/v1/schemas.py apps/api/app/v1/runtime_routes.py apps/api/app/tests/test_v2_runtime_writes.py
git commit -m "feat(v2): accept runtime telemetry and structural intents"
```

### Task 9: Add server-attested readiness and the V1 SSE adapter

**Files:**
- Create: `purp/apps/api/app/v1/readiness.py`
- Create: `purp/apps/api/app/v1/sse.py`
- Modify: `purp/apps/api/app/v1/schemas.py`
- Modify: `purp/apps/api/app/v1/routes.py`
- Modify: `purp/apps/api/app/v1/runtime_routes.py`
- Refactor: `purp/apps/api/app/api/routes_launchpad.py`
- Create: `purp/apps/api/app/tests/test_v2_readiness.py`
- Create: `purp/apps/api/app/tests/test_v2_sse.py`

**Interfaces:**
- Produces: `start_readiness_run`, `attest_readiness_result`, `finalize_readiness_run`, `readiness_validity`, V1 ticket/event endpoints.
- Consumes: real endpoint resource/error references and the existing `StreamTicket` hashing/one-time-spend convention.

- [ ] **Step 1: Write failing immutable evidence and stale-validity tests**

```python
def test_cli_cannot_submit_a_passing_result(client, runtime_headers):
    response = client.post("/v1/runtime/readiness-runs", headers={**runtime_headers, "Idempotency-Key": "readiness-run-1"}, json={})
    run_id = response.json()["id"]
    forged = client.post(f"/v1/runtime/readiness-runs/{run_id}/results", headers=runtime_headers, json={"test_name": "heartbeat", "status": "passed"})
    assert forged.status_code == 404


def test_passed_history_becomes_stale_without_mutation(session, passed_run, risk_limits):
    original_completed = passed_run.completed_at
    risk_limits.updated_at = utcnow()
    session.add(risk_limits)
    session.commit()
    assert readiness_validity(session, passed_run).state == "STALE"
    assert passed_run.status == "passed"
    assert passed_run.completed_at == original_completed
```

- [ ] **Step 2: Run readiness and SSE tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_readiness.py app/tests/test_v2_sse.py -q`

Expected: FAIL because no run/evidence or V1 stream API exists.

- [ ] **Step 3: Implement server-only attestation and validity fingerprinting**

```python
REQUIRED_READINESS_TESTS = (
    "authentication", "heartbeat", "context", "market_data", "risk_limits",
    "decision_write", "log_write", "intent_schema", "invalid_market", "duplicate_idempotency",
)


class ReadinessResultOut(BaseModel):
    test_name: str
    status: Literal["passed", "failed"]
    request_id: str
    referenced_resource_type: str
    referenced_resource_id: str
    failure_code: str
    diagnostic_details: dict
    completed_at: datetime


class ReadinessRunOut(BaseModel):
    id: int
    historical_status: Literal["running", "passed", "failed"]
    current_validity: Literal["CURRENT", "STALE"]
    validity_reasons: list[str]
    results: list[ReadinessResultOut]
    started_at: datetime
    completed_at: datetime | None


def readiness_fingerprint(
    deployment: AgentDeployment,
    version: AgentVersion,
    key: AgentApiKey,
    limits: VaultRiskLimits,
    protocol_policy_version: str,
    sdk_policy_version: str,
) -> str:
    value = {
        "deployment_id": deployment.id,
        "agent_version_id": version.id,
        "credential_id": key.id,
        "risk_updated_at": limits.updated_at.isoformat(),
        "allowed_markets": sorted(limits.allowed_markets),
        "protocol_policy_version": protocol_policy_version,
        "sdk_policy_version": sdk_policy_version,
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
```

Starting and finalizing a run each claim durable idempotency. Each real runtime endpoint calls `attest_readiness_result` only when a valid `X-Purp-Readiness-Run` header belongs to the principal. Expected invalid-market and idempotency-replay errors attest their named negative tests. Finalization checks all immutable results and computes pass/fail. Owner APIs return historical runs plus separately derived `CURRENT|STALE`; current validity recomputes the fingerprint with the current protocol and SDK policy versions so SDK deprecation or withdrawal cannot leave an old run current.

Expose these owner/readiness routes and do not expose a result-write route:

```text
POST /v1/runtime/readiness-runs
POST /v1/runtime/readiness-runs/{run_id}/finalize
GET  /v1/agents/{agent_id}/readiness-runs
GET  /v1/agents/{agent_id}/readiness-runs/{run_id}
POST /v1/agents/{agent_id}/stream-ticket
GET  /v1/agents/{agent_id}/events?ticket=<single-use-ticket>
```

Extract ticket mint/consume helpers from launchpad without changing legacy routes; the V1 event stream carries deployment/runtime/readiness events and consumes its ticket atomically.

- [ ] **Step 4: Run readiness, SSE, and legacy ticket tests**

Run: `cd purp/apps/api && python -m pytest app/tests/test_v2_readiness.py app/tests/test_v2_sse.py app/tests/test_routes_launchpad.py -q`

Expected: PASS for immutable evidence, actual resource references, paper-only restrictions, staleness triggers, single-use tickets, and legacy compatibility.

- [ ] **Step 5: Commit readiness and SSE**

```bash
git add apps/api/app/v1/readiness.py apps/api/app/v1/sse.py apps/api/app/v1/schemas.py apps/api/app/v1/routes.py apps/api/app/v1/runtime_routes.py apps/api/app/api/routes_launchpad.py apps/api/app/tests/test_v2_readiness.py apps/api/app/tests/test_v2_sse.py
git commit -m "feat(v2): attest runtime readiness evidence"
```

### Task 10: Freeze the Phase 2 backend contract and documentation

**Files:**
- Modify: `purp/apps/api/app/main.py`
- Modify: `purp/apps/api/app/tests/test_openapi_contract.py`
- Modify: `purp/docs/v1/api-contract.md`
- Modify: `purp/docs/v1/database.md`
- Modify: `purp/docs/v1/domain-model.md`
- Create: `purp/docs/v1/runtime-protocol.md`
- Modify: `purp/README.md`
- Regenerate: `purp/openapi/openapi.json`

**Interfaces:**
- Produces: deterministic OpenAPI containing all Phase 2 schemas, tags, headers, error envelopes, and deprecations.
- Consumes: completed backend route/schema surface from Tasks 1–9.

- [ ] **Step 1: Extend the OpenAPI contract test before regeneration**

```python
def test_phase2_runtime_contract_is_complete(tmp_path):
    document = export_document(tmp_path)
    paths = document["paths"]
    for path in {
        "/v1/runtime/capabilities", "/v1/runtime/context", "/v1/runtime/heartbeat",
        "/v1/runtime/market-data", "/v1/runtime/positions", "/v1/runtime/risk-limits",
        "/v1/runtime/decisions", "/v1/runtime/logs", "/v1/runtime/trade-intents",
        "/v1/runtime/readiness-runs", "/v1/runtime/readiness-runs/{run_id}/finalize",
        "/v1/agents", "/v1/agents/{agent_id}", "/v1/agents/{agent_id}/versions",
        "/v1/agents/{agent_id}/versions/{version_id}/activate",
        "/v1/agents/{agent_id}/deployments", "/v1/agents/{agent_id}/pause",
        "/v1/agents/{agent_id}/resume", "/v1/agents/{agent_id}/keys",
        "/v1/agents/{agent_id}/keys/{key_id}/rotate",
        "/v1/agents/{agent_id}/keys/{key_id}/revoke",
        "/v1/agents/{agent_id}/readiness-runs",
        "/v1/agents/{agent_id}/readiness-runs/{run_id}",
        "/v1/agents/{agent_id}/stream-ticket", "/v1/agents/{agent_id}/events",
    }:
        assert path in paths
    assert set(document["components"]["schemas"]["ErrorEnvelope"]["required"]) == {
        "code", "message", "request_id", "details",
    }
```

- [ ] **Step 2: Verify checked-in OpenAPI is stale**

Run: `cd purp && python scripts/export_openapi.py --check`

Expected: exit 1 with OpenAPI drift.

- [ ] **Step 3: Update descriptions/docs and regenerate**

Update FastAPI description to Phase 2 paper-only runtime connectivity, mark `/api-keys` deprecated, document exact key/header/error/readiness behavior, and correct the Phase 1 revision identifier to `4352f7392ef0`. The runtime protocol document must contain these normative blocks before regeneration:

```markdown
## Version headers

Every runtime request sends `X-Purp-Protocol-Version: 2.0`,
`X-Purp-SDK-Version: 0.2.0`, `X-Purp-Runtime-Version`, and
`X-Purp-Agent-Version`. They are diagnostic claims; stored credential bindings
are authoritative.

## Execution boundary

Phase 2 trade intents are paper-only structural records. They never create risk
decisions, orders, fills, positions, or public performance.
```

Regenerate with:

```bash
cd purp
python scripts/export_openapi.py
```

- [ ] **Step 4: Run backend release checkpoint**

Run: `cd purp && python scripts/export_openapi.py --check`

Run: `cd purp/apps/api && python -m alembic check && python -m pytest -q`

Expected: OpenAPI current, no migration operations detected, and all backend tests pass.

- [ ] **Step 5: Commit the backend contract**

```bash
git add apps/api/app/main.py apps/api/app/tests/test_openapi_contract.py docs/v1 README.md openapi/openapi.json
git commit -m "docs(v2): publish the runtime protocol contract"
```

### Task 11: Scaffold the `0.2.0` workspace and generate `@purp/protocol`

**Files:**
- Create: `purp-agent-kit/package.json`
- Create: `purp-agent-kit/package-lock.json`
- Create: `purp-agent-kit/tsconfig.base.json`
- Create: `purp-agent-kit/vitest.config.ts`
- Create: `purp-agent-kit/scripts/generate-protocol.mjs`
- Create: `purp-agent-kit/packages/protocol/package.json`
- Create: `purp-agent-kit/packages/protocol/tsconfig.json`
- Create: `purp-agent-kit/packages/protocol/tsup.config.ts`
- Create: `purp-agent-kit/packages/protocol/src/generated/types.ts`
- Create: `purp-agent-kit/packages/protocol/src/generated/schemas.ts`
- Create: `purp-agent-kit/packages/protocol/src/errors.ts`
- Create: `purp-agent-kit/packages/protocol/src/compatibility.ts`
- Create: `purp-agent-kit/packages/protocol/src/headers.ts`
- Create: `purp-agent-kit/packages/protocol/src/index.ts`
- Create: `purp-agent-kit/packages/protocol/test/contract.test.ts`
- Create: `purp-agent-kit/apps/desktop/README.md`

**Interfaces:**
- Produces: `@purp/protocol@0.2.0`, `RuntimeHeaders`, `ErrorCode`, generated `paths/components`, compatibility constants.
- Consumes: `purp/openapi/openapi.json` from Task 10.

- [ ] **Step 1: Write the failing protocol contract test**

```typescript
import { describe, expect, it } from "vitest";
import { CURRENT_PROTOCOL_VERSION, ERROR_CODES, RUNTIME_HEADERS } from "../src/index.js";

describe("protocol contract", () => {
  it("matches backend compatibility and header constants", () => {
    expect(CURRENT_PROTOCOL_VERSION).toBe("2.0");
    expect(RUNTIME_HEADERS.agentVersion).toBe("X-Purp-Agent-Version");
    expect(ERROR_CODES).toContain("UPGRADE_REQUIRED");
    expect(ERROR_CODES).toContain("AGENT_VERSION_MISMATCH");
  });
});
```

- [ ] **Step 2: Run the missing-workspace test**

Run: `cd purp-agent-kit && npm test -- --run packages/protocol/test/contract.test.ts`

Expected: FAIL because the workspace and package do not exist.

- [ ] **Step 3: Scaffold and generate protocol files**

Use this root workspace contract, with the concrete compatible dev-tool versions shown here and no root runtime dependencies:

```json
{
  "name": "purp-agent-kit",
  "version": "0.2.0",
  "private": true,
  "engines": { "node": ">=20" },
  "workspaces": ["packages/*", "examples/*", "apps/*"],
  "scripts": {
    "protocol:generate": "node scripts/generate-protocol.mjs",
    "protocol:check": "node scripts/generate-protocol.mjs --check",
    "build": "npm run build --workspaces --if-present",
    "test": "vitest run"
  },
  "devDependencies": {
    "@types/node": "20.14.10",
    "openapi-typescript": "7.13.0",
    "tsup": "8.2.3",
    "typescript": "5.5.3",
    "vitest": "2.0.5"
  }
}
```

The protocol package is also dual-module so the CommonJS SDK never crosses an ESM-only dependency boundary:

```json
{
  "name": "@purp/protocol",
  "version": "0.2.0",
  "type": "module",
  "files": ["dist"],
  "main": "./dist/index.cjs",
  "module": "./dist/index.js",
  "types": "./dist/index.d.ts",
  "exports": {
    ".": {
      "types": "./dist/index.d.ts",
      "import": "./dist/index.js",
      "require": "./dist/index.cjs"
    }
  },
  "scripts": { "build": "tsup" },
  "engines": { "node": ">=20" }
}
```

`generate-protocol.mjs` must copy generated OpenAPI types to `src/generated/types.ts`, write a do-not-edit `schemas.ts` from `components.schemas`, and fail `--check` when bytes differ. Curated constants export:

```typescript
export const CURRENT_PROTOCOL_VERSION = "2.0" as const;
export const DEPRECATED_PROTOCOL_VERSIONS = ["1.0"] as const;
export const CURRENT_SDK_VERSION = "0.2.0" as const;
export const RUNTIME_HEADERS = {
  protocolVersion: "X-Purp-Protocol-Version",
  sdkVersion: "X-Purp-SDK-Version",
  runtimeVersion: "X-Purp-Runtime-Version",
  agentVersion: "X-Purp-Agent-Version",
  readinessRun: "X-Purp-Readiness-Run",
} as const;
```

- [ ] **Step 4: Generate, build, and test protocol**

Run: `cd purp-agent-kit && npm install && npm run protocol:generate && npm run build && npm test -- --run packages/protocol/test/contract.test.ts`

Expected: PASS and no generated drift.

- [ ] **Step 5: Commit protocol workspace**

```bash
git add package.json package-lock.json tsconfig.base.json vitest.config.ts scripts packages/protocol apps/desktop
git commit -m "feat(protocol): generate the Purp runtime contract"
```

### Task 12: Implement the strict dual-module TypeScript SDK

**Files:**
- Create: `purp-agent-kit/packages/sdk-typescript/package.json`
- Create: `purp-agent-kit/packages/sdk-typescript/tsconfig.json`
- Create: `purp-agent-kit/packages/sdk-typescript/tsup.config.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/client.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/errors.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/heartbeat.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/idempotency.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/readiness.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/redaction.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/src/index.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/test/client.test.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/test/heartbeat.test.ts`
- Create: `purp-agent-kit/packages/sdk-typescript/test/readiness.test.ts`

**Interfaces:**
- Produces: `PurpAgent`, `PurpError`, `HeartbeatController`, `createIdempotencyKey`, plus the CLI-only orchestration subpath `@purp/sdk/readiness` with `ReadinessSession`.
- Consumes: exact dependency `@purp/protocol: 0.2.0`; no CLI dependency.

- [ ] **Step 1: Write failing connect/retry/heartbeat tests**

```typescript
it("connect validates context without starting heartbeat", async () => {
  const fetchMock = vi.fn().mockResolvedValue(jsonResponse(contextFixture));
  const agent = new PurpAgent(config, { fetch: fetchMock });
  const connection = await agent.connect();
  expect(connection.agentId).toBe(7);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][0]).toContain("/v1/runtime/context");
});

it("never automatically retries a trade submission", async () => {
  const fetchMock = vi.fn().mockRejectedValue(new Error("network"));
  const agent = new PurpAgent(config, { fetch: fetchMock });
  await expect(agent.submitTradeIntent(intentFixture)).rejects.toThrow("network");
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
```

- [ ] **Step 2: Run SDK tests and see missing exports**

Run: `cd purp-agent-kit && npm test -- --run packages/sdk-typescript/test`

Expected: FAIL because `PurpAgent` and heartbeat lifecycle do not exist.

- [ ] **Step 3: Implement the public client contract**

```typescript
export declare class PurpAgent {
  readonly config: PurpAgentConfig;
  constructor(config: PurpAgentConfig, dependencies?: ClientDependencies);
  connect(options?: RequestOptions): Promise<ConnectionResult>;
  getContext(options?: RequestOptions): Promise<RuntimeContext>;
  sendHeartbeat(input: HeartbeatInput, options?: RequestOptions): Promise<HeartbeatResult>;
  startHeartbeat(options: HeartbeatOptions): HeartbeatController;
  getMarketData(query: MarketDataQuery, options?: RequestOptions): Promise<MarketDataResult>;
  getPositions(options?: RequestOptions): Promise<PositionsResult>;
  getRiskLimits(options?: RequestOptions): Promise<RiskLimitsResult>;
  writeDecision(input: DecisionInput, options?: MutationOptions): Promise<DecisionResult>;
  writeLogs(input: LogBatchInput, options?: MutationOptions): Promise<LogBatchResult>;
  submitTradeIntent(input: TradeIntentInput, options?: MutationOptions): Promise<TradeIntentResult>;
}

export interface HeartbeatController {
  readonly stopped: boolean;
  stop(): void;
  done: Promise<void>;
}

// Exported only from @purp/sdk/readiness so the CLI never implements transport.
export interface ReadinessSession {
  readonly runId: number;
  finalize(options?: MutationOptions): Promise<ReadinessRunResult>;
}

export function startReadinessSession(
  agent: PurpAgent,
  options?: MutationOptions,
): Promise<ReadinessSession>;
```

Implement timeout/abort composition, two bounded GET retries with backoff, zero default mutation retries, required headers, request-ID capture, typed error decoding, short-lived safe context cache, `crypto.randomUUID()` idempotency keys, explicit heartbeat stop, and logger redaction.

Use this packed manifest contract; it preserves the exact main `PurpAgent` API while giving the CLI a transport-owning readiness subpath:

```json
{
  "name": "@purp/sdk",
  "version": "0.2.0",
  "type": "module",
  "files": ["dist"],
  "main": "./dist/index.cjs",
  "module": "./dist/index.js",
  "types": "./dist/index.d.ts",
  "exports": {
    ".": {
      "types": "./dist/index.d.ts",
      "import": "./dist/index.js",
      "require": "./dist/index.cjs"
    },
    "./readiness": {
      "types": "./dist/readiness.d.ts",
      "import": "./dist/readiness.js",
      "require": "./dist/readiness.cjs"
    }
  },
  "scripts": { "build": "tsup" },
  "dependencies": { "@purp/protocol": "0.2.0" },
  "engines": { "node": ">=20" }
}
```

Configure tsup entries `src/index.ts` and `src/readiness.ts`, formats `esm,cjs`, declarations, source maps, and packaged-only source references.

- [ ] **Step 4: Run SDK tests and build**

Run: `cd purp-agent-kit && npm test -- --run packages/sdk-typescript/test && npm run build -w @purp/sdk`

Expected: PASS with strict TypeScript and both module outputs.

- [ ] **Step 5: Commit SDK**

```bash
git add packages/sdk-typescript package.json package-lock.json
git commit -m "feat(sdk): connect custom TypeScript runtimes"
```

### Task 13: Implement the cross-platform CLI and generated starter

**Files:**
- Create: `purp-agent-kit/packages/cli/package.json`
- Create: `purp-agent-kit/packages/cli/tsconfig.json`
- Create: `purp-agent-kit/packages/cli/tsup.config.ts`
- Create: `purp-agent-kit/packages/cli/src/cli.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/init.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/connect.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/test.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/run.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/status.ts`
- Create: `purp-agent-kit/packages/cli/src/commands/doctor.ts`
- Create: `purp-agent-kit/packages/cli/src/config.ts`
- Create: `purp-agent-kit/packages/cli/src/process.ts`
- Create: `purp-agent-kit/packages/cli/templates/typescript-agent/*`
- Create: `purp-agent-kit/packages/cli/test/cli.test.ts`
- Create: `purp-agent-kit/packages/cli/test/process.test.ts`

**Interfaces:**
- Produces: executable `purp` commands and strict starter.
- Consumes: exact dependency `@purp/sdk: 0.2.0`; no direct protocol transport.

- [ ] **Step 1: Write failing CLI safety tests**

```typescript
it("connect stores metadata but never the API key", async () => {
  process.env.PURP_AGENT_API_KEY = testKey;
  await connectCommand({ apiBaseUrl: mockUrl, configDir });
  const stored = await readFile(join(configDir, "config.json"), "utf8");
  expect(stored).toContain("keyPrefix");
  expect(stored).not.toContain(testKey);
});

it("run spawns executable and argument array without a shell", async () => {
  await runCommand({ executable: "node", args: ["agent path/index.js"], spawn: spawnMock });
  expect(spawnMock).toHaveBeenCalledWith("node", ["agent path/index.js"], expect.objectContaining({ shell: false }));
});
```

- [ ] **Step 2: Run CLI tests**

Run: `cd purp-agent-kit && npm test -- --run packages/cli/test`

Expected: FAIL because the CLI package does not exist.

- [ ] **Step 3: Implement six commands and platform-safe process control**

Use this packed CLI contract:

```json
{
  "name": "@purp/cli",
  "version": "0.2.0",
  "type": "module",
  "files": ["dist", "templates"],
  "bin": { "purp": "./dist/cli.js" },
  "scripts": { "build": "tsup" },
  "dependencies": {
    "@purp/sdk": "0.2.0",
    "commander": "12.1.0"
  },
  "engines": { "node": ">=20" }
}
```

Register exactly the six commands from one shebang entrypoint and keep argument parsing separate from command implementations:

```typescript
#!/usr/bin/env node
const program = new Command("purp").version("0.2.0");
program.command("init [directory]").action(initCommand);
program.command("connect").action(connectCommand);
program.command("test").action(testCommand);
program.command("run").allowUnknownOption().allowExcessArguments().action(runCommand);
program.command("status").action(statusCommand);
program.command("doctor").action(doctorCommand);
await program.parseAsync(process.argv);

export function spawnProcess(
  executable: string,
  args: readonly string[],
  options: SpawnOptionsWithoutStdio,
): ChildProcess {
  return spawn(resolveExecutable(executable, process.platform), [...args], {
    ...options,
    shell: false,
    stdio: "inherit",
  });
}
```

`init` copies the complete template; `connect` reads the key only from `PURP_AGENT_API_KEY`; `test` uses `@purp/sdk/readiness` and public `PurpAgent` methods to drive real server-attested checks; `run` accepts an executable plus untouched argument array; `status` reads context/readiness; `doctor` returns nonzero for failed Node-version, environment, reachability, key, scope, clock-drift, agent-state, compatibility, and market-data diagnostics.

Resolve `npm.cmd` on Windows, use `path` APIs, set config mode `0o600` where supported, forward child exit codes, handle SIGINT/SIGTERM and Windows termination, and kill child process trees without command-string interpolation.

- [ ] **Step 4: Run CLI tests and build**

Run: `cd purp-agent-kit && npm test -- --run packages/cli/test && npm run build -w @purp/cli`

Expected: PASS for all commands, spaces/separators, signals, Windows executable resolution, config secrecy, shebang, and exit codes.

- [ ] **Step 5: Commit CLI**

```bash
git add packages/cli package.json package-lock.json
git commit -m "feat(cli): add Purp runtime developer commands"
```

### Task 14: Add the SDK-only sample and external tarball verification

**Files:**
- Create: `purp-agent-kit/examples/basic-agent/package.json`
- Create: `purp-agent-kit/examples/basic-agent/tsconfig.json`
- Create: `purp-agent-kit/examples/basic-agent/src/index.ts`
- Create: `purp-agent-kit/examples/basic-agent/test/integration.test.ts`
- Create: `purp-agent-kit/scripts/verify-packed.mjs`
- Create: `purp-agent-kit/test/packed-install.test.ts`
- Modify: `purp-agent-kit/package.json`
- Modify: `purp-agent-kit/package-lock.json`
- Modify: `purp-agent-kit/README.md`
- Create: `purp-agent-kit/docs/quickstart.md`

**Interfaces:**
- Produces: deterministic basic agent and `npm run pack:verify`.
- Consumes: `@purp/sdk: 0.2.0` directly; it must not depend on `@purp/cli`.

- [ ] **Step 1: Write failing manifest and external-install assertions**

```typescript
it("packed manifests contain only external exact dependencies", async () => {
  const manifests = await packAndInspect();
  expect(manifests.sdk.dependencies).toEqual({ "@purp/protocol": "0.2.0" });
  expect(manifests.cli.dependencies?.["@purp/sdk"]).toBe("0.2.0");
  expect(manifests.example.dependencies).toEqual({ "@purp/sdk": "0.2.0" });
  expect(manifests.example.dependencies).not.toHaveProperty("@purp/cli");
  expect(JSON.stringify(manifests)).not.toMatch(/workspace:|file:\.\.|[A-Za-z]:\\|\/purp-workspace\//);
});
```

- [ ] **Step 2: Run pack verification before script exists**

Run: `cd purp-agent-kit && npm run pack:verify`

Expected: FAIL because the sample and verifier do not exist.

- [ ] **Step 3: Implement sample and external verifier**

The example package consumes only the SDK at runtime:

```json
{
  "name": "@purp/example-basic-agent",
  "version": "0.2.0",
  "private": true,
  "type": "module",
  "scripts": { "build": "tsc -p tsconfig.json", "start": "node dist/index.js" },
  "dependencies": { "@purp/sdk": "0.2.0" },
  "engines": { "node": ">=20" }
}
```

Its main lifecycle is explicit and deterministic:

```typescript
const agent = new PurpAgent(configFromEnvironment());
const connection = await agent.connect();
const heartbeat = agent.startHeartbeat({ runtimeStatus: "healthy" });
try {
  const market = await agent.getMarketData({
    markets: [connection.allowedMarkets[0]], timeframe: "1m", limit: 20,
  });
  const signal = deterministicThresholdSignal(market);
  const decision = await agent.writeDecision(decisionFor(signal), {
    idempotencyKey: createIdempotencyKey(),
  });
  await agent.submitTradeIntent(intentFor(signal, decision, process.env.PURP_READINESS_RUN_ID), {
    idempotencyKey: createIdempotencyKey(),
  }).catch(acceptExecutionDisabledOnly);
  await agent.writeLogs(redactedCompletionLog(signal), {
    idempotencyKey: createIdempotencyKey(),
  });
} finally {
  heartbeat.stop();
  await heartbeat.done;
}
```

SIGINT and SIGTERM handlers call the same idempotent stop function. The sample makes no profitability claim and uses `PURP_READINESS_RUN_ID` only when the CLI supplies an active paper readiness run.

`verify-packed.mjs` must use OS temporary directories outside the repository, `npm pack --json`, inspect tar manifests/modes, install all three tarballs together, run both ESM import and CommonJS require, execute `.bin/purp --help`, generate a starter, install local tarballs into it, compile it, and run the sample against a deterministic HTTP fixture. Its subprocess boundary must be argument-array-only:

```javascript
const run = (command, args, cwd) => new Promise((resolveRun, rejectRun) => {
  const child = spawn(command, args, {
    cwd,
    env: { ...process.env, npm_config_ignore_scripts: "false" },
    shell: false,
    stdio: "inherit",
  });
  child.once("error", rejectRun);
  child.once("exit", (code) => code === 0 ? resolveRun() : rejectRun(new Error(`${command} exited ${code}`)));
});

const tempRoot = await mkdtemp(join(tmpdir(), "purp-pack-"));
assert(!resolve(tempRoot).startsWith(resolve(repositoryRoot) + sep));
const tarballs = await packAllWorkspaces(repositoryRoot);
await run(npmExecutable(), ["install", ...tarballs], externalConsumerDir);
await run(process.execPath, [esmProbe], externalConsumerDir);
await run(process.execPath, [commonJsProbe], externalConsumerDir);
```

Add the root script `"pack:verify": "node scripts/verify-packed.mjs"`. The verifier must reject any tarball manifest whose dependency value begins with `workspace:`, `file:`, or an absolute path; it must never invoke `npm publish`.

- [ ] **Step 4: Run all package and tarball tests**

Run: `cd purp-agent-kit && npm test && npm run build && npm run pack:verify`

Expected: PASS from clean external installs with no registry publication or workspace linkage.

- [ ] **Step 5: Commit sample and packaging**

```bash
git add examples scripts/verify-packed.mjs test README.md docs package.json package-lock.json
git commit -m "test(packages): verify clean local SDK installations"
```

### Task 15: Build the isolated static developer onboarding UI

**Files:**
- Modify: `purp-app/lib/api.ts`
- Create: `purp-app/app/developer/create/page.tsx`
- Create: `purp-app/app/developer/agent/page.tsx`
- Create: `purp-app/components/v1/agent-create-wizard.tsx`
- Create: `purp-app/components/v1/setup-checklist.tsx`
- Create: `purp-app/components/v1/credential-panel.tsx`
- Create: `purp-app/components/v1/credential-panel.test.tsx`
- Create: `purp-app/components/v1/agent-workspace.tsx`
- Create: `purp-app/components/v1/runtime-status.tsx`
- Create: `purp-app/components/v1/readiness-results.tsx`
- Create: `purp-app/components/v1/paper-mode-label.tsx`
- Create: `purp-app/test/setup.ts`
- Create: `purp-app/test/v1-boundary.test.ts`
- Create: `purp-app/vitest.config.ts`
- Modify: `purp-app/package.json`
- Modify: `purp-app/package-lock.json`
- Modify: `purp-app/README.md` (Phase 2 hunk only)
- Regenerate: `purp-app/openapi/openapi.json`
- Regenerate: `purp-app/lib/generated/api-schema.d.ts`

**Interfaces:**
- Produces: `/developer/create`, `/developer/agent?id=`, memory-only credential flow.
- Consumes: generated management DTOs and existing `useWallet`, timeout, GET retry, mutation no-retry, and stream-ticket behavior.

- [ ] **Step 1: Write component tests for ephemeral credential behavior**

```tsx
it("removes the show-once key after confirmation", async () => {
  render(<CredentialPanel issuedKey={issuedKey} onConfirmed={onConfirmed} />);
  expect(screen.getByText(issuedKey.plaintext)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "I saved this key" }));
  expect(screen.queryByText(issuedKey.plaintext)).toBeNull();
  expect(onConfirmed).toHaveBeenCalledOnce();
});

async function listSourceFiles(root: string): Promise<string[]> {
  const entries = await readdir(root, { withFileTypes: true });
  const nested = await Promise.all(entries.map(async (entry) => {
    const path = join(root, entry.name);
    if (entry.isDirectory()) return listSourceFiles(path);
    return /\.(ts|tsx)$/.test(entry.name) ? [path] : [];
  }));
  return nested.flat();
}

it("keeps V1 workspace imports out of public pages", async () => {
  const projectRoot = fileURLToPath(new URL("..", import.meta.url));
  const pages = await listSourceFiles(join(projectRoot, "app"));
  const publicPages = pages.filter((path) => !path.includes(`${sep}app${sep}developer${sep}`));
  for (const path of publicPages) {
    expect(await readFile(path, "utf8"), path).not.toMatch(/components\/v1/);
  }
});
```

- [ ] **Step 2: Run frontend tests and contract check before generation**

Run: `cd purp-app && npm test -- components/v1/credential-panel.test.tsx`

Expected: FAIL because the test script, jsdom harness, and component do not exist.

- [ ] **Step 3: Generate types, add wrappers, and implement isolated routes**

Add the exact test harness and keep all versions pinned:

```json
{
  "scripts": { "test": "vitest run" },
  "devDependencies": {
    "@testing-library/jest-dom": "6.4.8",
    "@testing-library/react": "16.0.1",
    "@testing-library/user-event": "14.5.2",
    "jsdom": "24.1.1",
    "vitest": "2.0.5"
  }
}
```

```typescript
// vitest.config.ts
export default defineConfig({
  test: { environment: "jsdom", setupFiles: ["./test/setup.ts"] },
  resolve: { alias: { "@": fileURLToPath(new URL("./", import.meta.url)) } },
});

// test/setup.ts
import "@testing-library/jest-dom/vitest";
afterEach(() => cleanup());
```

Add generated-type wrappers for aggregate create, management reads, key create/list/rotate/revoke, readiness reads, and V1 stream tickets. Every mutation requires an explicit idempotency key and passes `{ retries: 0 }`:

```typescript
type Schemas = GeneratedComponents["schemas"];

v1CreateAgentAggregate: (
  token: string,
  idempotencyKey: string,
  body: Schemas["AgentAggregateCreateRequest"],
) => getJson<Schemas["AgentAggregateOut"]>("/v1/agents", {
  method: "POST",
  headers: idempotentAuthHeaders(token, idempotencyKey),
  body: JSON.stringify(body),
}, { retries: 0 }),

v1CreateKey: (
  token: string,
  agentId: number,
  idempotencyKey: string,
  body: Schemas["AgentApiKeyCreateRequest"],
) => getJson<Schemas["AgentApiKeyCreatedOut"]>(`/v1/agents/${agentId}/keys`, {
  method: "POST",
  headers: idempotentAuthHeaders(token, idempotencyKey),
  body: JSON.stringify(body),
}, { retries: 0 }),
```

The credential component stores plaintext only in `useState`, never props persisted above the route, query parameters, local/session storage, analytics, errors, SSE URLs, or automatic clipboard calls. Provide explicit Copy, Download `.env`, Confirm saved, and Rotate because lost actions with the approved warning.

```tsx
"use client";
function downloadEnvOnce(name: string, value: string): void {
  const url = URL.createObjectURL(new Blob([`${name}=${value}\n`], { type: "text/plain" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = ".env";
  anchor.click();
  URL.revokeObjectURL(url);
}

export function CredentialPanel({ issuedKey, onConfirmed, onRotateLost }: Props) {
  const [plaintext, setPlaintext] = useState<string | null>(issuedKey.plaintext);
  if (plaintext === null) return <p>Credential saved or discarded. It cannot be shown again.</p>;
  const confirm = () => { setPlaintext(null); onConfirmed(); };
  return <section aria-label="Show-once runtime key">
    <p>This key will not be shown again. Losing it requires rotation.</p>
    <code>{plaintext}</code>
    <button onClick={() => void navigator.clipboard.writeText(plaintext)}>Copy once</button>
    <button onClick={() => downloadEnvOnce("PURP_AGENT_API_KEY", plaintext)}>Download .env once</button>
    <button onClick={confirm}>I saved this key</button>
    <button onClick={() => { setPlaintext(null); onRotateLost(); }}>Rotate because lost</button>
  </section>;
}
```

`app/developer/agent/page.tsx` wraps the client `AgentWorkspace` in `Suspense`; only `AgentWorkspace` calls `useSearchParams()` for `id`, preserving static export. Both routes reuse `useWallet`; `PaperModeLabel` is present beside vault, runtime, intent, and readiness state. No existing public page imports `components/v1`.

- [ ] **Step 4: Run contract, TypeScript, component, and static-build checks**

Run: `cd purp-app && npm run api:generate && npm run api:check && npx tsc --noEmit && npm test && npm run build`

Expected: PASS; public pages do not import `components/v1`, and static routes include both developer pages.

- [ ] **Step 5: Commit only Phase 2 frontend paths/hunks**

```bash
git add lib/api.ts app/developer components/v1 openapi/openapi.json lib/generated/api-schema.d.ts package.json package-lock.json
git add -p README.md
git commit -m "feat(v2): add custom runtime onboarding"
```

### Task 16: Add browser E2E, CI gates, traceability evidence, and full verification

**Files:**
- Create: `purp-app/playwright.config.ts`
- Create: `purp-app/e2e/developer-onboarding.spec.ts`
- Modify: `purp-app/package.json`
- Modify: `purp-app/package-lock.json`
- Modify: `purp-app/.github/workflows/contracts.yml`
- Modify: `purp/.github/workflows/contracts.yml`
- Create: `purp-agent-kit/.github/workflows/contracts.yml`
- Create: `purp/docs/v1/phase2-verification.md`

**Interfaces:**
- Produces: browser E2E release gate and final evidence report.
- Consumes: all completed backend, package, and frontend tasks.

- [ ] **Step 1: Write the Playwright creation/credential test**

```typescript
test("creates an agent and keeps its key memory-only", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("purp_session", "wallet-session-test");
    localStorage.setItem("purp_address", "0x1111111111111111111111111111111111111111");
  });
  await mockPhase2Api(page);
  await page.goto("/developer/create");
  await completeAggregateWizard(page);
  await page.getByRole("button", { name: "Create runtime key" }).click();
  await expect(page.getByText(/This key will not be shown again/)).toBeVisible();
  await page.reload();
  await expect(page.getByText(/purp_test_/)).toHaveCount(0);
  const storage = await page.evaluate(() => JSON.stringify(localStorage));
  expect(storage).not.toContain("purp_test_");
});

test("shows paper runtime state and rotates a lost credential", async ({ page }) => {
  await installWalletSession(page);
  await mockPhase2Api(page, { readinessValidity: "STALE", deploymentState: "degraded" });
  await page.goto("/developer/agent?id=7");
  await expect(page.getByText("Paper only")).toBeVisible();
  await expect(page.getByText("degraded")).toBeVisible();
  await expect(page.getByText("STALE")).toBeVisible();
  await page.getByRole("button", { name: "Rotate because lost" }).click();
  await expect(page.getByText(/This key will not be shown again/)).toBeVisible();
  expect(await page.evaluate(() => JSON.stringify({ localStorage, sessionStorage }))).not.toContain("purp_test_");
});
```

- [ ] **Step 2: Run E2E before configuration is complete**

Run: `cd purp-app && npm run test:e2e`

Expected: FAIL because Playwright configuration/helpers are absent.

- [ ] **Step 3: Add CI and verification documentation**

Install exact dev dependencies `@playwright/test: 1.45.3` and `serve: 14.2.3`, then add scripts `"test:serve": "serve out -l 3001"` and `"test:e2e": "playwright test"`. Use this static-export server contract:

```typescript
export default defineConfig({
  testDir: "./e2e",
  use: { baseURL: "http://127.0.0.1:3001", trace: "retain-on-failure" },
  webServer: {
    command: "npm run build && npm run test:serve",
    url: "http://127.0.0.1:3001",
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
```

Backend CI must run the OpenAPI check, Alembic upgrade/check against its PostgreSQL service, and pytest. Frontend CI must install Chromium and run contract, TypeScript, unit, E2E, and static-build checks. Agent-kit CI must build/test/pack-verify on Node 20 and run process tests on both Ubuntu and Windows:

```yaml
# purp-agent-kit/.github/workflows/contracts.yml
jobs:
  packages:
    strategy:
      matrix: { os: [ubuntu-latest, windows-latest], node: [20] }
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: { node-version: ${{ matrix.node }}, cache: npm }
      - run: npm ci
      - run: npm test
      - run: npm run build
      - run: npm run protocol:check
      - run: npm run pack:verify
```

Record the actual final command counts, migration revision, OpenAPI SHA-256, tarball filenames, ESM/CommonJS results, Playwright result, exported static routes, warnings, disabled capabilities, and the statement `npm publication: not performed (Phase 2 release gate)` in `phase2-verification.md`.

- [ ] **Step 4: Run the complete release matrix**

Run: `cd purp/apps/api && python -m pytest -q`

Run: `cd purp && python scripts/export_openapi.py --check`

Run against a temporary upgraded database: `cd purp/apps/api && python -m alembic upgrade head && python -m alembic check`

Run: `cd purp-agent-kit && npm ci && npm test && npm run build && npm run protocol:check && npm run pack:verify`

Run: `cd purp-app && npm ci && npm run api:check && npx tsc --noEmit && npm test && npm run test:e2e && npm run build`

Run: `git diff --check` in all three repositories.

Expected: every command exits 0; no test is skipped; restricted/public live and execution remain disabled.

- [ ] **Step 5: Commit release gates and evidence**

```bash
git add .github/workflows/contracts.yml docs/v1/phase2-verification.md
git commit -m "test(v2): enforce runtime release gates"
```

In `purp-app`:

```bash
git add playwright.config.ts e2e package.json package-lock.json .github/workflows/contracts.yml
git commit -m "test(v2): verify developer onboarding in browser"
```

In `purp-agent-kit`:

```bash
git add .github/workflows/contracts.yml
git commit -m "test(packages): verify SDK and CLI on Windows and POSIX"
```

## Requirements Traceability Matrix

| Approved design section / requirement | Implementation tasks | Primary tests | Acceptance evidence |
| --- | --- | --- | --- |
| Baseline: extend Phase 1 without breaking migrations, launchpad, OpenAPI, or static export | 1, 9, 10, 15, 16 | Phase 1 regression suite, launchpad SSE tests, OpenAPI check, frontend build | Existing tests remain green; head advances from `4352f7392ef0`; developer routes add to the static export. |
| Goals and exclusions: complete paper developer path; no execution, money movement, provider secrets, npm publication, or new gateway | 4–16 | End-to-end backend, sample, pack, and Playwright tests | Phase 2 flow succeeds; verification report records disabled execution/live/money capabilities and no npm publication. |
| Architecture: focused FastAPI services, PostgreSQL authority, Redis hot state, one-way generated clients | 1–11, 15 | Service unit tests, migration tests, dependency/contract drift tests | Durable rows survive Redis loss; imports and manifests follow OpenAPI -> protocol -> SDK -> CLI/frontend. |
| Authentication boundary: wallet and runtime principals are absolutely disjoint and server-derived | 3, 5 | `test_v2_runtime_auth.py` | Wallet tokens fail on runtime routes; runtime keys fail on management routes; claims cannot alter attribution. |
| Transactional agent aggregate and owner/public lifecycle authorization | 2, 4 | `test_v2_lifecycle.py` | Agent/version/vault/limits/deployment and audits commit together or fully roll back; foreign-owner mutations return 404. |
| Credential design: fixed encoding, HMAC peppers, deployment binding, immutable scopes, lineage, no redisplay | 1–3 | `test_v2_credentials.py`, migration tests | Prefix is 11 base64url characters, secret is 43, schema is v2, forbidden scopes fail, rotation revokes old key, plaintext appears once. |
| Legacy credential compatibility through `0.2.x` is metadata-driven and narrowing-only | 1, 3, 10 | Credential, migration, route deprecation, OpenAPI tests | Only stored algorithm/schema/scope versions select legacy verification; deprecated adapters mint only v2 keys and advertise deprecation. |
| Runtime compatibility uses required claims only for comparison | 5, 10–12 | Runtime auth, protocol contract, SDK header tests | Missing/unsupported headers fail with typed errors; `2.0`/`0.2.0` is supported; mismatched agent version returns 409. |
| Idempotency, operational deduplication, and database uniqueness remain separate | 1–4, 7–9 | Security infrastructure, credential, lifecycle, heartbeat, runtime-write, readiness tests | Changed payload conflicts, completed request replays explicitly, one intent/log/transition row exists, Redis is not a correctness boundary. |
| Redis-required distributed rate limiting with safe local-only fallback | 2, 5 | Security infrastructure and runtime auth tests | Required-Redis mode fails closed; local fallback works only when explicitly allowed; counters are credential-scoped. |
| Runtime endpoint surface, scopes, payload bounds, and server-derived attribution | 5–10 | OpenAPI contract plus runtime read/write/auth suites | Every declared runtime path exists, exact scopes are enforced, bounded errors include request IDs, no client claim changes stored IDs. |
| Runtime context omits owner data and avoids N+1 queries | 6 | `test_v2_runtime_reads.py` | Context contains paper vault/risk/position instructions and no owner fields with at most eight queries. |
| Heartbeat projection, complete restoration graph, throttling, and exactly-once monitor transitions | 1, 4, 7 | `test_v2_heartbeat.py` | Pending/starting/degraded/disconnected recover; paused/stopping remain guarded; stopped/killed/failed reject; duplicate monitors emit one event. |
| Normalized market data reuses shared cache and reports freshness | 6 | Runtime market read tests | Allowed bounded reads reuse `get_rows`; unsupported, unavailable, and stale states are distinct; decimals serialize as strings. |
| Decisions, log batches, and redaction are bounded and backend-enforced | 2, 8, 12, 14 | Security, runtime-write, SDK redaction, sample tests | Secrets are absent from persistence/errors/logs; invalid confidence/control characters/oversize batches fail; one batch ID stores once. |
| Structural trade intents are paper-only and never execute | 8, 9, 14 | Runtime-write, readiness, and sample integration tests | Response says `execution_enabled=false`; no risk decision, order, fill, position, or public-performance row is created. |
| Readiness evidence is immutable, server-attested, paper-isolated, and independently `CURRENT` or `STALE` | 1, 8, 9, 12–14 | `test_v2_readiness.py`, SDK readiness, CLI, sample tests | CLI cannot forge results; evidence references real requests/resources; historical PASS remains unchanged when derived validity becomes STALE. |
| SSE, audit, and telemetry reuse the single-use ticket and redact sensitive fields | 3, 4, 7–9 | `test_v2_sse.py`, launchpad tests, audit/redaction tests | Ticket is agent-scoped and spent once; wallet token never enters URL; sensitive mutations are audited without secrets. |
| Stable error contract has bounded typed details | 2, 5, 6, 8–12 | Security, runtime endpoint, OpenAPI, protocol, SDK error tests | Envelope is `code/message/request_id/details`; headers and bodies exclude credentials, stacks, prompts, and unbounded values. |
| Database migration is additive and refuses unsafe evidence destruction | 1, 10, 16 | `test_v2_migration.py`, Alembic upgrade/check | Empty supported fixture downgrades/re-upgrades; populated schema-v2/readiness evidence raises the documented forward-fix error. |
| OpenAPI is the sole source for protocol and frontend DTOs | 10, 11, 15, 16 | Backend, protocol, and frontend drift tests | Regeneration is byte-stable; generated folders carry warnings; handwritten V1 DTO duplication is absent. |
| SDK has explicit `connect()` and heartbeat lifecycle, safe retries, aborts, typed errors, and dual modules | 11, 12, 14 | SDK client/heartbeat/readiness tests and external probes | Connect makes one context call and starts no timer; heartbeat stops explicitly; mutations are not retried; ESM and CommonJS both load. |
| CLI exposes six commands, keeps keys out of config, and launches safely on Windows/POSIX | 12–14, 16 | CLI/process tests and CI matrix | Commands are present; doctor covers all diagnostics; child args are not shell-interpolated; signals/exit codes/config modes behave on both OS families. |
| Packages are exactly `0.2.0`, pack locally, install outside the monorepo, and are not published | 11–14, 16 | Manifest, tarball-content, external-install, shebang, starter tests | Exact dependencies contain no workspace/file/absolute leakage; all tarballs clean-install together; verification states npm publish was not run. |
| Basic example consumes `@purp/sdk` directly and runs a deterministic non-predictive lifecycle | 14 | Sample manifest and integration tests | No CLI dependency exists; connect/heartbeat/read/decide/intent/log/cleanup completes against a fixture. |
| Frontend developer routes preserve static export and keep plaintext only in memory | 15, 16 | Component tests, Playwright, TypeScript, bundle/static-build checks | Refresh/navigation removes the key; copy/download are explicit; status/readiness/paper labels render; public pages do not import V1 workspace components. |
| Verification gates cover backend, PostgreSQL migration, OpenAPI, SDK/CLI packaging, browser, TypeScript, and static export | 10, 14–16 | Complete command matrix | Every gate exits 0 with actual counts/hashes/tarball names recorded and no skipped required test. |
| Configuration and rollout fail closed while preserving deprecated adapters through `0.2.x` | 2, 3, 5, 10, 16 | Config, required-Redis/pepper, deprecation, CI tests | Production lacks no required pepper/Redis setting; `.env.example` has no real secret; canonical routes ship before adapter removal. |
| Declared risks: PostgreSQL concurrency, Redis availability, artifact ordering, dirty frontend, dual modules, Windows processes | 1, 2, 7, 10–16 | PostgreSQL monitor tests, CI matrix, clean pack installs, selective-staging review | Guarded updates pass on PostgreSQL; downstream drift gates enforce order; user-owned frontend changes remain unstaged; Windows/ESM/CJS evidence is recorded. |
| Implementation-plan refinements: fixed key lengths, full restoration graph, SDK-only sample, traceability | 3, 7, 14, 16 | Credential, heartbeat, sample manifest, release-evidence tests | Exact 11/43 encoding, every deployment state, direct SDK dependency, and this section-to-task/evidence matrix are present. |
