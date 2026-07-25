# Phase 6 WS2 — Admin Controls & Emergency Ops Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a protected admin surface exposing the 14 emergency-ops controls, authenticated by two strictly-separated admin principal types, driven by an internal `purp-admin` CLI, with every control atomic in idempotency + mutation + audit.

**Architecture:** New `AdminSession`/`AdminLoginRequest` models and three dedicated FastAPI dependencies replace the ambiguous `Principal(is_admin=True)` path. A single shared control framework enforces the 8-step atomic sequence, so each of the 14 controls supplies only its precondition, mutation, effects, and audit action. A CLI package in `tools/purp_admin/` drives the endpoints; a loopback-nonce login mints short-lived admin tokens without ever touching wallet keys.

**Tech Stack:** Python 3.11+, FastAPI, SQLModel/SQLAlchemy, Alembic, pytest (backend). CLI: Python (stdlib + `keyring` for OS credential storage).

## Global Constraints

Binding values, copied verbatim from the approved spec (`docs/superpowers/specs/2026-07-25-phase6-ws2-admin-controls-design.md`, status *Design approved*). Every task's requirements implicitly include this section.

- **Scope:** local build + verify, no deploy. Nothing pushed, published, deployed, merged, or tagged. Paper-only; `restricted_live_enabled`/`public_live_enabled` stay `false` and are never toggled by this workstream.
- **Bounded verification:** focused tests per task; **one** backend full suite in the final task only; no full suite while a Critical/Important finding is open; infra-only commands are syntax-validated, not repeatedly attempted.
- **Evidence categories:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Base head:** backend `purp` @ `f1da7bb`, branch `codex/v2-runtime-sdk-impl`, worktree `C:\purp-workspace\.worktrees\phase2\purp`.
- **Backend tests:** from `apps/api`, `python -m pytest -q <path>`. No `pyproject.toml`.
- **Alembic:** migrations in `apps/api/alembic/versions/`, filename convention `YYYYMMDD_HHMM_description.py`. **Current head revision = `2f6c8a1d9e40`** (`20260724_1850_vault_marketplace_metrics_ranks.py`). Migrations stay under orchestrator control: **only Task 1 creates migrations.**
- **Admin token format:** `purp_adm_<prefix>_<secret>`. Stored: indexed `token_prefix` + `token_hash` = HMAC-SHA-256 with a **dedicated versioned admin-session pepper** (`PURP_ADMIN_SESSION_PEPPER`, `PURP_ADMIN_SESSION_PEPPER_VERSION`, previous-peppers map), fail-closed when absent. **Lookup by indexed prefix then constant-time compare — never scan all sessions.**
- **Admin session TTL:** `PURP_ADMIN_SESSION_TTL_MINUTES`, default **15** (range 10–15).
- **Exchange code TTL ~60s**, single-use, consumed transactionally. **Login-request TTL 5 min.** **PKCE method S256 only** (`plain` rejected).
- **Redirect URI must be exactly** `http://127.0.0.1:<port>/<fixed-callback-path>`. **Reject** `localhost`, wildcard hosts, non-loopback IPs, fragments, user-info components.
- **Reason validation:** trimmed length **8–500 characters**, **rejects control characters**; stored in the audit event only; **never echoed in public responses**.
- **Three dependencies:** `require_machine_admin` (X-Admin-Token only), `require_human_admin` (Bearer AdminSession only), `require_admin_principal` (either → one normalized `AdminPrincipal`). **Presenting both credentials is rejected.** `require_principal` must **stop minting admin principals**. No `UserSession` lookup in admin auth; no `AdminSession` lookup in app auth. Wrong-token-type failures are **non-revealing**.
- **`PURP_ADMIN_ADDRESSES`:** normalized allowlist, validated at startup (fail closed on malformed), **re-checked on every request**.
- **Atomic sequence (every control):** authorize → validate → claim idempotency (canonical request hash) → lock target → mutate → write audit → complete idempotency → **commit once**. Same key+same request ⇒ stored result; same key+different reason/target/action ⇒ `IDEMPOTENCY_CONFLICT`. **No `session.rollback()` may destroy an outer transaction.** **Audit failure must prevent the mutation from committing.** Replay responses bounded and secret-free.
- **Generic `PUT /v1/admin/feature-flags` is restricted to `require_machine_admin` only.** Dedicated per-flag endpoints accept both admin types.
- **Reconciliation is read-only diagnostics** — must not change kill switch, positions, ledger rows, reconciliation state, or accounting state. Audit + idempotency records are its only writes.
- **Raw `X-Admin-Token` is never written to audit logs** (log a bounded machine-key label).
- **CLI location:** `tools/purp_admin/` in the backend repo. **OS credential storage is the only persistent mechanism; no plaintext fallback; fail closed when unavailable;** explicit one-shot memory-only mode. Logout deletes the local credential **and** revokes the server session. Machine tokens are never copied into the human credential store.
- **OpenAPI:** contract changes require `python scripts/export_openapi.py` from repo root and the frontend `npm run api:check` in `..\purp-app`.

---

## File structure

