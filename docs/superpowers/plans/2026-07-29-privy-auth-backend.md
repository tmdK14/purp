# Privy Auth — Backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Privy hybrid login path to the FastAPI backend: verify a Privy access token + identity token, confirm the signed EVM wallet is a linked wallet of that Privy DID, bind one primary wallet per Privy identity, and mint the existing opaque Purp session — leaving every existing auth surface and ownership model unchanged.

**Architecture:** A new stateless verification module (`app/services/privy.py`) verifies both Privy ES256 JWTs locally against a static dashboard verification key. A new exchange orchestration module (`app/services/privy_exchange.py`) reuses the existing nonce/EIP-191 verification and opaque-session mint from `app/services/auth.py`, wrapped in a single serialized transaction that resolves the primary-wallet binding without poisoning the transaction. A new route `POST /auth/privy/exchange` is added to the existing `routes_auth.py` behind a feature flag. Legacy `/auth/verify`, `/auth/logout`, `require_principal`, and `Principal` are untouched.

**Tech Stack:** FastAPI, SQLModel/SQLAlchemy, Alembic, pytest; Privy token verification via a maintained Python JWT library (final choice gated on Task 0 spike; candidate: `PyJWT[crypto]`).

## Global Constraints

- No owner_address migration.
- No Privy DID conversion of existing ownership.
- No wallet switching (V1).
- No execution-key / custody changes (`app/services/execution.py`, `PURP_EXECUTION_KEY_*` untouched).
- No delegated Privy wallets, authorization-key wallets, or server-controlled Privy signing.
- No live-trading flag changes.
- No token logging (never log Privy access/identity tokens or the verification key/app secret).
- No access/identity-token persistence.
- No automatic legacy fallback.
- Accept only ES256 Privy tokens.
- Reuse the existing opaque Purp session (`user_sessions`) and keep `require_principal`/`Principal` unchanged.
- **Reuse existing auth primitives (no duplication).** EIP-191 recovery, opaque-token generation, and `UserSession` construction MUST come from shared **no-commit** helpers in `app/services/auth.py`, used by BOTH legacy `/auth/verify` and the new exchange. Preserve every existing session field, default (`scopes = "account:read,account:trade"`), expiry (`auth_session_ttl_hours`), hashing (`_hash` = bare SHA-256, unchanged), and audit behavior.
- **Mirror the existing auth-mutation rate limiter.** `/auth/privy/exchange` is a POST, so it is already covered by the in-memory `mutation_rate_limit` middleware (`main.py`, `settings.mutation_rate_limit_per_minute`, default 30/min). Do not add a second limiter; add a 429 regression test proving the exchange path is limited.
- **Exact structured error contract** per design §5.1: `{ "error": <CODE>, "message": <generic> }` with codes `INVALID_REQUEST` (400), `AUTHENTICATION_FAILED` (401), `PRIMARY_WALLET_MISMATCH` (409), the existing limiter (429), `AUTH_SERVICE_UNAVAILABLE` (500/503). Never rely on FastAPI's default `{"detail": …}` body or a 422 for this endpoint.
- **Startup config validation.** `settings.validate_privy_config()` runs in the FastAPI `lifespan` startup (mirroring `validate_metrics_config`) so misconfiguration fails closed at boot when the flag is on.
- Legacy `POST /auth/verify` remains unchanged in behavior and deployed (it is re-plumbed onto the shared no-commit helpers with byte-identical outputs, proven by regression tests).

**Authoritative spec:** `apps/api/../../docs/superpowers/specs/2026-07-29-privy-auth-integration-design.md`. The design commit `1955399b0ab78a7bc64ec7273fb47ed7722e7023` is **cherry-picked onto this implementation branch**, so the approved design travels with the code and is available in-tree to every implementer (no need to check out `docs/privy-auth-integration`). Implementation branch: `feat/privy-auth-backend` (based on `origin/main` = `dfe203247f4a5161eda89200b556e5872c0506a3`; design doc cherry-picked from `docs/privy-auth-integration` = `1955399b0ab78a7bc64ec7273fb47ed7722e7023`).

---

## File Structure

| File | Create/Modify | Responsibility |
|------|---------------|----------------|
| `apps/api/docs/privy-spike-report.md` | Create (Task 0) | Spike results: library+version, claim checks, redacted proof. No secrets. |
| `apps/api/requirements.txt` | Modify | Pin the JWT library chosen by the spike. |
| `apps/api/app/config.py` | Modify (~line 125-128) | Add Privy settings + validation + redaction. |
| `apps/api/app/models.py` | Modify (near `UserSession`, ~line 497) | Add `PrivyIdentity` SQLModel table. |
| `apps/api/alembic/versions/20260729_1200_privy_identities.py` | Create | Additive migration for `privy_identities`. |
| `apps/api/app/services/auth.py` | Modify (near `verify_signature`, L58-91) | Extract **no-commit** helpers (`load_valid_nonce`, `recover_signer`, `build_session_token`) reused by legacy `/auth/verify` AND the exchange. No behavior change to `/auth/verify`. |
| `apps/api/app/services/privy.py` | Create | Stateless ES256 verification (role-aware) + safe `linked_accounts` parsing. No DB. |
| `apps/api/app/services/privy_exchange.py` | Create | Exchange orchestration + transactional (dialect-specific `ON CONFLICT`/savepoint) primary-wallet binding, reusing the auth.py helpers. |
| `apps/api/app/services/privy_errors.py` | Create | `PrivyExchangeError(status, code)` + `{error, message}` mapping (structured contract §5.1). |
| `apps/api/app/schemas/__init__.py` | Modify (near `AuthVerifyRequest`, ~line 569) | Add `PrivyExchangeRequest`. |
| `apps/api/app/api/routes_auth.py` | Modify (after `/verify`, ~line 33) | Add `POST /auth/privy/exchange` with **manual body validation** (malformed body → 400 `INVALID_REQUEST`, never 422). |
| `apps/api/app/main.py` | Modify (CORS ~656-666; lifespan ~line 112; exception handlers ~423-452) | CORS: explicit **complete** header inventory incl. `idempotency-key` + `privy-id-token`; register `PrivyExchangeError` handler → `{error, message}`; call `settings.validate_privy_config()` in `lifespan`. |
| `apps/api/app/tests/test_privy_verify.py` | Create | Verification-service unit tests. |
| `apps/api/app/tests/test_privy_exchange.py` | Create | Exchange route + state-machine + race + txn tests. |
| `apps/api/app/tests/test_privy_identity_migration.py` | Create | Alembic upgrade/downgrade tests. |
| `apps/api/app/tests/conftest.py` | Modify | Add shared ES256 keypair + token-factory fixtures. |
| `apps/api/app/tests/test_auth.py` | Modify | Legacy `/auth/verify` + flag-off regression assertions. |

**Command conventions** (all backend commands run from `apps/api/`):
- Tests: `cd apps/api && python -m pytest app/tests/<file>::<test> -v`
- Migrations: `cd apps/api && alembic upgrade head` / `alembic downgrade -1` / `alembic heads`
- OpenAPI emit (for §7 sync check): `cd apps/api && python -c "import json,app.main as m; print(json.dumps(m.app.openapi()))" > /tmp/openapi.json`

---

## Task 0: Verification-key spike (BLOCKING GATE)

**Purpose:** Prove, against a real non-production Privy app, that the chosen Python JWT library imports the dashboard verification key and verifies real ES256 access + identity tokens with full claim validation, before any feature code is written. **If the spike fails, STOP — do not proceed.**

**Files:**
- Create: `apps/api/docs/privy-spike-report.md` (redacted results only)
- Scratch (do NOT commit): `apps/api/scripts/_privy_spike.py` (git-ignored; deleted before commit)

**Interfaces:**
- Produces: the confirmed JWT library name+version, and confirmation that `alg=ES256`, `iss=privy.io`, `aud=<app id>`, `exp`, `iat`, `sub` validate and DIDs match. Consumed by Task 1 (dependency pin) and Task 3 (verification code).

- [ ] **Step 1: Provision non-production Privy app + real tokens (manual, out-of-band)**

