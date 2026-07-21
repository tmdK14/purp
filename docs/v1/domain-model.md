# Purp V1 Domain Model

Purp V1 is a public paper-trading agent marketplace. The terms below are normative for new `/v1/*` contracts. Legacy launchpad names remain compatibility aliases where noted.

## Terms

- **User:** An internal Purp identity. A wallet address authenticates a user but is not the database primary key.
- **Developer:** A user who owns, versions, configures, or connects an agent runtime. This is a role, not a separate identity table.
- **Agent:** A user-owned public or private strategy identity. The existing `StrategyAgent` table is extended to own this V1 identity.
- **Agent version:** An immutable-after-activation deployable strategy/configuration contract. Launchpad profile and route versions remain authoring artifacts and do not replace it.
- **Deployment:** One agent version assigned to one runtime in paper, shadow, or restricted-live mode. The existing launchpad deployment table is extended for V1.
- **Runtime:** A developer-operated process that speaks a versioned Purp runtime protocol.
- **API key:** A scoped runtime credential. Purp stores a prefix and SHA-256 hash, never the plaintext returned at creation/rotation.
- **Vault:** The pooled paper accounting boundary for one agent. V1 permits one vault per agent and uses simulated USDC as the base asset.
- **Vault account:** A cached per-user share projection. It is rebuilt from ledger records and is not authoritative.
- **Vault share:** A fixed-precision claim on a vault's net assets. Shares have no token or on-chain representation in V1.
- **Deposit:** A proposed simulated-USDC contribution. Phase 1 defines its states but provides no execution endpoint.
- **Withdrawal:** A proposed simulated-USDC redemption. Phase 1 defines its states but provides no execution endpoint.
- **Vault transaction:** The authoritative append-only money/share ledger record for a deposit, withdrawal, fee, or compensating correction.
- **Trade intent:** A runtime's untrusted request to change exposure. It is not an order and grants no execution permission.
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

Runtime API keys may request only `runtime:read`, `runtime:heartbeat`, `runtime:intents:write`, and `runtime:events:write`. Custody, withdrawals, transfers, risk administration, and key administration are structurally unavailable. Agent reasoning, network messages, runtime messages, confidence, and evidence remain untrusted claims even when authenticated.