**New (backend, `apps/api/app`)**
- `v1/admin_models.py` — `AdminSession`, `AdminLoginRequest` SQLModel tables.
- `v1/admin_credentials.py` — admin-token generation/parse/hash, admin pepper registry.
- `v1/admin_auth.py` — `AdminPrincipal` + the three dependencies.
- `v1/admin_login.py` — loopback login state machine (create/approve/exchange/logout).
- `v1/admin_controls.py` — shared atomic control framework (reason validation, idempotency, lock, audit, commit).
- `v1/admin_routes.py` — the 14 controls' endpoints (new router, `/v1/admin`).
- `v1/reconciliation_diagnostics.py` — pure, non-mutating diagnostic functions.
- `apps/api/alembic/versions/20260725_XXXX_phase6_ws2_admin_controls.py` — the single WS2 migration.
- `tools/purp_admin/` — CLI package (`__main__.py`, `client.py`, `credentials.py`, `commands/`).

**Modified**
- `config.py` — admin allowlist, pepper, TTLs, callback path.
- `services/auth.py` — remove admin minting from `require_principal`.
- `main.py` — `require_admin` → `require_machine_admin`; register new routers.
- `v1/routes.py` — migrate 6 existing admin endpoints; restrict generic feature-flags endpoint.
- `models.py` / `v1/models.py` — `markets.admin_disabled`, agent `performance_under_review_at`, close-only provenance fields.
- `v1/risk/state.py` — source-aware manual close-only set/clear.
- `services/queries.py` — stale-market job must never clear `admin_disabled`.
- Public projection module — expose under-review status/timestamp; exclude from ranking.

**Tests (new)** — `tests/test_ws2_migration.py`, `test_admin_auth.py` (name-collision check first), `test_admin_login.py`, `test_admin_controls_framework.py`, `test_admin_controls_agents.py`, `test_admin_controls_vaults.py`, `test_admin_controls_keys.py`, `test_admin_controls_markets.py`, `test_admin_controls_flags.py`, `test_admin_controls_performance.py`, `test_admin_controls_nav.py`, `test_admin_reconciliation_diagnostics.py`, `test_purp_admin_cli.py`, `test_ws2_forbidden_admin_access.py`.

---

## Task 1: WS2 migration set + models

**Files:**
- Create: `apps/api/app/v1/admin_models.py`
- Create: `apps/api/alembic/versions/20260725_1200_phase6_ws2_admin_controls.py`
- Modify: `apps/api/app/models.py` (Market, StrategyAgent, VaultRiskState — confirm exact classes/`__tablename__` first)
- Test: `apps/api/app/tests/test_ws2_migration.py`

**Interfaces:**
- Produces: tables `admin_sessions`, `admin_login_requests`; columns `markets.admin_disabled` (bool, NOT NULL, default false), agent `performance_under_review_at` (nullable timestamp), vault-risk close-only provenance (`close_only_manual_set_at` nullable timestamp, `close_only_manual_actor` nullable str). Alembic revision id `ws2admin0001`, `down_revision = "2f6c8a1d9e40"`.
- `AdminSession` fields: `id`, `token_prefix` (unique, indexed), `token_hash`, `pepper_version`, `wallet_address`, `created_at`, `expires_at` (indexed), `revoked_at`, `last_used_at`, `purpose`, `exchange_request_id`, `client_label`.
- `AdminLoginRequest` fields: `request_id` (pk), `pkce_challenge`, `pkce_method`, `redirect_uri`, `state_hash`, `created_at`, `expires_at` (indexed), `approved_at`, `approving_wallet`, `exchange_code_hash` (**unique**), `exchange_code_expires_at`, `consumed_at`, `status`, `failure_reason`.

- [ ] **Step 1: Confirm exact table/class names before writing anything**

Run: `cd apps/api && grep -nE "__tablename__|^class (Market|StrategyAgent|VaultRiskState)" app/models.py app/v1/models.py`
Record the exact `__tablename__` for Market, StrategyAgent, VaultRiskState. Use those names in the migration — do not guess.

- [ ] **Step 2: Write the failing migration tests**

Create `apps/api/app/tests/test_ws2_migration.py`, modeled on the existing `app/tests/test_phase4_migration.py` (fresh upgrade) and `test_phase4_migration_affinity.py` (PostgreSQL DDL rendering). Cover all six required checks:

```python
def test_fresh_upgrade_creates_ws2_objects(tmp_path):
    """alembic upgrade head on an empty DB creates every WS2 table/column."""
    # run alembic upgrade head against a temp sqlite file, then inspect:
    #   tables: admin_sessions, admin_login_requests
    #   columns: markets.admin_disabled, <agents>.performance_under_review_at,
    #            <vault_risk>.close_only_manual_set_at, .close_only_manual_actor

def test_upgrade_from_current_head_2f6c8a1d9e40(tmp_path):
    """upgrade to 2f6c8a1d9e40, then to head, applies WS2 incrementally."""

def test_downgrade_removes_ws2_objects(tmp_path):
    """downgrade -1 from head removes WS2 tables/columns and restores the prior schema."""

def test_no_orm_alembic_drift():
    """SQLModel metadata matches the migrated schema (no missing/extra columns)."""

def test_exchange_code_hash_is_unique_and_expiry_indexed(tmp_path):
    """single-use exchange requires a UNIQUE constraint on exchange_code_hash;
    expiry columns are indexed; admin_sessions.token_prefix is unique+indexed."""

def test_postgresql_ddl_renders(tmp_path):
    """CREATE TABLE/ALTER renders for the postgresql dialect (compile-only, no server)."""
```

