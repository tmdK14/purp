# Purp V1 Authentication & Sessions

Purp has **two independent authentication systems** plus a separate admin
authority. Neither principal substitutes for the other, and authorization is
always derived from stored server-side associations, never from client-supplied
identity. This is normative in
[`runtime-protocol.md`](runtime-protocol.md#two-authentication-systems); this
page summarizes the surfaces and points at the code.

| System | Credential | Surface | Resolves to |
| --- | --- | --- | --- |
| Wallet session | opaque bearer token | `/v1/agents/*`, `/v1/vaults/*` | a user identity and its owned resources |
| Runtime key | `Authorization: Bearer purp_(test\|live)_...` | `/v1/runtime/*` only | one credential → agent, deployment, environment, immutable scopes |
| Admin | `X-Admin-Token` (machine) or `AdminSession` bearer (human) | `/v1/admin/*` | a trusted caller (machine) or an allowlisted human |

A wallet session presented to `/v1/runtime/*` is rejected; a runtime key
presented to management or admin endpoints is rejected. A runtime principal
never inherits the owning wallet's permissions.

## Wallet-signature login & sessions

- Wallet authentication issues **opaque bearer tokens whose hashes are stored in
  PostgreSQL** (never the plaintext). The login/nonce/verify flow lives under
  `/auth/*`; the session token is presented as `Authorization: Bearer ...` on
  the management surface (`app/v1/routes.py`, `require_wallet_principal` /
  `require_principal`).
- Management mutations additionally require an owner scope (e.g.
  `account:trade` for state-changing agent/version/deployment/credential calls,
  `account:read` for reads) and an `Idempotency-Key` header of 8–128 characters.
- A wallet session is scoped to the user's **owned** resources: every management
  route resolves the agent via `_owned_agent(...)` and 404s an agent the caller
  does not own, indistinguishably from one that does not exist.

## Runtime credentials

Runtime keys authenticate `/v1/runtime/*` only and are the credential your agent
process holds. Full syntax, storage, and lifecycle are normative in
[`runtime-protocol.md`](runtime-protocol.md#runtime-key-syntax); in summary:

- **Syntax:** `purp_(test|live)_<11 base64url chars>_<43 base64url chars>`. The
  environment marker is operator clarity only and grants no permission; stored
  environment and scopes are authoritative.
- **Storage:** an HMAC-SHA-256 digest of the full plaintext, keyed by a versioned
  deployment pepper. Plaintext is **never persisted**. Pepper settings are named
  in `.env.example` and `apps/api/app/config.py`; no secret value is in the repo.
- **Show once.** The plaintext is returned only by
  `POST /v1/agents/{agent_id}/keys` (issue) and `.../keys/{key_id}/rotate`.
  Listings, replays, readiness evidence, logs, errors, and audit events contain
  at most the key prefix. A lost key must be rotated.
- **Deployment-bound & immutable scopes.** Each key is permanently bound to one
  agent, one deployment, and one environment; the scope set is fixed at issue
  time. Requesting a forbidden or unavailable scope is `422 SCOPE_DENIED`.
- **Canonical scopes:** `market:read vault:read positions:read risk:read
  trade:propose decision:write logs:write credits:read credits:use
  heartbeat:write`. **Structurally forbidden** (rejected at issue): `withdraw
  transfer vault:admin risk:increase key:create key:rotate fee:update
  owner:update` — a runtime key can never request custody, withdrawals,
  transfers, risk administration, or key administration.

### `PURP_AGENT_API_KEY` and redaction

- Your agent process reads the runtime key from the `PURP_AGENT_API_KEY`
  environment variable. It is **env-only**: the agent-kit CLI stores connection
  *metadata only* and never writes the credential to disk (see
  [`sdk-guide.md`](sdk-guide.md)).
- Redaction is layered across the SDK, request validation, backend redaction,
  structured log filtering, and error reporting; it covers Purp keys, bearer
  tokens, `Authorization` headers, common model-provider keys, and `.env`
  assignments (`app/v1/redaction.py`). Error `message`/`details` are redacted
  and bounded and never echo a presented credential (`app/v1/errors.py`).

## Admin authentication

Two distinct kinds of admin authority exist and are never conflated. Full
procedure is in [`admin-controls.md`](admin-controls.md#login-and-credential-procedure).

- **Machine admin** — a shared deployment-wide secret sent as the `X-Admin-Token`
  header, for cron/CI/automation. The CLI reads it from
  `PURP_ADMIN_MACHINE_TOKEN` and never writes it to keychain or disk. The server
  compares it constant-time against `settings.admin_token`; an unset token
  disables the machine-admin path entirely (`503`). `PUT /v1/admin/feature-flags`
  is machine-admin only.
- **Human admin** — a wallet-signed `AdminSession` bearer token
  (`Authorization: Bearer purp_adm_...`) obtained through the `purp-admin login`
  **loopback-nonce** flow (listener bound to `127.0.0.1`, PKCE, single-use
  exchange code). The token is persisted only via the OS keychain
  (`keyring`) — there is no plaintext file fallback; it **fails closed** if the
  keychain is unavailable. `--one-shot` keeps it in process memory only. The
  wallet is re-checked against `settings.admin_address_list` on **every** call,
  so authority is withdrawn immediately when a wallet leaves the allowlist,
  independent of session expiry (default 15 min).

Presenting both an admin token and an admin session on one request is rejected
outright. Admin controls each require `Idempotency-Key`, a `reason` (8–500
chars), and `confirm: true`; see [`admin-controls.md`](admin-controls.md).

## SSE tickets

The owner event stream never carries a bearer token or runtime key in the URL.
`POST /v1/agents/{agent_id}/stream-ticket` mints a one-minute, single-use,
agent-scoped ticket spent by `GET /v1/agents/{agent_id}/events?ticket=...`
(see [`runtime-protocol.md`](runtime-protocol.md#owner-event-stream)).
