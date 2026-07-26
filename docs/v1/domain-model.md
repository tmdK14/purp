# Purp V1 Domain Model

Purp V1 is a public paper-trading agent marketplace. The terms below are normative for new `/v1/*` contracts. Legacy launchpad names remain compatibility aliases where noted.

## Terms

- **User:** An internal Purp identity. A wallet address authenticates a user but is not the database primary key.
- **Developer:** A user who owns, versions, configures, or connects an agent runtime. This is a role, not a separate identity table.
- **Agent:** A user-owned public or private strategy identity. The existing `StrategyAgent` table is extended to own this V1 identity.
- **Agent version:** An immutable-after-activation deployable strategy/configuration contract. Launchpad profile and route versions remain authoring artifacts and do not replace it.
- **Deployment:** One agent version assigned to one runtime in paper, shadow, or restricted-live mode. The existing launchpad deployment table is extended for V1.
- **Runtime:** A developer-operated process that speaks a versioned Purp runtime protocol.
- **Runtime credential (API key):** A scoped runtime credential with the fixed syntax `purp_(test|live)_<11 base64url chars>_<43 base64url chars>`. Purp stores a unique prefix and an HMAC-SHA-256 digest under a versioned pepper, never the plaintext returned once at creation or rotation. Scopes are immutable and the credential is permanently bound to one agent, deployment, and environment.
- **Runtime principal:** The identity a runtime credential resolves to. It is disjoint from a wallet or admin principal, inherits nothing from the owning wallet, and exists only under `/v1/runtime/*`.
- **Readiness run:** An immutable server-attested record that a runtime exercised the required protocol surface. Its `historical_status` never changes; `current_validity` is derived separately at read time as `CURRENT` or `STALE`.
- **Readiness result:** The first server observation of one required readiness test, including the request ID and referenced resource that prove it. Results are immutable.
- **Vault:** The pooled paper accounting boundary for one agent. V1 permits one vault per agent and uses simulated USDC as the base asset.
- **Vault account:** A cached per-user share projection. It is rebuilt from ledger records and is not authoritative.
- **Vault share:** A fixed-precision claim on a vault's net assets. Shares have no token or on-chain representation in V1.
- **Deposit:** A proposed simulated-USDC contribution. Phase 1 defines its states but provides no execution endpoint.
- **Withdrawal:** A proposed simulated-USDC redemption. Phase 1 defines its states but provides no execution endpoint.
- **Vault transaction:** The authoritative append-only money/share ledger record for a deposit, withdrawal, fee, or compensating correction.
- **Trade intent:** A runtime's untrusted request to change exposure, described by an `action` (`open`/`increase`/`reduce`/`close`) and a `side` (`long`/`short`) — never buy/sell. In Phase 3 a live intent is executed: it runs through the risk engine to a simulated **paper** fill, producing exactly one risk decision and, on approval, an order, fill, and position update. It still grants no real-venue execution permission (`execution_mode` is always `paper` or `shadow`). A readiness-run intent keeps the Phase 2 structural-record behavior and never executes.
- **Risk decision:** The platform-owned result of evaluating one trade intent against vault limits and market state.
- **Order:** A paper or guarded venue instruction created only after approval. Phase 1 defines storage but does not create orders.
- **Fill:** An append-only execution fact associated with an order.
- **Position:** The current exposure projection derived from fills and marks.
- **NAV snapshot:** An append-only point-in-time valuation of cash, positions, fees, shares, share price, high-water mark, and drawdown.
- **High-water mark:** The greatest post-fee share price eligible for performance-fee comparison. Phase 1 stores it but performs no fee calculation.
- **Performance fee:** A fixed-precision accrual against profit above the high-water mark. Phase 1 stores configuration/accrual records but performs no settlement.
- **Agent decision:** An agent-authored summary/reason/evidence claim. It is untrusted input and never substitutes for a platform risk decision or audit fact.
- **Runtime event:** A runtime-authored operational message. Payload and message are untrusted claims.
- **Audit event:** An append-only platform fact recording actor, action, resource, before/after values, and request metadata.
- **Legacy paper vault:** The existing coin/cohort `PaperVault` forward-performance record. It is not a pooled investor vault and remains owned by the legacy marketplace.