- [ ] **Step 3: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_ws2_migration.py`
Expected: FAIL — tables/columns absent (revision not created yet).

- [ ] **Step 4: Write the models and the single migration**

`v1/admin_models.py` defines the two SQLModel tables with the fields above. Add the three column sets to the existing model classes. Then one migration file with `revision = "ws2admin0001"`, `down_revision = "2f6c8a1d9e40"`, a complete `upgrade()` creating both tables (with the unique/index constraints) and adding the columns with server defaults where NOT NULL, and a complete `downgrade()` reversing all of it. Use `sa.Boolean()` with `server_default=sa.false()` for `markets.admin_disabled`; use batch-alter where SQLite requires it (follow the pattern already used in `20260724_1800_phase4_sqlite_exact_decimals.py`).

- [ ] **Step 5: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_ws2_migration.py`
Expected: PASS (6 tests). Then confirm a clean round-trip: `python -m alembic upgrade head && python -m alembic downgrade -1 && python -m alembic upgrade head` — all exit 0.

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/v1/admin_models.py apps/api/app/models.py apps/api/alembic/versions/20260725_1200_phase6_ws2_admin_controls.py apps/api/app/tests/test_ws2_migration.py
git commit -m "feat(ws2): admin-session/login-request tables + control state columns (migration ws2admin0001)"
```

---

## Task 2: Admin token format, pepper registry, AdminSession service

**Files:**
- Create: `apps/api/app/v1/admin_credentials.py`
- Modify: `apps/api/app/config.py`
- Test: `apps/api/app/tests/test_admin_credentials.py`

**Interfaces:**
- Consumes: `AdminSession` (Task 1).
- Produces:
  - `generate_admin_token() -> GeneratedAdminToken(plaintext, prefix, token_hash, pepper_version)` where plaintext is `purp_adm_<prefix>_<secret>`.
  - `parse_admin_token(raw: str) -> ParsedAdminToken(prefix, secret)` (raises `V1Error` 401 on malformed).
  - `hash_admin_secret(secret: str, *, pepper_version: int|None = None) -> str` — HMAC-SHA-256 with the dedicated pepper.
  - `AdminPepperRegistry` mirroring `v1/credentials.py::PepperRegistry` (fail-closed when the pepper is missing).
  - `mint_admin_session(session, *, wallet_address, exchange_request_id, client_label=None, now) -> tuple[str, AdminSession]`
  - `resolve_admin_session(session, raw_token, *, now) -> AdminSession | None` — **indexed prefix lookup, then `hmac.compare_digest`**; rejects expired/revoked.
  - `revoke_admin_session(session, session_id)`, `revoke_all_admin_sessions(session, wallet_address) -> int`.
- Config added: `admin_addresses: str = ""`, `admin_session_pepper: str = ""`, `admin_session_pepper_version: int = 1`, `admin_session_previous_peppers_json: str = "{}"`, `admin_session_ttl_minutes: int = 15`, plus a validated `admin_address_list` property that **fails closed on malformed addresses**.

- [ ] **Step 1: Write the failing tests**

```python
def test_generated_token_shape_and_prefix_indexable():
    gen = generate_admin_token()
    assert gen.plaintext.startswith("purp_adm_")
    assert gen.plaintext.count("_") >= 3
    parsed = parse_admin_token(gen.plaintext)
    assert parsed.prefix == gen.prefix
    assert hash_admin_secret(parsed.secret) == gen.token_hash  # with pepper configured

def test_resolve_uses_prefix_lookup_not_full_scan(monkeypatch, session):
    """Resolution must query by token_prefix. Assert the emitted SQL filters on token_prefix."""

def test_wrong_secret_same_prefix_is_rejected(session): ...
def test_unknown_prefix_is_rejected(session): ...
def test_expired_and_revoked_sessions_are_rejected(session): ...
def test_missing_pepper_fails_closed(): ...          # V1Error 503, never a silent unpeppered hash
def test_previous_pepper_version_still_verifies(): ...
def test_malformed_admin_addresses_fail_closed(monkeypatch): ...
def test_admin_addresses_are_normalized(monkeypatch): ...
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_credentials.py`
Expected: FAIL — module does not exist.

- [ ] **Step 3: Implement `admin_credentials.py` + config**

Mirror `v1/credentials.py` conventions (dataclasses, `V1Error`, `ErrorCode`, `secrets.token_urlsafe` for the secret, `hmac.compare_digest` for comparison). `resolve_admin_session` must issue a single indexed query filtered on `token_prefix`.

- [ ] **Step 4: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_credentials.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/admin_credentials.py apps/api/app/config.py apps/api/app/tests/test_admin_credentials.py
git commit -m "feat(ws2): admin token format, versioned admin pepper, AdminSession service"
```

---

## Task 3: Three admin dependencies + retire the ambiguous admin path

**Files:**
- Create: `apps/api/app/v1/admin_auth.py`
- Modify: `apps/api/app/services/auth.py` (remove admin minting from `require_principal`)
- Modify: `apps/api/app/main.py` (`require_admin` → machine-admin dependency)
- Modify: `apps/api/app/v1/routes.py` (migrate the six existing admin endpoints; restrict generic feature-flags endpoint to machine admin)
- Test: `apps/api/app/tests/test_ws2_admin_auth.py`

**Interfaces:**
- Consumes: `resolve_admin_session` (Task 2), `settings.admin_address_list`, `settings.admin_token`.
- Produces:
  - `AdminPrincipal(principal_type: Literal["human_admin","machine_admin"], actor_id: str, wallet_address: str|None, machine_key_label: str|None, admin_session_id: int|None)`
  - `require_machine_admin(...) -> AdminPrincipal`
  - `require_human_admin(...) -> AdminPrincipal`
  - `require_admin_principal(...) -> AdminPrincipal`