Using the target NON-PRODUCTION Privy app: enable identity tokens in the dashboard, export the verification key, and capture one real access token and one real identity token from a test login. Place them ONLY in a local shell env for this spike:
```bash
export PRIVY_APP_ID='<non-prod app id>'
export PRIVY_VERIFICATION_KEY="$(cat ./privy_verification_key.pem)"   # file is git-ignored
export SPIKE_ACCESS_TOKEN='<real access token>'
export SPIKE_IDENTITY_TOKEN='<real identity token>'
```
Add `privy_verification_key.pem`, `_privy_spike.py`, and `.env.spike` to `apps/api/.gitignore` before anything else.

- [ ] **Step 2: Write the spike script (candidate library: PyJWT)**

Create `apps/api/scripts/_privy_spike.py`:
```python
import json, os, sys
import jwt  # PyJWT
from jwt import PyJWKClient  # unused unless a JWKS is discovered; here we use the static key

APP_ID = os.environ["PRIVY_APP_ID"]
KEY = os.environ["PRIVY_VERIFICATION_KEY"]  # PEM public key from dashboard

def verify(token: str) -> dict:
    return jwt.decode(
        token, KEY,
        algorithms=["ES256"],            # ES256 ONLY
        audience=APP_ID,                 # aud must equal app id
        issuer="privy.io",               # iss must equal privy.io
        options={"require": ["exp", "iat", "sub", "aud", "iss"]},
    )

acc = verify(os.environ["SPIKE_ACCESS_TOKEN"])
idt = verify(os.environ["SPIKE_IDENTITY_TOKEN"])
assert acc["sub"] == idt["sub"], "DID mismatch between access and identity token"

# --- record the ACTUAL claim sets (keys only; NO values) so the verifier can enforce real markers ---
acc_keys = sorted(acc.keys()); idt_keys = sorted(idt.keys())
print("ACCESS_CLAIM_KEYS =", acc_keys)          # expect e.g. ['aud','exp','iat','iss','sid','sub']
print("IDENTITY_CLAIM_KEYS =", idt_keys)         # expect e.g. ['aud','custom_metadata','exp','iat','iss','linked_accounts','sub', maybe 'sid']
print("access_has_linked_accounts =", "linked_accounts" in acc)   # MUST be False (role marker)
print("access_has_sid =", "sid" in acc, " identity_has_sid =", "sid" in idt)
if "sid" in acc and "sid" in idt:
    print("sid_matches =", acc["sid"] == idt["sid"])              # if both present, must match
# token-confusion probes: verify() alone accepts either token; role separation is enforced by the verifier, not verify()
linked = json.loads(idt["linked_accounts"])  # stringified JSON array
assert isinstance(linked, list), "linked_accounts must decode to a JSON array"
eth = [a for a in linked if isinstance(a, dict) and a.get("type") == "wallet" and a.get("chain_type") == "ethereum"]
print("OK did=***redacted*** eth_linked_count=", len(eth), " lib=PyJWT", jwt.__version__)
```

**Record for Task 3:** the printed `ACCESS_CLAIM_KEYS` / `IDENTITY_CLAIM_KEYS`, whether `sid` is present on each token, and whether `sid` matches. The Task 3 verifier will (a) require the confirmed access-token markers (expect `sid`), (b) reject any token carrying `linked_accounts` in the **access** verifier (identity-token-confusion), (c) require `linked_accounts` only in the **identity** verifier, and (d) require `sid` equality across the two tokens when `sid` is present on both.

- [ ] **Step 3: Run the spike and confirm all checks**

Run: `cd apps/api && python scripts/_privy_spike.py`
Expected: prints `OK ... eth_linked_count=<n> lib=PyJWT <version>` with NO token/DID/key values leaked. Confirms: key imports, ES256-only verification, iss/aud/exp/iat/sub validated, DIDs match, `linked_accounts` parses only after verification.
If it raises `InvalidAlgorithmError`, `InvalidKeyError`, or any signature error → the key type/library assumption is wrong → **STOP** and record the failure.

- [ ] **Step 4: Try the fallback library only if PyJWT fails**

If PyJWT cannot import the key, repeat Step 2-3 with `python-jose[cryptography]` (`from jose import jwt as jose_jwt; jose_jwt.decode(token, KEY, algorithms=["ES256"], audience=APP_ID, issuer="privy.io")`). Record which library succeeded. Do NOT finalize the dependency until one passes.

- [ ] **Step 5: Write the redacted report and delete scratch**

Create `apps/api/docs/privy-spike-report.md` documenting: chosen library + exact version, key format observed (e.g. "PEM `BEGIN PUBLIC KEY`"), that ES256-only verification succeeded, all claims validated, DID match confirmed, ethereum-linked-wallet count parsed, and **the actual claim-key sets of the real access and identity tokens** (keys only — `ACCESS_CLAIM_KEYS`/`IDENTITY_CLAIM_KEYS`), whether `sid` is present on each and whether it matches, and confirmation that the access token does **not** carry `linked_accounts`. These recorded markers are what Task 3's role-aware verifier enforces. Include NO token, key, or DID values. Then:
```bash
rm apps/api/scripts/_privy_spike.py
```

- [ ] **Step 6: Commit the report only**

```bash
git add apps/api/docs/privy-spike-report.md apps/api/.gitignore
git commit -m "chore(privy): verification-key spike report (library + ES256 proof, redacted)"
```

---

## Task 1: Configuration

**Files:**
- Modify: `apps/api/app/config.py` (add settings after `auth_session_ttl_hours`, ~line 127)
- Modify: `apps/api/requirements.txt` (pin the Task 0 library)
- Test: `apps/api/app/tests/test_config.py` (extend)

**Interfaces:**
- Produces: `settings.privy_auth_enabled: bool`, `settings.privy_app_id: str`, `settings.privy_verification_key: str`, `settings.privy_identity_max_age_seconds: int`, `settings.privy_app_secret: str`, and `settings.validate_privy_config()`. Consumed by Tasks 3, 4, 6.

- [ ] **Step 1: Write the failing test**

```python
# app/tests/test_config.py (append)
from app.config import Settings

def test_privy_defaults_disabled():
    s = Settings()
    assert s.privy_auth_enabled is False
    assert s.privy_identity_max_age_seconds == 300

def test_privy_enabled_requires_app_id_and_key():
    import pytest
    with pytest.raises(ValueError):
        Settings(privy_auth_enabled=True, privy_app_id="", privy_verification_key="").validate_privy_config()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_config.py -k privy -v`
Expected: FAIL — `AttributeError: 'Settings' object has no attribute 'privy_auth_enabled'`.

- [ ] **Step 3: Add settings + validation (redaction-safe)**

```python
# app/config.py — inside Settings, after auth_session_ttl_hours
privy_auth_enabled: bool = False
privy_app_id: str = ""
privy_verification_key: str = ""          # dashboard PEM public key; NEVER logged
privy_identity_max_age_seconds: int = 300
privy_app_secret: str = ""                # only for optional REST fallback; NEVER logged

def validate_privy_config(self) -> None:
    if self.privy_auth_enabled and not (self.privy_app_id and self.privy_verification_key):
        raise ValueError("privy_auth_enabled requires privy_app_id and privy_verification_key")
```
Confirm the env prefix is `PURP_` (existing `model_config`), so envs are `PURP_PRIVY_AUTH_ENABLED`, `PURP_PRIVY_APP_ID`, `PURP_PRIVY_VERIFICATION_KEY`, `PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS`, `PURP_PRIVY_APP_SECRET`. (Note: `PRIVY_APP_ID`/`PRIVY_VERIFICATION_KEY` in the spec are the logical names; the concrete env names carry the `PURP_` prefix like all other settings. Document both in the rollout plan.)

If the repo has a settings-redaction/`__repr__` or a `/health`/debug dump, add `privy_verification_key` and `privy_app_secret` to its redaction list (grep for `admin_token` handling and mirror it).

- [ ] **Step 3b: Invoke config validation at application startup (fail-closed)**

Mirror the existing `validate_metrics_config(settings)` / `validate_database_config(settings)` pattern by calling `settings.validate_privy_config()` inside the FastAPI `lifespan` startup in `app/main.py` (alongside the other validators, ~L112), so that when `PURP_PRIVY_AUTH_ENABLED=true` but the app id / verification key are missing, the process refuses to boot rather than failing per-request. Add a startup test:
```python
# app/tests/test_config.py (append)
def test_startup_validates_privy(monkeypatch):
    import pytest
    from app.config import Settings
    s = Settings(privy_auth_enabled=True, privy_app_id="", privy_verification_key="")
    with pytest.raises(ValueError):
        s.validate_privy_config()   # the lifespan calls this; boot fails closed
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd apps/api && python -m pytest app/tests/test_config.py -k privy -v`
Expected: PASS.

