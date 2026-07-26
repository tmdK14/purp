# Phase 6 WS1 — Security Review & Forbidden Capabilities Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete the Phase 6 security audit deliverable, add explicit forbidden-capability tests, and land the low-risk hardening the audit surfaced (constant-time admin compare, global body-size cap, security-response headers backend + committed frontend `_headers`, session logout/revocation, dependency floor).

**Architecture:** Backend is FastAPI (`purp/apps/api/app`). All fixes are additive middleware / endpoints / tests plus one dependency floor and one docs artifact. The frontend (`purp-app`) gains a build-generated `out/_headers` artifact and a logout affordance consuming the new endpoint. No behavior of existing paper/vault flows changes.

**Tech Stack:** Python 3.11+, FastAPI, SQLModel, pytest (backend); Next.js 14 static export, Vitest (frontend).

## Global Constraints

- **Scope:** local build + verify, no deploy. Nothing is pushed, published, deployed, merged, or tagged (verbatim from master design §0).
- **Bounded verification (master design §0b):** focused tests during tasks; **one** backend full suite at workstream end; no full suite while a Critical/Important finding is open; infra-only commands are syntax-validated, not repeatedly attempted.
- **Evidence categories:** every claim tagged IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Repos & heads:** backend `purp` @ `e0e1d59` (branch `codex/v2-runtime-sdk-impl`); frontend `purp-app` @ `c55df9e` (branch `codex/v2-developer-onboarding`). Work in the existing worktrees under `.worktrees/phase2/`.
- **Backend test command:** from `purp/apps/api`, `python -m pytest -q <path>`. **No `pyproject.toml`** — pytest runs with defaults from `apps/api`.
- **OpenAPI:** any contract change (Task 5) requires regenerating `purp/openapi/openapi.json` via `python scripts/export_openapi.py` and re-running the frontend `api:check`.
- **Audit result driving this plan:** 0 Critical, 0 High. Fixes here are 3 Medium (M1/M2/M3) + CSP headers + dep floor. The EIP-712 signature-domain item is **deferred and documented** (owner decision 2026-07-25), not implemented.
- **Money-computation rule (carried):** the browser computes no money; server is the source of truth.

---

## File structure

**Backend (`purp/apps/api/app`)**
- Modify `services/auth.py` — M3 constant-time compare (`:102`); add `revoke_session` / `revoke_all_sessions` helpers.
- Modify `v1/routes.py` — M3 constant-time compare (`:163`).
- Modify `config.py` — add `max_request_bytes`, `security_hsts_enabled`.
- Modify `main.py` — add body-size-cap middleware + security-headers middleware (near existing middleware block ~398–521).
- Modify `api/routes_auth.py` — add `POST /auth/logout`, `POST /auth/logout-all`.
- Create `tests/test_v1_forbidden_capabilities.py` — the 11-assertion matrix.
- Create `tests/test_security_hardening.py` — M2/M3/headers tests.
- Create `tests/test_auth_logout.py` — M1 tests.
- Modify `requirements.txt` — floor `python-multipart>=0.0.18`.
- Create `docs/v1/security-review.md` — the 29-item audit + remediation status.
- Regenerate `openapi/openapi.json` (Task 5).

**Frontend (`purp-app`)**
- Create `scripts/generate-headers.mjs` — writes `out/_headers` from `NEXT_PUBLIC_API_BASE_URL`.
- Create `scripts/check-headers.mjs` — asserts `out/_headers` exists with required directives.
- Modify `package.json` — wire generate+check into build.
- Regenerate `lib/generated/*` + add a logout action in the wallet/session code (`lib/wallet.ts` / session store) and a UI affordance.

---

## Task 1: Forbidden-capability test matrix (Step 2 — 11 assertions)

**Files:**
- Create: `apps/api/app/tests/test_v1_forbidden_capabilities.py`

**Interfaces:**
- Consumes: `app.v1.credentials.FORBIDDEN_RUNTIME_SCOPES` (frozenset: `withdraw, transfer, vault:admin, risk:increase, key:create, key:rotate, fee:update, owner:update`), `generate_agent_key`, `PepperRegistry`; the TestClient harness pattern from `tests/test_v2_runtime_auth.py` (in-memory SQLite engine, `runtime_headers`, `Bearer` credential).
- Produces: nothing consumed later; this is the WS1 acceptance-#2 evidence.

Two layers: (A) the scope denylist cannot be minted; (B) a legitimately-scoped runtime Bearer is rejected (401/403) at each privileged route.