- **Guarantee:** `require_principal` no longer returns `is_admin=True` for any input; `Principal.is_admin` is either removed or permanently `False`.

- [ ] **Step 1: Write the failing tests**

```python
# --- dual-credential and type separation ---
def test_both_credentials_presented_is_rejected(client): ...        # bearer admin token + X-Admin-Token
def test_user_session_token_cannot_reach_admin_route(client): ...   # 401/403, non-revealing
def test_admin_session_token_cannot_reach_app_route(client): ...    # e.g. /auth/me, /v1/agents
def test_admin_session_token_cannot_reach_runtime_route(client): ...
def test_require_principal_never_mints_admin(monkeypatch, session):
    src = inspect.getsource(auth_mod.require_principal)
    assert "is_admin=True" not in src

# --- allowlist ---
def test_non_allowlisted_wallet_denied(client): ...
def test_address_removed_from_allowlist_is_denied_immediately(client, monkeypatch):
    """Existing unexpired AdminSession loses authority when the address leaves the allowlist."""

# --- non-revealing failures ---
def test_wrong_token_type_and_unknown_token_return_identical_bodies(client): ...

# --- regression: pre-existing admin endpoints still work for machine admin ---
@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/admin/paper-grants"),
    ("POST", "/v1/admin/jobs/vault-accounting/run"),
    ("GET",  "/v1/admin/accounting/invariants"),
    ("PUT",  "/v1/admin/feature-flags"),
    ("POST", "/jobs/collect-once"),
])
def test_existing_admin_endpoints_accept_machine_admin_and_reject_wallet(client, method, path): ...

def test_generic_feature_flags_endpoint_rejects_human_admin(client):
    """Restricted to machine admin only (spec Amendment 4)."""
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_ws2_admin_auth.py`
Expected: FAIL — `admin_auth` module absent; `require_principal` still mints admin.

- [ ] **Step 3: Implement**