- [ ] **Step 5: Pin the JWT library**

Add the Task 0-confirmed line to `apps/api/requirements.txt`, e.g. `PyJWT[crypto]==2.9.0` (use the exact version the spike recorded).

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/config.py apps/api/app/main.py apps/api/app/tests/test_config.py apps/api/requirements.txt
git commit -m "feat(privy): add Privy config settings + startup validation (disabled by default)"
```

---

## Task 2: Schema & migration (`PrivyIdentity`)

**Files:**
- Modify: `apps/api/app/models.py` (add after `UserSession`, ~line 497)
- Create: `apps/api/alembic/versions/20260729_1200_privy_identities.py`
- Test: `apps/api/app/tests/test_privy_identity_migration.py`

**Interfaces:**
- Produces: `PrivyIdentity(privy_user_id, primary_wallet_address, created_at, updated_at, last_verified_at)`, table `privy_identities`. Consumed by Task 4.

- [ ] **Step 1: Write the failing migration test**

```python
# app/tests/test_privy_identity_migration.py
from alembic.config import Config
from alembic import command
import sqlalchemy as sa

def _cfg(url):
    c = Config("alembic.ini"); c.set_main_option("sqlalchemy.url", url); return c

def test_upgrade_creates_privy_identities(tmp_path):
    url = f"sqlite:///{tmp_path/'m.db'}"
    command.upgrade(_cfg(url), "head")
    eng = sa.create_engine(url)
    insp = sa.inspect(eng)
    assert "privy_identities" in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns("privy_identities")}
    assert cols == {"privy_user_id","primary_wallet_address","created_at","updated_at","last_verified_at"}

def test_downgrade_drops_privy_identities(tmp_path):
    url = f"sqlite:///{tmp_path/'m.db'}"
    cfg = _cfg(url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "-1")
    insp = sa.inspect(sa.create_engine(url))
    assert "privy_identities" not in insp.get_table_names()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/api && python -m pytest app/tests/test_privy_identity_migration.py -v`
Expected: FAIL — table not created (migration missing).

- [ ] **Step 3: Add the model**

```python
# app/models.py — after UserSession
class PrivyIdentity(SQLModel, table=True):
    __tablename__ = "privy_identities"

    privy_user_id: str = Field(primary_key=True)          # Privy DID
    primary_wallet_address: str = Field(unique=True, index=True)  # normalized lowercase 0x…
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_verified_at: datetime = Field(default_factory=utcnow)
```

- [ ] **Step 4: Create the migration**

First confirm the head: `cd apps/api && alembic heads` (expected `ws2admin0001`; if different, use the reported value as `down_revision`). Create `apps/api/alembic/versions/20260729_1200_privy_identities.py`:
```python
"""privy_identities additive table"""
from typing import Union
import sqlalchemy as sa
from alembic import op

revision: str = "privy0001"
down_revision: Union[str, None] = "ws2admin0001"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table(
        "privy_identities",
        sa.Column("privy_user_id", sa.String(), primary_key=True),
        sa.Column("primary_wallet_address", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(), nullable=False),
    )
    op.create_unique_constraint("uq_privy_primary_wallet", "privy_identities", ["primary_wallet_address"])
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.create_check_constraint(
            "ck_privy_primary_wallet_format", "privy_identities",
            "primary_wallet_address ~ '^0x[0-9a-f]{40}$'",
        )

def downgrade() -> None:
    op.drop_table("privy_identities")
```
(Address-format enforcement on SQLite is application-level via `normalize_address`; the Postgres CHECK is the DB backstop.)

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_privy_identity_migration.py -v`
Expected: PASS. Also run `python -m pytest app/tests/test_alembic_release_head.py -v` (single-head invariant).
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/models.py apps/api/alembic/versions/20260729_1200_privy_identities.py apps/api/app/tests/test_privy_identity_migration.py
git commit -m "feat(privy): add PrivyIdentity model + additive migration"
```

---

## Task 3: Token verification service (`app/services/privy.py`)

**Files:**
- Create: `apps/api/app/services/privy.py`
- Modify: `apps/api/app/tests/conftest.py` (ES256 keypair + token factory)
- Test: `apps/api/app/tests/test_privy_verify.py`

**Interfaces:**
- Produces:
  - `verify_access_token(token: str) -> dict` (raises `PrivyAuthError` on any failure)
  - `verify_identity_token(token: str) -> dict`
  - `ethereum_linked_wallets(identity_claims: dict) -> set[str]` (normalized lowercase)
  - `class PrivyAuthError(Exception)`
- Consumed by Task 4.

- [ ] **Step 1: Add test fixtures (ES256 keypair + token factory)**

```python
# app/tests/conftest.py (append)
import time, json, pytest, jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization

@pytest.fixture()
def privy_keys():
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    pub_pem = priv.public_key().public_bytes(serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return priv_pem, pub_pem

@pytest.fixture()
def make_token(privy_keys):
    priv_pem, _ = privy_keys
    def _make(sub="did:privy:abc", aud="app-123", iss="privy.io",
              iat=None, exp=None, extra=None, alg="ES256", key=None, sid="sid-abc"):
        now = int(time.time())
        payload = {"sub": sub, "aud": aud, "iss": iss,
                   "iat": iat if iat is not None else now,
                   "exp": exp if exp is not None else now + 600}
        if sid is not None:                # access tokens carry sid; pass sid=None to omit
            payload["sid"] = sid
        if extra: payload.update(extra)    # e.g. {"linked_accounts": "[...]"} for identity tokens
        return jwt.encode(payload, key or priv_pem, algorithm=alg)
    return _make
```
**Token-role convention for tests:** a bare `make_token()` is a valid **access** token (has `sid`, no `linked_accounts`); `make_token(extra={"linked_accounts": …})` is an **identity** token. This mirrors the real claim sets recorded by Task 0.

- [ ] **Step 2: Write the failing verification tests**

```python
# app/tests/test_privy_verify.py
import json, time, pytest
from app.config import settings
from app.services import privy

@pytest.fixture(autouse=True)
def _cfg(privy_keys, monkeypatch):
    _, pub = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", "app-123", raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", pub, raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)

def test_valid_access_token(make_token):
    claims = privy.verify_access_token(make_token())
    assert claims["sub"] == "did:privy:abc"

def test_rejects_non_es256(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(alg="HS256", key="secret"))

def test_rejects_wrong_aud(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(aud="other"))

def test_rejects_wrong_iss(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(iss="evil.io"))

def test_rejects_expired(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(exp=int(time.time()) - 10))

def test_identity_token_stale_iat(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_identity_token(make_token(iat=int(time.time()) - 999,
            extra={"linked_accounts": json.dumps([])}))

def test_ethereum_linked_wallets_filters(make_token):
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum", "address": "0xAbC0000000000000000000000000000000000001"},
        {"type": "wallet", "chain_type": "solana", "address": "So1anaAddr"},
        {"type": "email", "address": "x@y.z"},
    ])
    claims = privy.verify_identity_token(make_token(extra={"linked_accounts": la}))
    assert privy.ethereum_linked_wallets(claims) == {"0xabc0000000000000000000000000000000000001"}

# --- role separation / token confusion (design §13) ---
def test_access_verifier_rejects_identity_token(make_token):
    # an identity token (has linked_accounts) presented to the ACCESS verifier → 401
    idt = make_token(extra={"linked_accounts": "[]"})
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(idt)

def test_identity_verifier_rejects_access_token(make_token):
    # a bare access token (no linked_accounts) presented to the IDENTITY verifier → 401
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_identity_token(make_token())

def test_access_token_missing_sid_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(sid=None))

# --- defensive linked_accounts parsing: never 500 ---
def test_linked_accounts_malformed_json_raises_autherror(make_token):
    claims = {"linked_accounts": "{not json"}
    with pytest.raises(privy.PrivyAuthError):
        privy.ethereum_linked_wallets(claims)

def test_linked_accounts_non_array_raises_autherror():
    with pytest.raises(privy.PrivyAuthError):
        privy.ethereum_linked_wallets({"linked_accounts": json.dumps({"not": "a list"})})

