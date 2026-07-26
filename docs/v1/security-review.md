# WS1 Security Review — Findings, Remediation, and Capability Matrix

Date: 2026-07-25. Scope: a read-only security audit of `purp` (backend),
`purp-app` (frontend), and `purp-agent-kit`, followed by WS1 Tasks 1–8 which
remediated every finding rated Medium or above plus the header/dependency
gaps. Everything in this document is either a source-code citation, a
locally executed command/test, or is explicitly labeled otherwise. **This
review covers a local build-and-verify pass only — nothing was deployed.**
No production Cloudflare, PostgreSQL, Redis, CI runner, alerting, or
concurrent-load environment was exercised; see the UNVERIFIED ledger
(Section 8).

## Evidence categories

Every claim in this document is tagged with one of the following:

- **IMPLEMENTED** — the code exists and was read/confirmed by file:line citation, but no test or command was run against it in this review.
- **LOCALLY EXECUTED** — a test suite, script, or manual command was actually run in this local environment and its output is cited.
- **SYNTAX-VALIDATED** — the code was checked for syntactic/structural correctness (e.g. import, lint, or parse) but not exercised at runtime.
- **DOCUMENTED** — a decision, deferral, or recommendation recorded here as a known, tracked item rather than a remediation.
- **UNVERIFIED** — explicitly not exercised in this review; called out rather than implied.

## 1. Executive summary

**0 Critical, 0 High.**

3 Medium findings were identified and all three were remediated in WS1:

- **M1 — session revocation** (item 6): no way to invalidate a leaked
  24-hour session token. Fixed by adding `POST /auth/logout` and
  `POST /auth/logout-all` (WS1 Task 5). **LOCALLY EXECUTED**.
- **M2 — body-size cap** (item 20): the 2 MiB request-size cap only applied
  to runtime routes; other POST routes were unbounded, a memory-exhaustion
  DoS vector. Fixed with a global `global_request_size_guard`
  (`PURP_MAX_REQUEST_BYTES`) (WS1 Task 3). **LOCALLY EXECUTED**.
- **M3 — constant-time admin compare** (item 9): the admin token was
  compared with `==` at 6 call sites, a timing side-channel. All 6 sites
  converted to `hmac.compare_digest` (WS1 Task 2). **LOCALLY EXECUTED**.

Beyond the three Mediums, the review also flagged and WS1 remediated the
missing security-response-header set (backend middleware, WS1 Task 4;
frontend `out/_headers` CSP, WS1 Task 6) and floored the vulnerable
`python-multipart` dependency (CVE-2024-53981, WS1 Task 8).

Two items were **deferred rather than fixed** in WS1, both by owner
decision recorded 2026-07-25:

- **EIP-712 / chainId signature domain** (item 4, Low) — deferred as a
  dedicated cross-repo wallet-scheme change; recorded as a known Low
  finding. **DOCUMENTED**.
- **`print()`-call logging redaction** (item 27, Low) — handed to WS3
  (structured logging work), not a WS1 deliverable. **DOCUMENTED**.

A third item, the Python dependency lockfile (item 29), is recorded as a
**DOCUMENTED** recommendation, not a WS1 deliverable.

## 2. Findings table (29 items)