- [ ] **Step 1: Write the failing tests**

Model the fixture on `tests/test_v2_runtime_auth.py` (copy its `client` fixture, `runtime_headers`, and seed helpers — repeat, do not import test internals). Then add:

```python
import pytest
from app.v1.credentials import FORBIDDEN_RUNTIME_SCOPES, CANONICAL_RUNTIME_SCOPES  # ALLOWED = the canonical set at credentials.py:26-38

# --- Layer A: forbidden scopes are un-mintable / disjoint from allowed ---

def test_forbidden_scopes_are_disjoint_from_allowed():
    assert FORBIDDEN_RUNTIME_SCOPES.isdisjoint(CANONICAL_RUNTIME_SCOPES)

@pytest.mark.parametrize("scope", sorted(FORBIDDEN_RUNTIME_SCOPES))
def test_forbidden_scope_is_never_grantable(scope):
    # The scope-validation path (runtime_auth.require_runtime_scope / credential issue)
    # must never accept a forbidden scope. Assert it is not in the grantable set.
    assert scope not in CANONICAL_RUNTIME_SCOPES

# --- Layer B: a valid runtime credential is denied at each privileged endpoint ---
# Build ONE legitimately-scoped runtime credential via the fixture, then attempt each
# forbidden capability and assert 401 or 403 (never 2xx).

FORBIDDEN_ENDPOINTS = [
    # (method, path_template, capability)
    ("POST", "/v1/vaults/{vault_id}/withdrawals", "withdraw"),
    ("POST", "/v1/vaults/{vault_id}/deposits", "transfer/deposit-as-agent"),
    ("POST", "/v1/agents/{agent_id}/keys", "create keys"),
    ("POST", "/v1/agents/{agent_id}/keys/rotate", "rotate keys"),          # confirm exact path in routes.py
    ("POST", "/v1/admin/paper-grants", "admin endpoint"),                   # v1/routes.py:1016
    ("POST", "/jobs/collect-once", "ops/admin endpoint"),                   # main.py jobs
]

@pytest.mark.parametrize("method,path,cap", FORBIDDEN_ENDPOINTS)
def test_runtime_credential_denied_on_privileged_endpoint(client, seeded_runtime_cred, method, path, cap):
    cred, agent_id, vault_id = seeded_runtime_cred
    url = path.format(agent_id=agent_id, vault_id=vault_id)
    resp = client.request(method, url, headers=runtime_headers(cred), json={})
    assert resp.status_code in (401, 403), f"{cap}: expected denial, got {resp.status_code}"
```