def test_linked_accounts_non_object_entries_skipped():
    la = json.dumps(["a-string", 5, {"type": "wallet", "chain_type": "ethereum",
                     "address": "0xAbc0000000000000000000000000000000000002"}])
    assert privy.ethereum_linked_wallets({"linked_accounts": la}) == {"0xabc0000000000000000000000000000000000002"}
```

**Note on `sid`:** the `sid` requirement in `verify_access_token` is calibrated by the Task 0 spike record. If the spike shows `sid` is not universally present on access tokens, relax the check to "record but do not require" and delete `test_access_token_missing_sid_rejected`; the swapped-token and `linked_accounts`-role checks remain mandatory regardless.

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd apps/api && python -m pytest app/tests/test_privy_verify.py -v`
Expected: FAIL — `ModuleNotFoundError: app.services.privy`.

- [ ] **Step 4: Implement the verification service**

```python
# app/services/privy.py
"""Stateless verification of Privy access & identity tokens (ES256 only)."""
from __future__ import annotations
import json
import jwt  # PyJWT (confirmed by Task 0)
from .auth import normalize_address  # reuse; tolerate ValueError→skip
from ..config import settings


class PrivyAuthError(Exception):
    """Generic Privy verification failure (details for logs/audit only)."""


def _decode(token: str) -> dict:
    if not token:
        raise PrivyAuthError("missing token")
    try:
        return jwt.decode(
            token, settings.privy_verification_key,
            algorithms=["ES256"],
            audience=settings.privy_app_id,
            issuer="privy.io",
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            leeway=30,  # clock skew for iat/exp
        )
    except Exception as exc:  # noqa: BLE001
        raise PrivyAuthError(str(exc)) from exc


def verify_access_token(token: str) -> dict:
    """Verify an ACCESS token. Reject anything carrying identity-only claims."""
    claims = _decode(token)
    # Role marker: an access token must NOT carry linked_accounts (that is the identity token).
    # This closes access<->identity token confusion (design §13, threat "Token-type confusion").
    if "linked_accounts" in claims:
        raise PrivyAuthError("identity token presented as access token")
    # Require the real access-token markers recorded by the Task 0 spike (expected: sid).
    # If the spike confirmed sid is always present, require it here:
    if "sid" not in claims:                      # tighten/relax per Task 0 spike record
        raise PrivyAuthError("access token missing sid")
    return claims


def verify_identity_token(token: str) -> dict:
    """Verify an IDENTITY token. Require (and only here) linked_accounts + iat freshness."""
    claims = _decode(token)
    import time
    max_age = settings.privy_identity_max_age_seconds
    if int(time.time()) - int(claims["iat"]) > max_age + 30:
        raise PrivyAuthError("identity token too old")
    if "linked_accounts" not in claims:
        raise PrivyAuthError("identity token missing linked_accounts")  # also rejects an access token here
    return claims


def ethereum_linked_wallets(identity_claims: dict) -> set[str]:
    """Parse linked_accounts defensively: malformed JSON, non-array, or non-object
    entries raise PrivyAuthError (→ generic 401), NEVER an unhandled 500."""
    raw = identity_claims.get("linked_accounts")
    try:
        accounts = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError) as exc:
        raise PrivyAuthError("bad linked_accounts json") from exc
    if not isinstance(accounts, list):           # non-array value → 401, not 500
        raise PrivyAuthError("linked_accounts is not an array")
    out: set[str] = set()
    for acct in accounts:
        if not isinstance(acct, dict):           # non-object entry → skip safely (no .get on a str/int)
            continue
        if acct.get("type") == "wallet" and acct.get("chain_type") == "ethereum":
            addr = (acct.get("address") or "").strip().lower()
            if addr.startswith("0x") and len(addr) == 42:
                out.add(addr)
    return out
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_privy_verify.py -v`
Expected: PASS (all 7).

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/services/privy.py apps/api/app/tests/test_privy_verify.py apps/api/app/tests/conftest.py
git commit -m "feat(privy): ES256 access/identity token verification + linked-wallet extraction"
```

---

## Task 3.5: Reuse existing auth primitives — shared no-commit helpers (`app/services/auth.py`)

**Purpose (design §5.3 / correction):** the exchange must NOT re-implement EIP-191 recovery, opaque-token generation, or `UserSession` construction. Extract these from the committing `verify_signature` (auth.py L58-91) into small **no-commit** helpers used by BOTH `/auth/verify` and the exchange. `/auth/verify` behavior stays byte-identical.

**Files:**
- Modify: `apps/api/app/services/auth.py`
- Test: `apps/api/app/tests/test_auth.py` (helper-level assertions; full legacy regression in Task 7)

**Interfaces (produced, all NO-commit — the caller owns the transaction):**
- `load_valid_nonce(session, address: str, nonce: str) -> AuthNonce` — fetch by `_hash(nonce)`, assert `address` match, `used_at is None`, unexpired. Preserve the exact checks/failure semantics currently inlined in `verify_signature` (L58-66). Does **not** set `used_at`.
- `recover_signer(message: str, signature: str) -> str` — EIP-191 (`Account.recover_message(encode_defunct(text=message), …)`) returning the lowercased recovered address; raises a neutral `SignatureRecoveryError` (or reuses the existing exception) on failure. No metrics/DB.
- `build_session_token(session, address: str, *, scopes: str | None = None) -> tuple[str, UserSession]` — `raw = secrets.token_urlsafe(48)`, build `UserSession(address=address, token_hash=_hash(raw), expires_at=_now()+timedelta(hours=settings.auth_session_ttl_hours), scopes=scopes or <model default "account:read,account:trade">)`, `session.add(us)`, **no commit, no audit**. Returns `(raw, us)`.

- [ ] **Step 1: Write failing helper tests**

```python
# app/tests/test_auth.py (append)
def test_build_session_token_uses_default_scopes_and_ttl(db_session):
    from app.services import auth as a
    from app.models import UserSession
    raw, us = a.build_session_token(db_session, "0x" + "a"*40)
    assert raw and us.token_hash == a._hash(raw)
    assert us.scopes == "account:read,account:trade"   # preserved model default
    assert us.address == "0x" + "a"*40
    # no commit happened inside the helper:
    assert us.id is None

def test_recover_signer_matches_eth_account(db_session):
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from app.services import auth as a
    w = Account.create()
    sig = Account.sign_message(encode_defunct(text="hello"), w.key).signature.hex()
    assert a.recover_signer("hello", sig) == w.address.lower()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && python -m pytest app/tests/test_auth.py -k "build_session_token or recover_signer" -v`
Expected: FAIL — helpers do not exist yet.

- [ ] **Step 3: Extract the helpers and re-plumb `verify_signature`**

Move the recovery/token/session-construction bodies from `verify_signature` into the three helpers above. Rewrite `verify_signature` to call them, preserving every existing side effect **in the same order**: `record.used_at = _now()`, `session.add(record)`, `session.add(AuditEvent(action="auth.login", …))`, `session.commit()`, `session.refresh(us)`, and the existing `AUTH_FAILURES_TOTAL.labels(kind="wallet")` increments on the failure branches. `verify_signature`'s public signature, return value, status codes, and messages MUST NOT change.

- [ ] **Step 4: Run tests + legacy regression to verify pass**

Run: `cd apps/api && python -m pytest app/tests/test_auth.py -v`
Expected: PASS — helper tests pass AND all existing `/auth/verify` tests still pass unchanged.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/services/auth.py apps/api/app/tests/test_auth.py
git commit -m "refactor(auth): extract no-commit nonce/recovery/session helpers (verify unchanged)"
```

---

## Task 4: Exchange service (`app/services/privy_exchange.py`)

**Files:**
- Create: `apps/api/app/services/privy_exchange.py`
- Test: `apps/api/app/tests/test_privy_exchange.py` (service-level tests here; route tests in Task 5)

**Interfaces:**
- Consumes: `privy.verify_access_token/verify_identity_token/ethereum_linked_wallets`; from `app.services.auth` the **shared no-commit helpers** `normalize_address`, `load_valid_nonce`, `recover_signer`, `build_session_token`, plus `_now`, `audit`; models `AuthNonce`, `UserSession`, `PrivyIdentity`, `AuditEvent`; `PrivyExchangeError` from `app.services.privy_errors`.
- Produces: `exchange_privy_session(session, *, address, nonce, signature, access_token, identity_token) -> tuple[str, UserSession]`, raising `PrivyExchangeError(status, code)` where `(status, code) ∈ {(400,"INVALID_REQUEST"),(401,"AUTHENTICATION_FAILED"),(409,"PRIMARY_WALLET_MISMATCH"),(503,"AUTH_SERVICE_UNAVAILABLE")}`. Consumed by Task 5.