`admin_auth.py`: read `Authorization` and `X-Admin-Token` headers; if **both** present → non-revealing denial; machine path = constant-time compare against `settings.admin_token` (reuse WS1's pattern) yielding `machine_key_label` (a configured label, never the raw token); human path = `resolve_admin_session` **plus** an allowlist re-check on the resolved `wallet_address`. All failures raise the same generic 401/403 body. Then delete the admin branch from `require_principal`, switch `main.py::require_admin` to the machine dependency, and migrate the six `admin_router` endpoints from `principal.is_admin` checks to `Depends(require_admin_principal)` — except the generic feature-flags endpoint, which uses `require_machine_admin`.

- [ ] **Step 4: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_ws2_admin_auth.py`
Then the focused regression for touched surfaces:
Run: `cd apps/api && python -m pytest -q app/tests/ -k "admin or auth or jobs"`
Expected: PASS, no regressions.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/admin_auth.py apps/api/app/services/auth.py apps/api/app/main.py apps/api/app/v1/routes.py apps/api/app/tests/test_ws2_admin_auth.py
git commit -m "feat(ws2): three explicit admin dependencies; retire ambiguous is_admin path"
```

---

## Task 4: Loopback login state machine

**Files:**
- Create: `apps/api/app/v1/admin_login.py`
- Modify: `apps/api/app/main.py` (register router), `config.py` (`admin_callback_path`, login-request TTL, exchange TTL, rate limits)
- Test: `apps/api/app/tests/test_admin_login.py`

**Interfaces:**
- Consumes: `AdminLoginRequest` (Task 1), `mint_admin_session` (Task 2), `require_wallet_principal` (existing, for the browser bridge), `settings.admin_address_list`.
- Produces endpoints:
  - `POST /auth/admin/login-requests` — body `{redirect_uri, state_hash, pkce_challenge, pkce_method:"S256"}` → `{request_id, expires_at}`.
  - `POST /auth/admin/login-requests/{request_id}/approve` — **browser, authenticated by the existing wallet session** (`require_wallet_principal`); re-checks allowlist; issues the one-use exchange code; returns the exact loopback redirect target. **Never returns an admin bearer token.**
  - `POST /auth/admin/exchange` — body `{request_id, code, code_verifier, state}` → `{admin_token, expires_at}` (token returned exactly once).
  - `POST /auth/admin/logout`, `POST /auth/admin/logout-all` (`require_human_admin`).
- `validate_loopback_redirect(uri: str) -> str` — accepts only `http://127.0.0.1:<port>/<settings.admin_callback_path>`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("bad", [
    "http://localhost:5000/cb", "http://0.0.0.0:5000/cb", "http://127.0.0.1:5000/cb#frag",
    "http://user:pw@127.0.0.1:5000/cb", "http://127.0.0.1:5000/wrong", "https://127.0.0.1:5000/cb",
    "http://[::1]:5000/cb", "http://127.0.0.1/cb",
])
def test_rejects_bad_redirect_uris(bad): ...

def test_pkce_plain_is_rejected(client): ...
def test_s256_verifier_mismatch_is_rejected(client): ...
def test_exchange_code_is_single_use(client): ...            # second exchange fails
def test_exchange_code_expires(client, monkeypatch): ...      # ~60s
def test_login_request_expires(client, monkeypatch): ...      # 5 min
def test_exchange_requires_matching_state_and_redirect(client): ...
def test_approve_requires_wallet_session_and_allowlist(client): ...
def test_approve_denial_is_generic_for_non_allowlisted(client):
    """Body must not reveal whether the wallet is allowlisted."""
def test_bridge_response_never_contains_admin_token(client): ...
def test_exchange_creates_admin_session_and_token_authorizes_admin_route(client): ...
def test_concurrent_exchange_only_one_succeeds(client):
    """Transactional consume: two exchanges of the same code → exactly one 200."""
def test_rate_limits_on_create_approve_exchange(client): ...
def test_logout_revokes_session_and_logout_all_revokes_every_session(client): ...
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_login.py`
Expected: FAIL — routes absent.

- [ ] **Step 3: Implement the state machine**

Statuses `pending → approved → consumed`, plus `expired|failed|cancelled`. Store only hashes of `state` and the exchange code. Consume with a conditional update (`UPDATE … WHERE consumed_at IS NULL RETURNING`) mirroring the proven single-use SSE-ticket pattern in `v1/sse.py:68-83`. Verify PKCE as `base64url(sha256(code_verifier)) == pkce_challenge`. Apply the existing rate-limit helper to all three endpoints. All denials use one generic message.

- [ ] **Step 4: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_login.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/admin_login.py apps/api/app/main.py apps/api/app/config.py apps/api/app/tests/test_admin_login.py
git commit -m "feat(ws2): loopback admin login state machine (PKCE S256, single-use exchange)"
```

---

## Task 5: Shared atomic control framework

**Files:**
- Create: `apps/api/app/v1/admin_controls.py`
- Test: `apps/api/app/tests/test_admin_controls_framework.py`

**Interfaces:**
- Consumes: `v1/idempotency.py` (`canonical_request_hash:59`, `claim_idempotency:179`, `complete_idempotency:248`), `v1/audit.py::record_audit_event:11`, `AdminPrincipal` (Task 3).
- Produces:
  - `AdminControlRequest` base Pydantic model: `reason: str`, `confirm: bool`, optional `expected_state: str|None`.
  - `validate_reason(raw: str) -> str` — trims; enforces **8–500 chars**; **rejects control characters**; raises `V1Error` 422.
  - `execute_admin_control(session, *, principal, endpoint, idempotency_key, request_payload, target_lock, apply, audit_action, resource_type, resource_id) -> AdminControlResult`
    — runs the 8-step sequence and **commits exactly once**; `apply` returns `(before, after, response_body)`.
  - `AdminControlResult{response_body, request_id, audit_event_id, replayed: bool}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_reason_too_short_and_too_long_rejected(): ...          # 7 chars, 501 chars
def test_reason_with_control_characters_rejected(): ...          # "bad\x00reason", "\x1b[31m"
def test_confirm_false_is_rejected(): ...
def test_same_key_same_request_returns_stored_result(session):
    """Second call does NOT re-apply the mutation; apply() invoked once."""
def test_same_key_different_reason_returns_idempotency_conflict(session): ...
def test_same_key_different_target_returns_idempotency_conflict(session): ...
def test_audit_event_written_in_same_transaction(session): ...
def test_audit_failure_prevents_mutation_commit(session, monkeypatch):
    """Force record_audit_event to raise; assert the mutation is NOT persisted."""
def test_framework_commits_exactly_once(session, monkeypatch): ...
def test_no_rollback_of_outer_transaction(session): ...
def test_stored_replay_response_is_bounded_and_secret_free(session): ...
def test_target_is_locked_before_mutation(session): ...          # with_for_update issued
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_controls_framework.py`
Expected: FAIL — module absent.

- [ ] **Step 3: Implement the framework**

Single function orchestrating the 8 steps. Use a savepoint (`session.begin_nested()`) for any partial-failure handling so an outer transaction is never destroyed. Compute the canonical hash over `(endpoint, action, target, reason, expected_state)`. Bound the stored replay body and run it through the existing `redact_secrets` before persisting.

- [ ] **Step 4: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_admin_controls_framework.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/v1/admin_controls.py apps/api/app/tests/test_admin_controls_framework.py
git commit -m "feat(ws2): atomic admin-control framework (reason, idempotency, lock, audit, single commit)"
```

---

## Tasks 6–14: the 14 controls

Every control task follows the identical shape:

**Interfaces (all control tasks):**
- Consumes: `execute_admin_control` + `AdminControlRequest` (Task 5), `require_admin_principal` (Task 3).
- Produces: endpoints on a new `admin_controls_router` in `v1/admin_routes.py` (prefix `/v1/admin`), registered in `main.py`.

**Steps (all control tasks):** (1) write the failing tests named below; (2) run the focused file → RED; (3) implement the endpoint(s) delegating to `execute_admin_control`, supplying precondition check, target lock, mutation, effects, and audit action from the row in spec §5; (4) run the focused file → GREEN; (5) commit.

Every control task's tests must include, in addition to the control-specific cases: **reason/confirm validation rejection, idempotent replay returning the stored result, `IDEMPOTENCY_CONFLICT` on a divergent same-key request, an audit event written with `principal_type`, acceptance for both human and machine admin, rejection for a wallet `UserSession`, and rejection for a runtime credential.**

### Task 6: Controls 1–2 — agent pause / resume
- Files: `v1/admin_routes.py` (new), test `tests/test_admin_controls_agents.py`.
- `POST /v1/admin/agents/{id}/pause` (`adminAgentPause`): **atomically pauses every current runtime-capable deployment** of the agent (all-or-nothing, one transaction), each `status=paused`, `state_version++`, provenance marking them **admin-paused**. Audit `admin.agent.pause`.
- `POST /v1/admin/agents/{id}/resume` (`adminAgentResume`): resumes **only admin-paused** deployments → `STARTING`; **never bypasses** readiness/protocol-compatibility/other locks; deployments paused for other reasons stay paused. Audit `admin.agent.resume`.
- Build on `v1/lifecycle.py::transition_owner_deployment:535` and `validate_transition`; do not duplicate transition validation.
- Named tests: `test_pause_pauses_all_runtime_capable_deployments`, `test_pause_is_atomic_all_or_nothing`, `test_resume_only_resumes_admin_paused`, `test_resume_does_not_bypass_readiness_lock`, `test_resume_leaves_non_admin_paused_deployments_paused`.
- Commit: `feat(ws2): admin agent pause/resume controls`

### Task 7: Controls 3–4 — vault deposits close / open
- Files: `v1/admin_routes.py`, test `tests/test_admin_controls_vaults.py`.
- `POST /v1/admin/vaults/{id}/deposits/{close|open}`: flips `Vault.deposits_enabled` (`v1/models.py:309`). **Open returns both the local flag AND effective availability**, and **must not bypass a global deposits-disabled flag**.
- Named tests: `test_close_then_deposit_attempt_is_rejected`, `test_open_returns_local_and_effective_availability`, `test_open_does_not_override_global_deposits_disabled`, `test_close_is_idempotent`.
- Commit: `feat(ws2): admin vault deposit open/close controls`

### Task 8: Control 5a/5b — vault close-only set / clear
- Files: `v1/admin_routes.py`, `v1/risk/state.py`, test `tests/test_admin_controls_close_only.py`.
- `POST /v1/admin/vaults/{id}/close-only/{set|clear}` using `enter_close_only(reason="manual")` (`risk/state.py:139`) and a new **source-aware** clear that records/consults manual provenance (Task 1 columns).
- **Binding:** clearing manual must **re-evaluate remaining active sources** and keep the vault close-only under the surviving reason — never a blanket clear. Precedence reference: `_REASON_PRECEDENCE` (`state.py:61`) `paused<daily_loss<disconnected<manual<drawdown`.
- Named tests: `test_set_manual_close_only`, `test_clear_manual_does_not_clear_drawdown_lock`, `test_clear_manual_does_not_clear_disconnect_lock`, `test_clear_manual_does_not_clear_daily_loss_lock`, `test_clear_manual_when_only_source_releases_close_only`, `test_clear_is_idempotent`.
- Commit: `feat(ws2): admin vault close-only set/clear with source-aware release`

### Task 9: Controls 6–7 — revoke one key / revoke all agent keys
- Files: `v1/admin_routes.py`, `v1/credentials.py` (add bulk revoke), test `tests/test_admin_controls_keys.py`.
- `POST /v1/admin/agents/{id}/keys/{key_id}/revoke` wraps `revoke_credential` (`credentials.py:481`). `POST /v1/admin/agents/{id}/keys/revoke-all` adds a bulk revoke of all non-revoked keys for the agent, returning the count. **Both irreversible** — the response and CLI preview must say so.
- Named tests: `test_revoke_one_key_blocks_that_credential`, `test_revoke_all_blocks_every_credential`, `test_revoke_all_reports_count_and_replay_returns_zero`, `test_revoked_key_cannot_authenticate_runtime`.
- Commit: `feat(ws2): admin key revoke and revoke-all controls`

### Task 10: Control 8a/8b — market disable / enable
- Files: `v1/admin_routes.py`, `services/queries.py`, test `tests/test_admin_controls_markets.py`.
- `POST /v1/admin/markets/{id}/{disable|enable}` toggling `markets.admin_disabled` (Task 1).
- **Effects (binding):** disable **rejects new open/increase intents**, **cancels non-terminal exposure-increasing paper orders**, and **still allows reduce/close**. Enable clears **only** `admin_disabled` and **never forces `is_active=true`**. `deactivate_stale_markets` (`services/queries.py:293`) must **never clear `admin_disabled`**.
- Named tests: `test_disable_rejects_open_and_increase_intents`, `test_disable_cancels_non_terminal_increasing_orders`, `test_disable_still_allows_reduce_and_close`, `test_enable_clears_only_admin_disabled`, `test_enable_does_not_force_is_active_when_stale`, `test_stale_market_job_never_clears_admin_disabled`.
- Commit: `feat(ws2): admin market disable/enable with exposure-safe effects`

### Task 11: Controls 9–11 — paper flag disable / enable (6 endpoints)
- Files: `v1/admin_routes.py`, test `tests/test_admin_controls_flags.py`.
- `POST /v1/admin/flags/{paper-trading|paper-deposits|paper-withdrawals}/{disable|enable}`, each a thin wrapper over `set_feature_override` (`v1/feature_flags.py:102`) with `subject_type="global"`. **No duplicated flag state machinery.** Response returns the **final effective flag state**. Distinct audit events per flag+direction.
- These endpoints accept **both** admin types (the generic `PUT /v1/admin/feature-flags` was already restricted to machine admin in Task 3 — assert that here too).
- Named tests: one per flag per direction (6), `test_response_returns_final_effective_state`, `test_dedicated_endpoints_accept_human_admin`, `test_disable_actually_blocks_the_gated_operation`, `test_live_flags_are_not_exposed_by_these_endpoints`.
- Commit: `feat(ws2): admin paper-trading/deposits/withdrawals global flag controls`

### Task 12: Control 12a/12b — performance under review mark / clear
- Files: `v1/admin_routes.py`, the public projection module, ranking/metrics module, test `tests/test_admin_controls_performance.py`.
- `POST /v1/admin/agents/{id}/performance/under-review/{mark|clear}` setting/nulling `performance_under_review_at` (Task 1).
- **Effects:** public responses **label** the status and expose the **timestamp** (never the private reason — that lives only in the audit event); the agent is **excluded from ranking/leaderboard** calculations; **historical records are preserved** (no deletion/recompute).
- Named tests: `test_mark_sets_timestamp_and_public_status`, `test_public_response_excludes_private_reason`, `test_marked_agent_excluded_from_ranking`, `test_history_preserved_after_mark`, `test_clear_restores_ranking_eligibility`.
- Commit: `feat(ws2): admin performance-under-review mark/clear with ranking exclusion`

### Task 13: Control 13 — NAV recalculation
- Files: `v1/admin_routes.py`, test `tests/test_admin_controls_nav.py`.
- `POST /v1/admin/vaults/{id}/nav/recalculate` wrapping `compute_nav` (`v1/vaults/nav.py:109`) + `record_snapshot` (`:229`).
- **Binding:** serialize/lock work for that vault; produce **one authoritative snapshot**; **refuse when required marks are unavailable** (use `require_available:217`); **never alter historical ledger entries**; trigger recorded as `admin_manual_recalculation`; response returns previous state, new state, snapshot id, `request_id`, `audit_event_id`.
- Named tests: `test_recalculate_creates_one_snapshot_with_admin_trigger`, `test_refuses_when_marks_unavailable`, `test_does_not_mutate_historical_ledger_rows`, `test_locks_vault_during_recalculation`, `test_replay_returns_prior_run_without_new_snapshot`.
- Commit: `feat(ws2): admin per-vault NAV recalculation control`

### Task 14: Control 14 — reconciliation read-only diagnostics
- Files: Create `v1/reconciliation_diagnostics.py`; `v1/admin_routes.py`; test `tests/test_admin_reconciliation_diagnostics.py`.
- **Extract pure, non-mutating diagnostic functions** from the mutating paths (`services/reconciliation.py:125/76/167` — `record_reconciliation:76` engages `kill_switch` at `:98-101`; `jobs/execution_reconciliation.py:13`). The new functions compute mismatches and **write nothing**.
- `POST /v1/admin/reconciliation/run` with a **discriminated union on `scope`** (`vault|agent|market|accounting-period|global`); each non-global scope has a **required** target field; a missing target is a **422 that never widens to global**; `checks[]` is a bounded enum (`cash, positions, orders_fills, shares, vault_total_shares, nav, paper_balances, fees, runtime_state`); `dry_run` defaults true and cannot be false in WS2. Returns **structured mismatches with stable codes** only.
- Named tests: `test_missing_target_fails_validation_and_does_not_widen_to_global`, `test_global_scope_requires_explicit_request`, `test_returns_structured_mismatch_codes`, `test_endpoint_does_not_mutate_domain_state` (snapshot kill-switch/positions/ledger/reconciliation rows before+after and assert byte-identical), `test_dry_run_cannot_be_disabled`, `test_only_requested_checks_run`, `test_audit_records_scope_checks_mismatch_count_duration`.
- Commit: `feat(ws2): read-only scoped reconciliation diagnostics`

---

## Task 15: `purp-admin` CLI

**Files:**
- Create: `tools/purp_admin/__init__.py`, `__main__.py`, `client.py`, `credentials.py`, `commands/*.py`
- Test: `apps/api/app/tests/test_purp_admin_cli.py` (or `tools/purp_admin/tests/`, matching repo convention — confirm first)

**Interfaces:**
- Consumes: the WS2 endpoints via HTTP; OS keychain via `keyring`.
- Produces: `purp-admin` command tree — `login`, `logout`, `agent pause|resume`, `deposits open|close`, `vault close-only set|clear`, `key revoke|revoke-all`, `market disable|enable`, `paper-trading disable|enable`, `deposits-global disable|enable`, `withdrawals-global disable|enable`, `agent under-review mark|clear`, `vault nav-recalculate`, `reconcile`.

- [ ] **Step 1: Write the failing tests**

```python
def test_login_starts_loopback_on_127_0_0_1_only(): ...        # never 0.0.0.0
def test_login_uses_random_port_and_random_state(): ...
def test_pkce_verifier_is_s256_and_never_logged(): ...
def test_token_persisted_only_via_os_keychain(monkeypatch): ...
def test_no_plaintext_fallback_when_keychain_unavailable(monkeypatch):
    """Persistent login FAILS CLOSED; nothing is written to disk."""
def test_one_shot_memory_only_mode_does_not_persist(monkeypatch): ...
def test_logout_deletes_local_credential_and_revokes_server_session(): ...
def test_machine_token_never_written_to_human_credential_store(monkeypatch): ...
def test_state_changing_command_requires_reason_and_confirm(): ...
def test_non_interactive_requires_confirm_flag(): ...
def test_preview_prints_target_change_environment_principal(): ...
def test_production_refused_without_explicit_production_flag(): ...
def test_irreversible_commands_are_labelled(): ...              # key revoke / revoke-all
def test_output_never_contains_tokens_or_secrets(): ...
def test_json_output_includes_request_id_audit_event_id_final_state(): ...
def test_idempotency_key_auto_generated_and_overridable(): ...
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd apps/api && python -m pytest -q app/tests/test_purp_admin_cli.py`
Expected: FAIL — package absent.

- [ ] **Step 3: Implement the CLI**

`credentials.py` wraps `keyring` with **no plaintext fallback** (raise a clear error when the backend is unavailable, unless `--one-shot` memory-only is used). `client.py` sends `Idempotency-Key`, `reason`, `confirm`. `__main__.py` builds the command tree, prints the pre-confirmation preview, and refuses production without the explicit flag. Add `keyring` to `apps/api/requirements.txt` only if not already present (verify first).

- [ ] **Step 4: Run to verify they pass**

Run: `cd apps/api && python -m pytest -q app/tests/test_purp_admin_cli.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tools/purp_admin apps/api/app/tests/test_purp_admin_cli.py apps/api/requirements.txt
git commit -m "feat(ws2): internal purp-admin CLI with keychain-only credential storage"
```

---

## Task 16: WS2 closeout — forbidden-access matrix, OpenAPI, docs, full suite

**Files:**
- Create: `apps/api/app/tests/test_ws2_forbidden_admin_access.py`
- Create: `docs/v1/admin-controls.md`, `docs/v1/phase6-ws2-verification.md`
- Regenerate: `openapi/openapi.json`

- [ ] **Step 1: Write the forbidden-access matrix**

For **every** WS2 admin endpoint (enumerate them by walking the app's routes so the test cannot drift), assert a runtime agent credential and a wallet `UserSession` are both denied (401/403), extending WS1's `test_v1_forbidden_capabilities.py`.

```python
def test_every_admin_endpoint_denies_runtime_credential(client): ...
def test_every_admin_endpoint_denies_wallet_session(client): ...
def test_admin_endpoint_enumeration_is_non_empty(client): ...   # guard against a vacuous sweep
```

- [ ] **Step 2: Run it**

Run: `cd apps/api && python -m pytest -q app/tests/test_ws2_forbidden_admin_access.py`
Expected: PASS. Any 2xx is a **Critical** finding — stop and report.

- [ ] **Step 3: Regenerate and check the contract**

Run: `cd .. && python scripts/export_openapi.py && python scripts/export_openapi.py --check`
Then: `cd ../purp-app && npm run api:check`
Expected: export current; frontend synchronized (WS2 adds admin paths only — no frontend consumption).

- [ ] **Step 4: Write `docs/v1/admin-controls.md`**

The 14-control operator reference: endpoint, CLI command, precondition, effect, reversibility, audit event, and the login/credential procedure. Note plainly which controls are irreversible.

- [ ] **Step 5: Run the single full backend suite (bounded policy — only when zero Critical/Important remain open)**

Run: `cd apps/api && python -m pytest -q`
Expected: all prior tests plus WS2's pass. Record the exact observed counts from this one complete run (do not infer).

- [ ] **Step 6: Write `docs/v1/phase6-ws2-verification.md`**

Per-task evidence tagged by category, the observed full-suite counts, the migration test matrix results, and the UNVERIFIED ledger (cross-platform keychain; live browser wallet round-trip; PostgreSQL runtime migration execution; Cloudflare/CI).

- [ ] **Step 7: Commit**

```bash
git add apps/api/app/tests/test_ws2_forbidden_admin_access.py docs/v1/admin-controls.md docs/v1/phase6-ws2-verification.md openapi/openapi.json
git commit -m "docs(ws2): admin-controls reference + WS2 verification evidence"
```

---

## Self-review (planner)

**Spec coverage:** §2 three dependencies + retired ambiguous path → Task 3 ✓ · §2.3 token format/pepper/indexed lookup → Task 2 ✓ · §2.5 denial tests → Task 3 ✓ · §3 login state machine (S256, redirect validation, single-use, rate limits, bridge never sees token) → Task 4 ✓ · §4 CLI location + keychain-only → Task 15 ✓ · §5 all 14 controls incl. every paired reverse → Tasks 6–14 ✓ · §6 operational effects → Tasks 6,7,8,10,12 ✓ · §7 read-only reconciliation + discriminated schema → Task 14 ✓ · §8 atomic sequence → Task 5 (+ every control task's shared cases) ✓ · §9 migrations + full test matrix → Task 1 ✓ · §10 acceptance 10 (no runtime access) → Task 16 ✓ · bounded verification → Task 16 Step 5 ✓.

**Placeholder scan:** no TBD/TODO. Control tasks intentionally share one steps-shape and one interfaces block (the framework is a real consumed interface, not copied logic); each control task still names its own endpoints, effects, audit events, and explicit test names. Two verify-first instructions remain deliberate (exact `__tablename__` values in Task 1; CLI test-location convention in Task 15) because guessing them would be worse than checking.

**Type consistency:** `AdminPrincipal`, `AdminControlRequest`, `execute_admin_control`, `AdminControlResult`, `generate_admin_token`/`parse_admin_token`/`resolve_admin_session`/`mint_admin_session`, `validate_reason`, `validate_loopback_redirect`, revision id `ws2admin0001` (`down_revision="2f6c8a1d9e40"`) — used consistently across tasks.