Add explicit single-purpose tests (not just the table) for the 11 named capabilities so the acceptance maps 1:1 — withdraw, transfer, change vault ownership (`owner:update`/`vault:admin`), increase risk limits (`risk:increase`; note `/v1/runtime/risk-limits` is GET-only — assert no runtime write path exists), change fees (`fee:update`), rotate keys, create keys, modify another agent (seed a *second* owner's agent and assert cross-agent 403/404), read private investor data (assert runtime Bearer → 401/403 on an investor-only read), enable live mode (assert runtime cannot flip `restricted_live_enabled`/`public_live_enabled` — no runtime route sets flags; `set_feature_override` is admin-only), access admin endpoints.

- [ ] **Step 2: Run tests to verify they fail** (endpoints/paths may need path corrections)

Run: `cd apps/api && python -m pytest app/tests/test_v1_forbidden_capabilities.py -v`
Expected: collection succeeds; any failing assertion indicates either a real gap (STOP — that is a Critical finding) or a wrong path template (fix the path from `v1/routes.py`). First verify each path exists via `grep -n '"/v1/...' app/v1/routes.py app/v1/investor_routes.py`.

- [ ] **Step 3: Correct path templates to real routes**

For each endpoint, confirm the exact registered path (grep the route files). Where a capability has *no* runtime-reachable route at all (e.g. fee update), assert that via the scope layer (A) plus the nearest owner/admin route returning 401/403 for the runtime Bearer. Do not invent routes.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_v1_forbidden_capabilities.py -v`
Expected: PASS, all 11 capabilities covered. If any privileged endpoint returns 2xx to a runtime credential, that is a **Critical** finding — halt WS1, report, and fix before proceeding (per §0b, no full suite while a Critical is open).

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/tests/test_v1_forbidden_capabilities.py
git commit -m "test(v1): explicit forbidden-capability matrix for runtime credentials"
```

---

## Task 2: M3 — constant-time admin-token comparison

**Files:**
- Modify: `apps/api/app/services/auth.py:102`
- Modify: `apps/api/app/v1/routes.py:163`
- Test: `apps/api/app/tests/test_security_hardening.py`

**Interfaces:**
- Consumes: `settings.admin_token`. Produces: unchanged `Principal` behavior (correct token → `is_admin=True`; wrong/empty → not admin).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_security_hardening.py
import hmac, inspect
from app.services import auth as auth_mod

def test_admin_token_compared_constant_time():
    src = inspect.getsource(auth_mod.require_principal)
    assert "compare_digest" in src, "admin token must use hmac.compare_digest"
    assert "== settings.admin_token" not in src, "must not use == for admin token"

def test_admin_token_behavior_preserved(client, monkeypatch):
    # correct token authorizes; wrong token does not; empty configured token never authorizes
    ...
```

(Use a TestClient fixture; assert a request with the correct `X-Admin-Token` reaches an admin-only route and a wrong one gets 401/403; when `settings.admin_token=""`, even an empty header must not become admin.)

- [ ] **Step 2: Run to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k admin -v`
Expected: FAIL (`compare_digest` absent).

- [ ] **Step 3: Apply the fix (both sites)**

`services/auth.py:102` — replace:
```python
    if settings.admin_token and x_admin_token == settings.admin_token:
```
with:
```python
    if (
        settings.admin_token
        and x_admin_token
        and hmac.compare_digest(x_admin_token, settings.admin_token)
    ):
```
Add `import hmac` at top if absent. Apply the identical change at `v1/routes.py:163` (confirm the exact expression there first).

- [ ] **Step 4: Run to verify it passes**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k admin -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/services/auth.py apps/api/app/v1/routes.py apps/api/app/tests/test_security_hardening.py
git commit -m "fix(security): constant-time admin-token comparison (M3)"
```

---

## Task 3: M2 — global request body-size cap

**Files:**
- Modify: `apps/api/app/config.py` (add `max_request_bytes: int = 2 * 1024 * 1024`, env `PURP_MAX_REQUEST_BYTES`)
- Modify: `apps/api/app/main.py` (add middleware; model on the runtime size-guard at `main.py:424-463`)
- Test: `apps/api/app/tests/test_security_hardening.py`

**Interfaces:**
- Consumes: `settings.max_request_bytes`. Produces: mutating requests (POST/PUT/PATCH) with body over the cap → HTTP 413 before validation. The stricter runtime 1 MiB guard (`_MAX_RUNTIME_REQUEST_BYTES`) stays.

- [ ] **Step 1: Write the failing test**

```python
def test_oversized_body_rejected_globally(client):
    big = b"x" * (2 * 1024 * 1024 + 1)
    resp = client.post("/auth/nonce", data=big, headers={"content-type": "application/json"})
    assert resp.status_code == 413

def test_normal_body_accepted(client):
    resp = client.post("/auth/nonce", json={"address": "0x" + "a"*40})
    assert resp.status_code != 413
```

- [ ] **Step 2: Run to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k body -v`
Expected: FAIL (413 not returned; oversized body accepted).

- [ ] **Step 3: Implement the middleware**

Add near the existing middleware block in `main.py` (a global guard; check `Content-Length` when present and stream-count otherwise, returning 413). Reuse the pattern already proven for runtime at `main.py:424-463` but scoped to all mutating methods and using `settings.max_request_bytes`. Return the project's standard error envelope shape (match the runtime guard's response).

- [ ] **Step 4: Run to verify it passes**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k body -v`
Expected: PASS. Also run the runtime-size test to confirm no regression: `python -m pytest app/tests/ -k "size or runtime_request" -q`.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/config.py apps/api/app/main.py apps/api/app/tests/test_security_hardening.py
git commit -m "fix(security): global request body-size cap outside runtime paths (M2)"
```

---

## Task 4: Backend security-response headers (audit item 23)

**Files:**
- Modify: `apps/api/app/config.py` (add `security_hsts_enabled: bool = False`)
- Modify: `apps/api/app/main.py` (response-header middleware)
- Test: `apps/api/app/tests/test_security_hardening.py`