**First, create `app/services/privy_errors.py`:**
```python
# app/services/privy_errors.py
class PrivyExchangeError(Exception):
    """Structured exchange failure → rendered as {"error": code, "message": generic} (design §5.1)."""
    _GENERIC = {
        400: "invalid request",
        401: "authentication failed",
        409: "primary wallet mismatch",
        503: "authentication service unavailable",
    }
    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        self.message = self._GENERIC.get(status_code, "error")
        super().__init__(code)
```
(The `main.py` handler for this exception is added in Task 5/Task 6.)

- [ ] **Step 1: Write failing state-machine + nonce-policy tests**

```python
# app/tests/test_privy_exchange.py
import json, pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from sqlmodel import Session, SQLModel, create_engine, select
from sqlalchemy.pool import StaticPool
from app.config import settings
from app.services import auth as auth_svc
from app.services.privy_exchange import exchange_privy_session
from app.services.privy_errors import PrivyExchangeError
from app.models import AuthNonce, UserSession, PrivyIdentity

@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        yield s

@pytest.fixture(autouse=True)
def _cfg(privy_keys, monkeypatch):
    _, pub = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", "app-123", raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", pub, raising=False)
    monkeypatch.setattr(settings, "privy_auth_enabled", True, raising=False)

def _issue(db, wallet):
    raw, rec = auth_svc.issue_nonce(db, wallet.address)
    sig = Account.sign_message(encode_defunct(text=rec.message), wallet.key).signature.hex()
    return raw, sig

def _tokens(make_token, wallet, did="did:privy:abc"):
    la = json.dumps([{"type":"wallet","chain_type":"ethereum","address":wallet.address}])
    return make_token(sub=did), make_token(sub=did, extra={"linked_accounts": la})

def test_first_login_binds_and_mints(db, make_token):
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    token, us = exchange_privy_session(db, address=w.address, nonce=nonce, signature=sig,
                                       access_token=acc, identity_token=idt)
    assert token and us.address == w.address.lower()
    assert db.get(PrivyIdentity, "did:privy:abc").primary_wallet_address == w.address.lower()

def test_second_login_same_wallet_ok(db, make_token):
    w = Account.create()
    for _ in range(2):
        nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
        exchange_privy_session(db, address=w.address, nonce=nonce, signature=sig, access_token=acc, identity_token=idt)
    assert db.exec(select(UserSession)).all().__len__() == 2

def test_different_wallet_same_did_conflicts_and_consumes_nonce(db, make_token):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue(db, w1); a1, i1 = _tokens(make_token, w1)
    exchange_privy_session(db, address=w1.address, nonce=n1, signature=s1, access_token=a1, identity_token=i1)
    n2, s2 = _issue(db, w2); a2, i2 = _tokens(make_token, w2)  # same did, different wallet
    with pytest.raises(PrivyExchangeError) as ei:
        exchange_privy_session(db, address=w2.address, nonce=n2, signature=s2, access_token=a2, identity_token=i2)
    assert ei.value.status_code == 409
    used = db.exec(select(AuthNonce).where(AuthNonce.nonce_hash == auth_svc._hash(n2))).first()
    assert used.used_at is not None  # 409 consumes nonce

def test_cross_did_same_wallet_generic_409(db, make_token):
    w = Account.create()
    n1, s1 = _issue(db, w); a1, i1 = _tokens(make_token, w, did="did:privy:one")
    exchange_privy_session(db, address=w.address, nonce=n1, signature=s1, access_token=a1, identity_token=i1)
    n2, s2 = _issue(db, w); a2, i2 = _tokens(make_token, w, did="did:privy:two")
    with pytest.raises(PrivyExchangeError) as ei:
        exchange_privy_session(db, address=w.address, nonce=n2, signature=s2, access_token=a2, identity_token=i2)
    assert ei.value.status_code == 409  # identical generic response

def test_address_not_linked_401_nonce_untouched(db, make_token):
    w, other = Account.create(), Account.create()
    nonce, sig = _issue(db, w)
    acc, idt = _tokens(make_token, other)  # linked list contains `other`, not `w`
    with pytest.raises(PrivyExchangeError) as ei:
        exchange_privy_session(db, address=w.address, nonce=nonce, signature=sig, access_token=acc, identity_token=idt)
    assert ei.value.status_code == 401
    rec = db.exec(select(AuthNonce).where(AuthNonce.nonce_hash == auth_svc._hash(nonce))).first()
    assert rec.used_at is None  # invalid crypto → nonce NOT consumed
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && python -m pytest app/tests/test_privy_exchange.py -v`
Expected: FAIL — `ModuleNotFoundError: app.services.privy_exchange`.

- [ ] **Step 3: Implement the exchange service**

```python
# app/services/privy_exchange.py
"""Privy exchange: verify tokens + association + nonce/signature, then bind & mint.
Crypto/token/session primitives are REUSED from app.services.auth (no duplication)."""
from __future__ import annotations
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from ..models import AuthNonce, AuditEvent, PrivyIdentity, UserSession
from . import privy
from .privy_errors import PrivyExchangeError
from .auth import normalize_address, load_valid_nonce, recover_signer, build_session_token, _now


def _fail_auth() -> PrivyExchangeError:
    return PrivyExchangeError(401, "AUTHENTICATION_FAILED")


def exchange_privy_session(session: Session, *, address: str, nonce: str, signature: str,
                           access_token: str, identity_token: str) -> tuple[str, UserSession]:
    # ---------- a-g: verification only, NO DB writes ----------
    try:
        addr = normalize_address(address)          # raises HTTPException(400) on bad shape
    except Exception:
        raise PrivyExchangeError(400, "INVALID_REQUEST")  # invalid address shape → 400 INVALID_REQUEST
    try:
        acc = privy.verify_access_token(access_token)
        idt = privy.verify_identity_token(identity_token)
    except privy.PrivyAuthError:
        raise _fail_auth()
    # DID + sid consistency (token confusion / session pinning)
    if not acc.get("sub") or acc.get("sub") != idt.get("sub"):
        raise _fail_auth()
    if acc.get("sid") and idt.get("sid") and acc["sid"] != idt["sid"]:
        raise _fail_auth()
    did = acc["sub"]
    try:
        if addr not in privy.ethereum_linked_wallets(idt):
            raise _fail_auth()
    except privy.PrivyAuthError:
        raise _fail_auth()

    # nonce validity + EIP-191 recovery via SHARED helpers (no writes yet)
    try:
        record = load_valid_nonce(session, addr, nonce)   # exists/address/unused/unexpired
    except Exception:
        raise _fail_auth()                                 # invalid crypto → nonce NOT consumed
    try:
        recovered = recover_signer(record.message, signature)
    except Exception:
        raise _fail_auth()
    if recovered != addr:
        raise _fail_auth()

    # ---------- h: one serialized transaction; non-poisoning binding ----------
    is_pg = session.bind.dialect.name == "postgresql"
    try:
        # 1. lock the nonce row and re-check (closes replay/double-submit)
        if is_pg:
            session.exec(text("SELECT id FROM auth_nonces WHERE id = :i FOR UPDATE"), {"i": record.id})
        fresh = session.get(AuthNonce, record.id)
        if fresh is None or fresh.used_at is not None:
            session.rollback()          # RELEASE the lock/txn before returning a post-lock 401
            raise _fail_auth()

        # 2. consume the nonce (crypto-valid → consumed for BOTH 200 and 409)
        fresh.used_at = _now(); session.add(fresh)

        # 3. binding resolution WITHOUT poisoning the transaction
        if is_pg:
            from sqlalchemy.dialects.postgresql import insert as pg_insert
            stmt = pg_insert(PrivyIdentity.__table__).values(
                privy_user_id=did, primary_wallet_address=addr,
                created_at=_now(), updated_at=_now(), last_verified_at=_now(),
            ).on_conflict_do_nothing()   # covers BOTH the PK and the UNIQUE(primary_wallet_address)
            session.exec(stmt)
        else:
            # SQLite: wrap the insert in a SAVEPOINT so a constraint violation rolls
            # back ONLY the savepoint, leaving the outer transaction intact.
            try:
                with session.begin_nested():
                    session.add(PrivyIdentity(privy_user_id=did, primary_wallet_address=addr))
            except IntegrityError:
                pass                     # conflict on PK or UNIQUE → resolved by the SELECT below

        # 4. authoritative read: classify MATCH vs CONFLICT from committed/visible state
        bound = session.get(PrivyIdentity, did)
        wallet_owner = session.exec(
            select(PrivyIdentity).where(PrivyIdentity.primary_wallet_address == addr)
        ).first()
        match = bound is not None and bound.primary_wallet_address == addr \
            and (wallet_owner is None or wallet_owner.privy_user_id == did)

        if not match:
            reason = "wallet_bound_elsewhere" if (wallet_owner and wallet_owner.privy_user_id != did) \
                else "did_bound_other_wallet"
            session.add(AuditEvent(actor_address=addr, action="auth.privy.primary_mismatch",
                                   resource_type="session", metadata_json=f'{{"reason":"{reason}"}}'))
            session.commit()             # 409 COMMITS → nonce consumption durable, NO session
            raise PrivyExchangeError(409, "PRIMARY_WALLET_MISMATCH")

        # MATCH: refresh last_verified_at, mint session via SHARED helper, audit, commit
        if bound is not None:
            bound.last_verified_at = _now(); session.add(bound)
        raw_token, us = build_session_token(session, addr)   # reuse: token_urlsafe(48), scopes, ttl
        session.add(AuditEvent(actor_address=addr, action="auth.privy.login", resource_type="session"))
        session.commit(); session.refresh(us)
        return raw_token, us
    except PrivyExchangeError:
        raise
    except Exception as exc:              # unexpected DB failure → rollback, retryable, nonce NOT consumed
        session.rollback()
        raise PrivyExchangeError(503, "AUTH_SERVICE_UNAVAILABLE") from exc
```