| # | Item | Status | Evidence (file:line) | Severity | Impact | Fix direction |
|---|---|---|---|---|---|---|
| 1 | Wallet nonce generation | OK | `services/auth.py:42` `secrets.token_urlsafe(24)` (192-bit CSPRNG) | none | — | — |
| 2 | Nonce expiration | OK | `services/auth.py:43,62-63`; TTL `config.py:97` (300s) | none | — | — |
| 3 | Nonce reuse | OK | `services/auth.py:60,74` `used_at` single-use | none | — | — |
| 4 | Signature domain | WEAK | `services/auth.py:44-49,68` EIP-191 domain string, no chainId | Low | msg bound to `purp.win` string + single-use nonce; no explicit chain/EIP-712 separator | adopt SIWE/EIP-712 (chainId + issued-at) |
| 5 | Session expiration | OK | `services/auth.py:79,108`; TTL `config.py:98` (24h) | none | — | — |
| 6 | Session revocation | FIXED (was WEAK) | `revoked_at` checked `auth.py:108`; no revoker existed → M1 added `/auth/logout` + `/auth/logout-all` | Medium→resolved | leaked 24h token could not be invalidated | added logout endpoints (WS1 Task 5) |
| 7 | API-key hashing | OK | `credentials.py:147,168` HMAC-SHA256(pepper); sha256 legacy | none | — | — |
| 8 | API-key pepper | OK | `config.py:104-106,438-453`; no default, fail-closed `credentials.py:86-94`; versioned (≤8 prior) | none | — | — |
| 9 | Constant-time compare | FIXED (was WEAK) | keys already `hmac.compare_digest` `credentials.py:178`; admin token used `==` at 6 sites → M3 converted all to `compare_digest` | Medium→resolved | timing side-channel on `*`/is_admin token | WS1 Task 2 + fix wave (all 6 sites) |
| 10 | Key scopes | OK | `credentials.py:26-51` canonical+forbidden; enforced `runtime_auth.py:466-484` | none | forbidden scopes rejected at issue | — |
| 11 | Key environment | OK | `runtime_auth.py:38,245-256` paper/shadow/restricted_live vs deployment | none | — | — |
| 12 | Key revocation | OK | `credentials.py:481-506`; auto-revoke on terminal deployment `runtime_auth.py:257-267` | none | — | — |
| 13 | Key rotation | OK | `credentials.py:352-478` locked, idempotent, pepper-versioned | none | — | — |
| 14 | User authorization | OK | `require_wallet_principal` `auth.py:120`; `_owned_agent` `routes.py:184-188` | none | — | — |
| 15 | Agent ownership | OK | `routes.py:186,508,1107,1392` `owner_address == principal.address` (or admin) | none | — | — |
| 16 | Admin authorization | OK (hardened) | `routes.py` admin gates; token compare now constant-time (see #9) | none | — | — |
| 17 | SSE ticket expiration | OK | `sse.py:23,49,74` 60s TTL enforced atomically | none | — | — |
| 18 | SSE ticket reuse | OK | `sse.py:68-83` atomic `UPDATE…WHERE used_at IS NULL RETURNING` (single-use, race-safe) | none | — | — |
| 19 | Input validation | OK | `schemas.py` 254 Field/length constraints; `/v1/` validation handler `main.py:363-384` | none | — | — |
| 20 | Payload-size limits | FIXED (was WEAK) | cap was runtime-only `main.py` → M2 added global `global_request_size_guard` (2 MiB, `PURP_MAX_REQUEST_BYTES`) | Medium→resolved | uncapped non-runtime POST → memory-exhaustion DoS | WS1 Task 3 |
| 21 | Rate limits | OK | runtime limiter Redis/local `rate_limit.py`; preauth/per-credential `runtime_auth.py:357-385`; mutation limiter `main.py:398-411` | Low | mutation limiter per-process (edge limiter in prod) | — |
| 22 | CORS | OK | `main.py:503-513`, `config.py:395-403`; `allow_credentials=False`, anchored fullmatch regex, no wildcard | none | — | — |
| 23 | Content Security Policy / headers | FIXED (was WEAK) | none existed → backend `security_response_headers` middleware (5 headers, HSTS-gated) + frontend `out/_headers` (CSP) | Low→resolved | no defense-in-depth headers | WS1 Tasks 4 & 6 |
| 24 | XSS rendering | OK | frontend: no `dangerouslySetInnerHTML`/`innerHTML`/`eval` (React auto-escapes); CSP adds defense-in-depth | none | — | — |
| 25 | SQL injection | OK | SQLModel/SQLAlchemy ORM; only dynamic SQL is DDL from internal constants `database.py:120`, `retention.py:63,137` (bound params) | none | no user input in raw SQL | — |
| 26 | Error leakage | OK | generic 500 `main.py:387-395`; `V1Error` redacts+bounds `errors.py:63-65`; no stack traces | none | — | — |
| 27 | Logging redaction | WEAK (handed to WS3) | `redact_secrets` covers API responses/stored details `redaction.py`; ~30 `print()` in jobs/config/db bypass it | Low | operational stdout logs bypass redaction | structured JSON logging w/ redaction filter (WS3) |
| 28 | Secret storage | OK | env via pydantic `BaseSettings` `config.py:38-39`; pepper no default+fail-closed; tokens/keys stored hashed, plaintext once `credentials.py:339` | none | — | — |
| 29 | Dependency vulnerabilities | PARTIAL FIX | `python-multipart` floored `>=0.0.18` (CVE-2024-53981), installed 0.0.32; Python deps otherwise unpinned (no lockfile); frontend `next ^14.2.35` past CVE-2025-29927 | Low | unpinned Python deps = non-reproducible builds | pin/lock Python deps (DOCUMENTED recommendation) |

## 3. Remediation status (WS1 Tasks 1–8)

All eight tasks were reviewed clean. Each is tagged with its evidence
category:

- **Task 1** — Forbidden-capability matrix: 28 tests proving runtime
  credentials cannot withdraw, transfer, change vault ownership, increase
  risk limits, change fees, rotate keys, create keys, modify another
  agent, read private investor data, enable live mode, or access admin
  endpoints (all rejected 401/403). **LOCALLY EXECUTED**. Denial
  mechanism: `FORBIDDEN_RUNTIME_SCOPES` denylist + runtime Bearer not
  accepted as a valid wallet/admin principal at privileged routes. See
  Section 4 for the full matrix summary.
- **Task 2 (+fix)** — M3 constant-time admin compare at all 6 sites
  (`services/auth.py`, `v1/routes.py`, `api/routes_wallets.py`,
  `api/routes_marketplace.py`, `api/routes_execution.py`, `main.py`).
  **LOCALLY EXECUTED** (11 tests; whole-tree grep confirms no remaining
  `==` admin-token comparisons).
- **Task 3** — M2 global 2 MiB body-size cap (`PURP_MAX_REQUEST_BYTES`),
  with the existing runtime 1 MiB guard intact and binding first.
  **LOCALLY EXECUTED**.
- **Task 4** — Backend security-response headers (`X-Content-Type-Options:
  nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`,
  `X-Frame-Options: DENY`, API CSP `default-src 'none'; frame-ancestors
  'none'`; HSTS flag-gated; docs endpoints CSP-exempt). Verified present
  on success responses, 4xx responses, and unhandled-500 responses.
  **LOCALLY EXECUTED**.
- **Task 5** — M1 session logout/revocation (`POST /auth/logout`,
  `POST /auth/logout-all`), OpenAPI contract updated (+2 paths).
  **LOCALLY EXECUTED**.
- **Task 6** — Frontend `out/_headers` (CSP with `script-src 'self'`, no
  `unsafe-*` directives; `connect-src` scoped to the API origin).
  Build-verified, and the controller ran `wrangler pages dev` locally —
  headers served on `/` and `/agent/`, 0 CSP violations, 0 console errors
  (**LOCALLY EXECUTED**). Cloudflare production application of these
  headers is **UNVERIFIED** — no deploy to Cloudflare Pages occurred in
  this review.
- **Task 7** — Frontend logout wiring: revoke server-side first, then
  clear local state, fail-open on network error. **LOCALLY EXECUTED**.
- **Task 8** — `python-multipart>=0.0.18` floor (CVE-2024-53981).
  **LOCALLY EXECUTED** (installed version confirmed 0.0.32).

## 4. Forbidden-capability matrix summary (acceptance #2 evidence)

WS1 Task 1 enumerated 11 capabilities that a runtime API credential must
never be able to exercise, and added 28 passing tests proving each is
rejected:

1. Withdraw from a vault
2. Transfer vault funds
3. Change vault ownership
4. Increase risk limits
5. Change fees
6. Rotate API keys
7. Create new API keys
8. Modify another agent's configuration
9. Read another investor's private data
10. Enable live trading mode
11. Access admin-only endpoints

**Denial mechanism (two layers):**

1. **Scope denylist** — `FORBIDDEN_RUNTIME_SCOPES` in `credentials.py`
   rejects issuance of a runtime API key carrying any of these
   capabilities as a scope in the first place (`credentials.py:26-51`).
2. **Runtime-principal rejection at privileged routes** — even if a scope
   check were bypassed, the privileged routes above require a wallet or
   admin principal, and a runtime Bearer credential does not satisfy that
   check, so the request is rejected with 401/403 (`runtime_auth.py:466-
   484`).

All 28 tests pass locally (**LOCALLY EXECUTED**, WS1 Task 1).

## 5. Confirmed non-issues

- **CORS** is safe: `allow_credentials=False` combined with an anchored
  fullmatch regex — no `evil-purp.win`-style subdomain/substring bypass.
- **SSE tickets** are genuinely single-use and race-safe: the consuming
  update is an atomic `UPDATE … WHERE used_at IS NULL RETURNING`.
- **No SQL injection surface**: SQLModel/SQLAlchemy ORM throughout; the
  only dynamic SQL is DDL built from hardcoded internal constants, not
  user input.
- **No XSS sinks** in the frontend: no `dangerouslySetInnerHTML`,
  `innerHTML`, or `eval` usage; React's default auto-escaping applies.
- **Frontend `next ^14.2.35`** is past the fix for CVE-2025-29927
  (middleware authorization bypass).

## 6. Deferred and handed-off items

- **EIP-712 / chainId signature domain (item 4, Low)** — **DOCUMENTED**.
  Deferred by owner decision (2026-07-25) rather than fixed in WS1. The
  current EIP-191 domain string plus single-use, time-boxed nonce provides
  meaningful protection, but lacks an explicit chain-ID separator. Adopting
  SIWE/EIP-712 is a cross-repo change to the wallet-signing scheme (touches
  `purp-agent-kit` and any wallet-connect client code), judged higher-risk
  than the other WS1 fixes, and is scheduled as a dedicated follow-up task.
- **`print()`-call logging redaction (item 27, Low)** — **DOCUMENTED**,
  handed to WS3. `redact_secrets` already covers API responses and stored
  credential details (`redaction.py`), but roughly 30 `print()` calls in
  jobs/config/db modules write directly to stdout and bypass that
  redaction path. The fix (structured JSON logging with a redaction
  filter/handler) is scoped to WS3's logging work, not WS1.
- **Python dependency lockfile (item 29, Low)** — **DOCUMENTED**
  recommendation. Beyond the `python-multipart` floor (WS1 Task 8, fixed),
  the rest of the Python dependency set is unpinned — no lockfile — which
  makes builds non-reproducible. Not a WS1 deliverable; recorded here as a
  recommendation for a future task.

## 7. Overall severity roll-up

| Severity | Count | Disposition |
|---|---|---|
| Critical | 0 | — |
| High | 0 | — |
| Medium | 3 (M1, M2, M3) | All remediated in WS1 (Tasks 5/7, 3, 2) |
| Low | 5 (items 4, 21, 23→resolved, 27, 29) | Headers (23) resolved in WS1; EIP-712 (4) and lockfile (29) documented/deferred; logging (27) handed to WS3; rate-limiter scope (21) noted, no fix required |
| None (OK) | 21 | No action required |

## 8. UNVERIFIED ledger

This review was a **local build-and-verify pass only** — nothing was
deployed. The following were explicitly **not exercised** in this review,
and no claim above should be read as covering them:

- **Cloudflare production header application** — Task 6's CSP headers were
  confirmed locally via `wrangler pages dev`; whether Cloudflare Pages
  serves the same `_headers` file identically in production was not
  checked.
- **PostgreSQL** — all local verification ran against SQLite; no
  PostgreSQL instance was exercised.
- **Redis** — the codebase uses Redis for rate limiting and paper
  balances, but no Redis-backed path was exercised in this review.
- **GitHub Actions runners** — no CI run was triggered or inspected as
  part of this review.
- **Live alert delivery** — no alerting/notification path was exercised.
- **Concurrent load** — all local verification was sequential,
  single-client; behavior under concurrent access or load was not
  measured.