## State transitions

Repeating the current state is accepted as an idempotent no-op. Every other absent edge is rejected by `app.v1.domain.validate_transition`.

### Agent

| From | Allowed targets |
| --- | --- |
| `draft` | `testing`, `archived` |
| `testing` | `draft`, `paper`, `failed`, `archived` |
| `paper` | `shadow`, `paused`, `failed`, `archived` |
| `shadow` | `paper`, `restricted_live`, `paused`, `failed`, `archived` |
| `restricted_live` | `paused`, `failed`, `archived` |
| `paused` | `testing`, `paper`, `shadow`, `restricted_live`, `archived` |
| `failed` | `testing`, `paused`, `archived` |
| `archived` | none |

Legacy `profiling`, `routing`, `ready`, and `live` values remain temporarily valid in the existing table for `/launchpad/*` compatibility. New V1 responses use the V1 states.

### Deployment

| From | Allowed targets |
| --- | --- |
| `pending` | `starting`, `stopped`, `failed` |
| `starting` | `running`, `degraded`, `disconnected`, `stopping`, `failed` |
| `running` | `degraded`, `disconnected`, `paused`, `stopping`, `failed` |
| `degraded` | `running`, `disconnected`, `paused`, `stopping`, `failed` |
| `disconnected` | `starting`, `running`, `paused`, `stopping`, `failed` |
| `paused` | `starting`, `running`, `stopping`, `stopped`, `failed` |
| `stopping` | `stopped`, `failed` |
| `stopped`, `failed` | none |

The launchpad adapter retains `killed` as a terminal alias of `stopped`, and `live` mode as an alias of `restricted_live`.

### Vault

`draft -> active|paused|closed`; `active -> paused|closing`; `paused -> active|closing`; `closing -> closed`; `closed` is terminal.

### Trade intent

`received -> validating|rejected|cancelled`; `validating -> approved|rejected|failed`; `approved -> ordered|cancelled|failed`; `ordered -> completed|cancelled|failed`; all other states are terminal.

### Order

`pending -> submitted|cancelled|rejected|failed`; `submitted -> partially_filled|filled|cancelled|rejected|failed`; `partially_filled -> filled|cancelled|failed`; all other states are terminal.

### Deposit and withdrawal

Both use `pending -> processing|cancelled|failed`; `processing -> completed|cancelled|failed`; `completed`, `cancelled`, and `failed` are terminal. No Phase 1 endpoint performs either operation.

## Permission boundary

Runtime credentials may request only the canonical scopes `market:read`, `vault:read`, `positions:read`, `risk:read`, `trade:propose`, `decision:write`, `logs:write`, `credits:read`, `credits:use`, and `heartbeat:write`.

`withdraw`, `transfer`, `vault:admin`, `risk:increase`, `key:create`, `key:rotate`, `fee:update`, and `owner:update` are structurally forbidden and rejected at issue time. Custody, withdrawals, transfers, risk administration, and credential administration are therefore unreachable from a runtime principal.

The Phase 1 scope names `runtime:read`, `runtime:heartbeat`, `runtime:intents:write`, and `runtime:events:write` survive only through the deprecated `/api-keys` adapter, and each maps to exactly one narrower canonical scope. No legacy scope fans out into several stronger permissions.

Agent reasoning, network messages, runtime messages, confidence, and evidence remain untrusted claims even when authenticated. Client-supplied version headers are diagnostic claims; stored credential bindings are authoritative.

Full runtime protocol reference: [`runtime-protocol.md`](runtime-protocol.md).