**Why this is non-poisoning (design §6):** a business conflict never raises out of the transaction — Postgres uses `INSERT … ON CONFLICT DO NOTHING`; SQLite wraps the insert in a `SAVEPOINT` (`begin_nested`) so an `IntegrityError` rolls back only the savepoint. The authoritative MATCH/CONFLICT decision is made by the subsequent `SELECT`, so both `200` and `409` reach `COMMIT` and the crypto-valid nonce consumption is durable in both cases. A **post-lock 401** (nonce already used by a concurrent winner) explicitly `session.rollback()`s to release the row lock before raising.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_privy_exchange.py -v`
Expected: PASS (all 5 service tests).

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/services/privy_exchange.py apps/api/app/tests/test_privy_exchange.py
git commit -m "feat(privy): exchange service with non-poisoning primary-wallet binding"
```

---

## Task 5: Exchange route + schema + feature flag

**Files:**
- Modify: `apps/api/app/schemas/__init__.py` (add `PrivyExchangeRequest`, ~line 569)
- Modify: `apps/api/app/api/routes_auth.py` (add route after `/verify`)
- Test: `apps/api/app/tests/test_privy_exchange.py` (append route tests)

**Interfaces:**
- Consumes: `exchange_privy_session` (Task 4), `AuthSessionOut` (existing).
- Produces: `POST /auth/privy/exchange`.

- [ ] **Step 1: Write failing route tests (headers, flag-off, errors)**