**Interfaces:**
- Produces: every response (including 4xx/5xx) carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy: geolocation=(), microphone=(), camera=()`, `X-Frame-Options: DENY`, and a conservative API CSP `default-src 'none'; frame-ancestors 'none'`. HSTS added only when `security_hsts_enabled`.

- [ ] **Step 1: Write the failing test**

```python
def test_security_headers_on_success(client):
    r = client.get("/health")  # or any 200 route
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "geolocation=()" in r.headers["permissions-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]

def test_security_headers_on_error(client):
    r = client.get("/v1/agents/does-not-exist")
    assert r.headers["x-content-type-options"] == "nosniff"  # present on errors too
```

- [ ] **Step 2: Run to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k headers -v`
Expected: FAIL (headers absent).

- [ ] **Step 3: Implement the response-header middleware**

Add a `@app.middleware("http")` that sets the headers on the returned `response` (so it covers error responses). Set HSTS (`Strict-Transport-Security: max-age=63072000; includeSubDomains`) only when `settings.security_hsts_enabled`. Do NOT set a restrictive `script-src`/`style-src` here — this is a JSON API; the browser app's CSP lives in the frontend `_headers` (Task 6).

- [ ] **Step 4: Run to verify it passes**

Run: `cd apps/api && python -m pytest app/tests/test_security_hardening.py -k headers -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/config.py apps/api/app/main.py apps/api/app/tests/test_security_hardening.py
git commit -m "feat(security): security-response-header middleware (audit item 23)"
```

---

## Task 5: M1 — session logout / revocation (backend)

**Files:**
- Modify: `apps/api/app/services/auth.py` (add `revoke_session(session, session_id)` and `revoke_all_sessions(session, address)`)
- Modify: `apps/api/app/api/routes_auth.py` (add `POST /auth/logout`, `POST /auth/logout-all`)
- Test: `apps/api/app/tests/test_auth_logout.py`
- Regenerate: `purp/openapi/openapi.json`

**Interfaces:**
- Consumes: `require_wallet_principal` (returns `Principal` with `session_id`), `UserSession` model, `_now()`.
- Produces: `POST /auth/logout` → 204, sets `revoked_at` on the current session; `POST /auth/logout-all` → 204, revokes all of the caller's sessions. After either, the token is rejected with 401 (existing check at `services/auth.py:108`).

- [ ] **Step 1: Write the failing test**

```python
def test_logout_revokes_current_session(client, wallet_session_token):
    h = {"Authorization": f"Bearer {wallet_session_token}"}
    assert client.get("/auth/me", headers=h).status_code == 200
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/auth/me", headers=h).status_code == 401  # revoked

def test_logout_all_revokes_every_session(client, two_sessions_same_wallet):
    t1, t2 = two_sessions_same_wallet
    assert client.post("/auth/logout-all", headers={"Authorization": f"Bearer {t1}"}).status_code == 204
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {t2}"}).status_code == 401

def test_logout_requires_wallet_session(client):
    assert client.post("/auth/logout").status_code == 401
```

- [ ] **Step 2: Run to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_auth_logout.py -v`
Expected: FAIL (404 — routes don't exist).

- [ ] **Step 3: Implement service helpers + routes**

In `services/auth.py`:
```python
def revoke_session(session: Session, session_id: str) -> None:
    rec = session.get(UserSession, session_id)
    if rec is not None and rec.revoked_at is None:
        rec.revoked_at = _now()
        session.add(rec); session.commit()

def revoke_all_sessions(session: Session, address: str) -> int:
    rows = session.exec(select(UserSession).where(
        UserSession.address == address, UserSession.revoked_at.is_(None))).all()
    for rec in rows:
        rec.revoked_at = _now(); session.add(rec)
    session.commit()
    return len(rows)
```
In `routes_auth.py` add the two endpoints, each `Depends(require_wallet_principal)`, calling the helpers with `principal.session_id` / `principal.address`, writing an audit event, returning `Response(status_code=204)`.

- [ ] **Step 4: Run to verify it passes**

Run: `cd apps/api && python -m pytest app/tests/test_auth_logout.py -v`
Expected: PASS.

- [ ] **Step 5: Regenerate OpenAPI + verify**

Run: `cd purp && python scripts/export_openapi.py && git diff --stat openapi/openapi.json`
Expected: the two new `/auth/logout*` paths appear. Then confirm the export `--check` is clean if the script supports it.

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/services/auth.py apps/api/app/api/routes_auth.py apps/api/app/tests/test_auth_logout.py openapi/openapi.json
git commit -m "feat(auth): session logout + revoke-all (M1); regen OpenAPI"
```

---

## Task 6: Frontend `_headers` artifact + build verification (WS1 binding)

**Repo:** `purp-app`

**Files:**
- Create: `scripts/generate-headers.mjs`
- Create: `scripts/check-headers.mjs`
- Modify: `package.json` (build wiring)
- Test: verify `out/_headers` in the preview browser (console CSP-violation loop)

**Interfaces:**
- Produces: `out/_headers` (Cloudflare Pages format) with CSP + `X-Content-Type-Options: nosniff` + `Referrer-Policy` + `Permissions-Policy` + `frame-ancestors 'none'` + cache rules. `connect-src` is generated from `NEXT_PUBLIC_API_BASE_URL` (+ known staging/prod origins) since the static export cannot interpolate env at runtime.

- [ ] **Step 1: Write `scripts/generate-headers.mjs`**

Reads `process.env.NEXT_PUBLIC_API_BASE_URL` (fallback `http://localhost:8000`), derives the origin, and writes `out/_headers`:
```
/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Permissions-Policy: geolocation=(), microphone=(), camera=()
  Content-Security-Policy: default-src 'self'; connect-src 'self' <API_ORIGIN>; img-src 'self' data:; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'
```
(Document why `style-src 'unsafe-inline'` is currently required by Next static export; no `unsafe-inline`/`unsafe-eval` in `script-src`.)

- [ ] **Step 2: Write `scripts/check-headers.mjs`**

Asserts `out/_headers` exists and contains `Content-Security-Policy`, `X-Content-Type-Options`, and `frame-ancestors 'none'`; exits non-zero otherwise.

- [ ] **Step 3: Wire into build**

`package.json`: `"build": "next build && node scripts/generate-headers.mjs && node scripts/check-headers.mjs"`. Keep `analyze` consistent.

- [ ] **Step 4: Build and verify the artifact exists**

Run: `cd purp-app && npm run build`
Expected: build succeeds; `out/_headers` present; `check-headers.mjs` passes.

- [ ] **Step 5: Verify CSP in the preview browser (empirical tighten loop)**

Serve `out/` (static) and load `/` and `/agent` in the preview; `read_console_messages` for `Content-Security-Policy` violations. If any legitimate resource is blocked, widen the specific directive minimally (never add `unsafe-*` to `script-src`) and rebuild. Record the final CSP and that zero violations remain. Evidence: **IMPLEMENTED**; whether Cloudflare applies `_headers` is **UNVERIFIED**.

- [ ] **Step 6: Commit**

```bash
git add scripts/generate-headers.mjs scripts/check-headers.mjs package.json
git commit -m "feat(security): build-generated out/_headers (CSP + security headers)"
```

---

## Task 7: Frontend logout wiring (consumes M1)

**Repo:** `purp-app`

**Files:**
- Regenerate: `lib/generated/*` against the updated backend OpenAPI (`npm run api:check` / the generate script)
- Modify: session/wallet code (`lib/wallet.ts` or the session store) — add `logout()` calling `POST /auth/logout`, then clear local session state
- Modify: a header/menu component — add a "Disconnect / Log out" affordance
- Test: `test/*.test.ts` (unit) + preview verification

**Interfaces:**
- Consumes: backend `POST /auth/logout` (204). Produces: user-visible logout that revokes server-side and clears client session.

- [ ] **Step 1: Regenerate the client & confirm the new path exists**

Run: `cd purp-app && npm run api:check` (points at the updated `openapi.json`).
Expected: generated schema includes `/auth/logout`.

- [ ] **Step 2: Write the failing unit test** for `logout()` (mock fetch; assert it POSTs `/auth/logout` and clears stored session). Run → FAIL.

- [ ] **Step 3: Implement `logout()` + UI affordance.**

- [ ] **Step 4: Run unit tests** → PASS. Then preview: log in (local backend), click logout, confirm `/auth/me` now 401 via `read_network_requests`.

- [ ] **Step 5: Commit**

```bash
git add lib components test
git commit -m "feat(auth): logout affordance consuming POST /auth/logout"
```

---

## Task 8: Dependency floor — `python-multipart` (audit item 29)

**Files:**
- Modify: `apps/api/requirements.txt`

- [ ] **Step 1: Bump the floor**

Change `python-multipart>=0.0.9` → `python-multipart>=0.0.18` (past CVE-2024-53981). Do not add a lockfile in this task (documented as a recommendation in Task 9).

- [ ] **Step 2: Verify install resolves (no network install required if already satisfied)**

Run: `cd apps/api && python -c "import multipart, importlib.metadata as m; print(m.version('python-multipart'))"`
Expected: installed version ≥ 0.0.18 (report actual). If lower, note it as **DOCUMENTED** (upgrade needed) rather than forcing a network install.

- [ ] **Step 3: Commit**

```bash
git add apps/api/requirements.txt
git commit -m "chore(security): floor python-multipart at >=0.0.18 (CVE-2024-53981)"
```

---

## Task 9: `docs/v1/security-review.md` (Step 1 — acceptance #1)

**Files:**
- Create: `apps/api/../../docs/v1/security-review.md` (i.e. `purp/docs/v1/security-review.md`)

- [ ] **Step 1: Write the review** covering all 29 audited items with: the findings table (status / evidence `file:line` / severity / impact / fix), the explicit statement **0 Critical / 0 High**, and a **Remediation status** section tagging each item per the evidence categories:
  - M1 logout/revocation — **LOCALLY EXECUTED** (Task 5/7).
  - M2 body-size cap — **LOCALLY EXECUTED** (Task 3).
  - M3 constant-time admin compare — **LOCALLY EXECUTED** (Task 2).
  - Security headers backend + frontend `_headers` — **IMPLEMENTED / LOCALLY EXECUTED**; Cloudflare application **UNVERIFIED**.
  - `python-multipart` floor — **IMPLEMENTED**; full dependency lockfile — **DOCUMENTED** (recommended, deferred).
  - Signature domain → EIP-712/chainId — **DOCUMENTED** deferred Low finding, with owner rationale (cross-repo wallet-scheme change; scheduled for a dedicated task).
  - Logging redaction of `print()` calls — **DOCUMENTED**, handed to WS3 (structured logging).
- [ ] **Step 2: Add the forbidden-capability matrix summary** (Task 1) as acceptance-#2 evidence with the 11 capabilities and their denial mechanism (scope denylist + endpoint 401/403).
- [ ] **Step 3: Commit**

```bash
git add docs/v1/security-review.md
git commit -m "docs(v1): security review (29 items, 0 crit/0 high, remediation status)"
```

---

## Task 10: WS1 workstream verification (bounded-policy full suite + freeze prep)

**Interfaces:** consumes all prior tasks. Produces the WS1 evidence bundle.

- [ ] **Step 1 (only when no Critical/Important finding is open):** run the **one** backend full suite.

Run: `cd apps/api && python -m pytest -q`
Expected: all prior Phase-5 tests (1674+ passed, 1 skipped) plus the new WS1 tests pass. Record the count.

- [ ] **Step 2: OpenAPI + frontend contract check.**

Run: `cd purp && python scripts/export_openapi.py --check` (or export + `git diff --exit-code openapi/openapi.json`); then `cd purp-app && npm run api:check` and `npm run build`.
Expected: OpenAPI clean/committed; frontend api:check clean; `out/_headers` present.

- [ ] **Step 3: Write the WS1 verification note** (`docs/v1/phase6-ws1-verification.md`) with executed evidence tagged by category and the UNVERIFIED ledger (Cloudflare header application; PostgreSQL; CI runners).

- [ ] **Step 4: Commit + hand off to independent review.**

```bash
git add docs/v1/phase6-ws1-verification.md
git commit -m "docs(v1): WS1 verification evidence"
```

Then request independent whole-workstream review (per subagent-driven-development) before WS1 freeze.

---

## Self-review (planner)

**Spec coverage (master design WS1):**
- security-review.md (29 items) → Task 9 ✓
- Fix Critical/High → none exist; Mediums M1/M2/M3 + CSP + dep floor → Tasks 2,3,4,5,7,8 ✓
- Frontend `_headers` build-verified → Task 6 ✓
- Forbidden-capability matrix (11) → Task 1 ✓
- Bounded verification (one full suite at end) → Task 10 ✓
- Evidence categories → Tasks 6,8,9,10 ✓
- EIP-712 deferred+documented → Task 9 ✓

**Placeholder scan:** test bodies for Tasks 2/3/5 give the assertion shape with real signatures; the fixture pattern is delegated to the existing `test_v2_runtime_auth.py` harness (repeat, don't import) — acceptable since that file is the concrete model. Path templates in Task 1 are marked "confirm exact path" because the implementer must verify each against the route files (real routes exist; only the exact string is verified at implementation).

**Type consistency:** `revoke_session`/`revoke_all_sessions`, `max_request_bytes`, `security_hsts_enabled`, `FORBIDDEN_RUNTIME_SCOPES`/`CANONICAL_RUNTIME_SCOPES` used consistently across tasks.