```python
# app/tests/test_privy_exchange.py (append)
from fastapi.testclient import TestClient
from app.database import get_session
from app.main import app

@pytest.fixture()
def client(db):
    def override():
        yield db
    app.dependency_overrides[get_session] = override
    c = TestClient(app); yield c; app.dependency_overrides.clear()

def test_missing_headers_are_401_structured(client, db, make_token):
    w = Account.create(); nonce, sig = _issue(db, w)
    r = client.post("/auth/privy/exchange", json={"address": w.address, "nonce": nonce, "signature": sig})
    assert r.status_code == 401                       # missing Authorization/privy-id-token
    assert r.json() == {"error": "AUTHENTICATION_FAILED", "message": "authentication failed"}

def test_malformed_body_is_exactly_400_never_422(client, make_token):
    acc = make_token(); idt = make_token(extra={"linked_accounts": "[]"})
    h = {"Authorization": f"Bearer {acc}", "privy-id-token": idt}
    r = client.post("/auth/privy/exchange", json={"nonce": "x"}, headers=h)  # missing address/signature
    assert r.status_code == 400                       # EXACT 400 — never FastAPI's 422
    assert r.json()["error"] == "INVALID_REQUEST"

def test_bad_address_shape_is_400(client, make_token):
    acc = make_token(); idt = make_token(extra={"linked_accounts": "[]"})
    h = {"Authorization": f"Bearer {acc}", "privy-id-token": idt}
    r = client.post("/auth/privy/exchange",
                    json={"address": "not-an-address", "nonce": "n", "signature": "s"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "INVALID_REQUEST"

def test_happy_path_returns_session(client, db, make_token):
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    r = client.post("/auth/privy/exchange", json={"address": w.address, "nonce": nonce, "signature": sig},
                    headers={"Authorization": f"Bearer {acc}", "privy-id-token": idt})
    assert r.status_code == 200 and r.json()["token"]

def test_mismatch_is_409_structured(client, db, make_token):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue(db, w1); a1, i1 = _tokens(make_token, w1)
    client.post("/auth/privy/exchange", json={"address": w1.address, "nonce": n1, "signature": s1},
                headers={"Authorization": f"Bearer {a1}", "privy-id-token": i1})
    n2, s2 = _issue(db, w2); a2, i2 = _tokens(make_token, w2)   # same DID, different wallet
    r = client.post("/auth/privy/exchange", json={"address": w2.address, "nonce": n2, "signature": s2},
                    headers={"Authorization": f"Bearer {a2}", "privy-id-token": i2})
    assert r.status_code == 409 and r.json()["error"] == "PRIMARY_WALLET_MISMATCH"

def test_flag_off_route_disabled(client, db, make_token, monkeypatch):
    monkeypatch.setattr(settings, "privy_auth_enabled", False, raising=False)
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    r = client.post("/auth/privy/exchange", json={"address": w.address, "nonce": nonce, "signature": sig},
                    headers={"Authorization": f"Bearer {acc}", "privy-id-token": idt})
    assert r.status_code == 404

def test_rate_limit_returns_429(client, db, make_token, monkeypatch):
    # mirror the existing mutation limiter (main.py mutation_rate_limit, default 30/min)
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 1, raising=False)
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    h = {"Authorization": f"Bearer {acc}", "privy-id-token": idt}
    body = {"address": w.address, "nonce": nonce, "signature": sig}
    client.post("/auth/privy/exchange", json=body, headers=h)      # 1st consumes the window
    r = client.post("/auth/privy/exchange", json=body, headers=h)  # 2nd exceeds
    assert r.status_code == 429   # existing limiter shape {"detail": "mutation rate limit exceeded"} preserved
```
(If the `TestClient` shares a client IP such that the limiter counts across tests, scope this test with a fresh app/limiter fixture or reset the limiter's in-memory window in a fixture — do not weaken the limit.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && python -m pytest app/tests/test_privy_exchange.py -k "client or headers or flag or happy or malformed" -v`
Expected: FAIL — 404 for all (route not defined).

- [ ] **Step 3: Add the request schema**

```python
# app/schemas/__init__.py — near AuthVerifyRequest
class PrivyExchangeRequest(BaseModel):
    address: str
    nonce: str
    signature: str
```

- [ ] **Step 4: Add the route (manual body validation → exact 400, header gate)**

The route accepts the raw `Request` and validates the body **manually** so a malformed/missing field yields **exactly `400 INVALID_REQUEST`** (never FastAPI's 422). `PrivyExchangeRequest` (Step 3) is kept only for OpenAPI documentation of the request shape.

```python
# app/api/routes_auth.py — after the /verify route
from fastapi import Header, Request
from ..config import settings
from ..services.privy_exchange import exchange_privy_session
from ..services.privy_errors import PrivyExchangeError

def _require_str(body: dict, key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v:
        raise PrivyExchangeError(400, "INVALID_REQUEST")
    return v

@router.post("/privy/exchange", response_model=AuthSessionOut,
             responses={400: {}, 401: {}, 409: {}, 429: {}, 503: {}})
async def privy_exchange(
    request: Request,
    authorization: str | None = Header(default=None),
    privy_id_token: str | None = Header(default=None, alias="privy-id-token"),
    session: Session = Depends(get_session),
):
    if not settings.privy_auth_enabled:
        raise HTTPException(status_code=404, detail="not found")   # flag off → behave as absent route
    # header classification: missing/malformed Privy headers → 401 AUTHENTICATION_FAILED (design §5.1)
    if not authorization or not authorization.lower().startswith("bearer ") or not privy_id_token:
        raise PrivyExchangeError(401, "AUTHENTICATION_FAILED")
    access = authorization.split(" ", 1)[1].strip()
    if not access:
        raise PrivyExchangeError(401, "AUTHENTICATION_FAILED")
    # manual body validation → 400 INVALID_REQUEST (never 422)
    try:
        body = await request.json()
    except Exception:
        raise PrivyExchangeError(400, "INVALID_REQUEST")
    if not isinstance(body, dict):
        raise PrivyExchangeError(400, "INVALID_REQUEST")
    address = _require_str(body, "address")
    nonce = _require_str(body, "nonce")
    signature = _require_str(body, "signature")
    raw, record = exchange_privy_session(
        session, address=address, nonce=nonce, signature=signature,
        access_token=access, identity_token=privy_id_token,
    )
    return AuthSessionOut(token=raw, address=record.address,
                          scopes=record.scopes.split(","), expires_at=record.expires_at)
```
`HTTPException` is already imported in `routes_auth.py` for the 404; `PrivyExchangeError` is rendered by the handler below.

- [ ] **Step 4b: Register the structured-error handler in `main.py`**

Add next to the existing exception handlers (`handle_v1_error`, ~L423) so `PrivyExchangeError` renders the exact `{error, message}` contract:
```python
# app/main.py
from fastapi.responses import JSONResponse
from app.services.privy_errors import PrivyExchangeError

@app.exception_handler(PrivyExchangeError)
async def handle_privy_exchange_error(request, exc: PrivyExchangeError):
    return JSONResponse(status_code=exc.status_code,
                        content={"error": exc.code, "message": exc.message})
```
This is a deliberate, endpoint-scoped **third** error shape. **Cross-repo note:** the existing V1 envelope uses `code` (not `error`); the design spec §5.1 mandates `error`/`message` for this endpoint, and the frontend branches on **HTTP status** (200/401/409/429/503), so the body field name is not load-bearing on the client. The 429 body remains the existing limiter's `{"detail": "mutation rate limit exceeded"}` (unchanged).

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_privy_exchange.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/schemas/__init__.py apps/api/app/api/routes_auth.py apps/api/app/services/privy_errors.py apps/api/app/main.py apps/api/app/tests/test_privy_exchange.py
git commit -m "feat(privy): POST /auth/privy/exchange with structured {error,message} contract + flag gate"
```

---

## Task 6: Logout reconciliation + CORS

**Note:** `POST /auth/logout` and `/auth/logout-all` ALREADY exist (`routes_auth.py:45-54`, returning **204** via `require_wallet_principal`; helpers `revoke_session`/`revoke_all_sessions` in `services/auth.py:139-153`), and `test_auth_logout.py` already covers "revoke → subsequent 401". **Do not create a new logout endpoint.** This task only (a) adds an assertion that the existing contract matches the spec and (b) fixes CORS headers.

**Files:**
- Modify: `apps/api/app/main.py` (CORS block, ~line 656-665)
- Test: `apps/api/app/tests/test_auth_logout.py` (append one contract assertion), `apps/api/app/tests/test_security_hardening.py` (CORS header assertion — confirm existing file, else add to test_auth.py)

**Interfaces:** none new.

- [ ] **Step 1: Write failing CORS + logout-contract tests**

```python
# app/tests/test_auth_logout.py (append)
def test_logout_then_me_is_401(client, wallet_session_token):
    h = {"Authorization": f"Bearer {wallet_session_token}"}
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/auth/me", headers=h).status_code == 401  # revoked → existing 401
```
**Header inventory (audited — do NOT narrow blindly).** The browser SPA (`purp-app`) sends exactly these cross-origin request headers today: `Authorization` (`authHeaders`), `Content-Type` (`authHeaders`), and **`Idempotency-Key`** (`idempotentAuthHeaders`, used on mutations). The other custom headers found server-side — `X-Admin-Token`, `X-Metrics-Token`, `X-Purp-Protocol-Version`/`-SDK-Version`/`-Runtime-Version`/`-Agent-Version`, `X-Purp-Readiness-Run`, `Last-Event-ID` — are sent by **server-side** admin/runtime/agent clients (not browsers) and by `EventSource` (auto header), so they are **not** subject to CORS preflight. Therefore the explicit allow-list must preserve `authorization`, `content-type`, **`idempotency-key`** and ADD `privy-id-token`. Dropping `idempotency-key` (as an "authorization/content-type/privy-id-token"-only list would) breaks browser mutations — this is the specific regression this task guards against.

```python
# app/tests/test_auth.py (append)
EXPECTED_ALLOWED = {"authorization", "content-type", "idempotency-key", "privy-id-token"}

def test_cors_allow_headers_preserves_inventory_and_adds_privy():
    from app.main import app
    mw = [m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware"][0]
    allowed = {h.lower() for h in mw.kwargs["allow_headers"]}
    # every existing browser header preserved AND the new one added (no accidental narrowing)
    assert EXPECTED_ALLOWED <= allowed

import pytest
@pytest.mark.parametrize("hdr", ["authorization", "content-type", "idempotency-key", "privy-id-token"])
def test_cors_preflight_allows_header(client, hdr):
    # real OPTIONS preflight from an allowed origin must echo each header in access-control-allow-headers
    origin = "http://localhost:3000"  # in settings.cors_origin_list by default
    r = client.options("/auth/privy/exchange", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": hdr,
    })
    assert r.status_code in (200, 204)
    allow = r.headers.get("access-control-allow-headers", "").lower()
    assert hdr in allow
    assert r.headers.get("access-control-allow-origin") == origin  # exact origin, no wildcard
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd apps/api && python -m pytest app/tests/test_auth.py -k cors app/tests/test_auth_logout.py -k logout_then_me -v`
Expected: CORS tests FAIL (current `allow_headers=["*"]` — the explicit-inventory assertion and the per-header preflight echo check the enumerated list). Logout test likely PASSES already (documents existing behavior).

- [ ] **Step 3: Make CORS headers explicit (preserving the full browser inventory)**

```python
# app/main.py — replace allow_headers=["*"] (keep origins/regex/credentials/methods as-is)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["authorization", "content-type", "idempotency-key", "privy-id-token"],
)
```
Origins remain exact via `settings.cors_origin_list` + `cors_origin_regex` (the rollout plan sets concrete production/preview origins; no wildcard origins). `idempotency-key` is preserved so browser mutations keep working; `privy-id-token` is added for the exchange.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd apps/api && python -m pytest app/tests/test_auth.py -k cors app/tests/test_auth_logout.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add apps/api/app/main.py apps/api/app/tests/test_auth.py apps/api/app/tests/test_auth_logout.py
git commit -m "feat(privy): explicit CORS allow_headers incl privy-id-token; assert logout contract"
```

---

## Task 7: Race, rollback, regression & OpenAPI sync

**Files:**
- Test: `apps/api/app/tests/test_privy_exchange.py` (append race/rollback), `apps/api/app/tests/test_auth.py` (legacy regression)

**Interfaces:** none new.

- [ ] **Step 1: Write failing race + rollback + regression tests**

```python
# app/tests/test_privy_exchange.py (append)
def test_reused_nonce_after_success_is_401(client, db, make_token):
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    h = {"Authorization": f"Bearer {acc}", "privy-id-token": idt}
    body = {"address": w.address, "nonce": nonce, "signature": sig}
    assert client.post("/auth/privy/exchange", json=body, headers=h).status_code == 200
    assert client.post("/auth/privy/exchange", json=body, headers=h).status_code == 401

def test_unexpected_db_failure_rolls_back(db, make_token, monkeypatch):
    w = Account.create(); nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
    import app.services.privy_exchange as px
    def _boom(*a, **k): raise RuntimeError("db down")
    monkeypatch.setattr(px, "build_session_token", _boom)  # force failure during mint
    with pytest.raises(PrivyExchangeError) as ei:
        px.exchange_privy_session(db, address=w.address, nonce=nonce, signature=sig, access_token=acc, identity_token=idt)
    assert ei.value.status_code == 503 and ei.value.code == "AUTH_SERVICE_UNAVAILABLE"
    from app.models import AuthNonce
    from sqlmodel import select
    rec = db.exec(select(AuthNonce).where(AuthNonce.nonce_hash == auth_svc._hash(nonce))).first()
    assert rec.used_at is None  # rolled back → nonce NOT consumed

def test_same_did_two_nonces_both_succeed(client, db, make_token):
    w = Account.create()
    for _ in range(2):
        nonce, sig = _issue(db, w); acc, idt = _tokens(make_token, w)
        h = {"Authorization": f"Bearer {acc}", "privy-id-token": idt}
        assert client.post("/auth/privy/exchange",
            json={"address": w.address, "nonce": nonce, "signature": sig}, headers=h).status_code == 200
```
```python
# app/tests/test_auth.py (append) — legacy path unaffected
def test_legacy_verify_still_works(client):
    from eth_account import Account
    from eth_account.messages import encode_defunct
    w = Account.create()
    n = client.post("/auth/nonce", json={"address": w.address}).json()
    sig = Account.sign_message(encode_defunct(text=n["message"]), w.key).signature.hex()
    r = client.post("/auth/verify", json={"address": w.address, "nonce": n["nonce"], "signature": sig})
    assert r.status_code == 200 and r.json()["token"]
```

- [ ] **Step 2: Run tests to verify they fail/pass appropriately**

Run: `cd apps/api && python -m pytest app/tests/test_privy_exchange.py app/tests/test_auth.py -v`
Expected: the new race/rollback tests FAIL only if a regression exists; if the Task 4/5 implementation is correct they PASS. Fix implementation if any fail.

- [ ] **Step 3: Postgres concurrency test (MANDATORY — not optional)**

Add a **required** Postgres-marked test that exercises real row-level concurrency: two connections/sessions issue `/auth/privy/exchange` with the **same nonce** concurrently; assert exactly **one 200 and one 401** (the loser re-reads `used_at` under the `FOR UPDATE` lock and fails closed), and assert exactly one `UserSession` row was minted. Add a second Postgres case for **concurrent first-login of the same DID+wallet with two different nonces** asserting exactly one `privy_identities` binding (the `ON CONFLICT DO NOTHING` winner). This test is part of the required CI matrix — it is **not** an optional gate.

```python
# app/tests/test_privy_exchange_pg.py  (requires Postgres; marked, but MANDATORY in CI)
import pytest
pytestmark = pytest.mark.postgres   # existing marker (see postgres_release_gate.py)

def test_concurrent_same_nonce_exactly_one_winner(pg_engine, make_token):
    # two threads, two Sessions bound to pg_engine, same nonce → one 200, one 401; one UserSession row
    ...  # use threading/ThreadPoolExecutor with two Sessions; assert {200,401} == statuses and session_count == 1
```
CI MUST run `cd apps/api && python -m pytest -m postgres app/tests/ -v` as a required job (Postgres service available). Document in the rollout plan Gate 3 that this Postgres job is green before enablement. The single-process SQLite dev DB serializes writes and cannot exercise this race, so Postgres coverage is the authoritative concurrency proof and may not be skipped.

- [ ] **Step 4: OpenAPI emit + verify new endpoints present**

Run:
```bash
cd apps/api && python -c "import json,app.main as m; d=m.app.openapi(); assert '/auth/privy/exchange' in d['paths']; print('openapi ok')"
```
Expected: `openapi ok`. The frontend regenerates types via `purp-app` `npm run api:generate` (rollout plan) — the backend task only proves the schema exposes the new path when the flag is on. Add a test:
```python
# app/tests/test_privy_exchange.py (append)
def test_openapi_exposes_exchange():
    from app.main import app
    assert "/auth/privy/exchange" in app.openapi()["paths"]
```

- [ ] **Step 5: Full backend suite**

Run: `cd apps/api && python -m pytest app/tests/ -q`
Expected: PASS (no regressions).

- [ ] **Step 6: Commit**

```bash
git add apps/api/app/tests/test_privy_exchange.py apps/api/app/tests/test_auth.py
git commit -m "test(privy): race, rollback, legacy regression, OpenAPI exposure"
```

---

## Self-Review (completed against the spec + correction pass)

- **Spec §1 config + startup validation → Task 1; §2 schema/migration → Task 2; §3 role-aware verification → Task 3; primitive reuse → Task 3.5; §4/§6 exchange + non-poisoning txn → Task 4; route + structured errors → Task 5; §5 logout → Task 6 (reuse existing 204 endpoint, discrepancy noted); §6 CORS inventory → Task 6; §7 tests incl. mandatory PG concurrency → Tasks 3-7.** Task 0 spike present and blocking, and now records the real claim sets/markers.
- **Design availability (correction 1):** design commit `1955399b0ab78a7bc64ec7273fb47ed7722e7023` cherry-picked onto `feat/privy-auth-backend`; the frontend plan references the same SHA.
- **Transaction (correction 2):** dialect-specific `INSERT … ON CONFLICT DO NOTHING` (Postgres) / `SAVEPOINT` (SQLite) — no read-before-insert race, no self-poisoning; explicit `session.rollback()` before any post-lock 401; the Postgres concurrency test is **mandatory** (Task 7 Step 3).
- **Primitive reuse (correction 3):** EIP-191 recovery, token generation, and `UserSession` construction come from shared no-commit helpers in `auth.py` (Task 3.5); `/auth/verify` output is unchanged (Task 3.5/Task 7 regression). The `mutation_rate_limit` limiter is reused with a 429 test (Task 5).
- **Error contract (correction 4):** exact `{error, message}` with `INVALID_REQUEST`(400, via manual body validation — never 422)/`AUTHENTICATION_FAILED`(401)/`PRIMARY_WALLET_MISMATCH`(409)/existing limiter(429)/`AUTH_SERVICE_UNAVAILABLE`(500/503). Divergence from the repo's `code` envelope is deliberate and design-mandated; frontend branches on HTTP status.
- **CORS (correction 5):** full audited browser-header inventory preserved (`authorization`, `content-type`, `idempotency-key`) + `privy-id-token`, with per-header preflight regression tests and exact origins.
- **Token roles (correction 6):** access verifier rejects `linked_accounts`-bearing tokens and requires the spike-recorded markers (`sid`); identity verifier requires `linked_accounts`; `sid` must match across tokens when present; swapped-token + malformed-`linked_accounts` (→401, never 500) tests added; `validate_privy_config()` runs at startup.
- **Nonce policy:** invalid crypto → nonce untouched (Task 4 `test_address_not_linked_401_nonce_untouched`); valid 409 → nonce consumed (Task 4/Task 5); success reuse → 401 (Task 7); DB failure → rollback, nonce untouched (Task 7).
- **Discrepancy flagged:** design §5.2 said logout returns `200 {status:revoked}`; the deployed endpoint returns **204** via `require_wallet_principal`. Plan reuses the existing endpoint; frontend treats 204 **and** 401 as clean sign-out (frontend plan). No behavior change to logout.
- **Env-name discrepancy flagged:** concrete env vars carry the `PURP_` prefix; the spec's logical names map to these (rollout plan documents both).
- **No placeholders**; symbol names consistent (`exchange_privy_session`, `PrivyIdentity`, `PrivyExchangeError`, `verify_access_token`/`verify_identity_token`/`ethereum_linked_wallets`, `load_valid_nonce`/`recover_signer`/`build_session_token`) across tasks.

## Open risks

- JWT library + key-import behavior and the exact claim markers (esp. whether `sid` is always present) are unproven until Task 0; the Task 1 pin and the `sid` requirement in Task 3 must match the spike record.
- SQLite `FOR UPDATE` is a no-op and `begin_nested` uses SAVEPOINTs; the authoritative row-level concurrency proof is the **mandatory** Postgres test (Task 7 Step 3), required in CI.
- `require_wallet_principal` vs `require_principal` behaviour around logout is already reconciled by research (logout uses `require_wallet_principal`, 204); confirm no drift during Task 6.
- The manual body-validation route bypasses Pydantic coercion; keep `PrivyExchangeRequest` in the OpenAPI `responses`/docs so the generated frontend client still sees the request shape.
