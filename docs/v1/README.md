# Purp V1 Documentation Set

The 18-document Purp V1 developer and operator documentation set (Phase 6 WS6).
Five documents are **new in WS6**; the other 13 are existing documents reused
because they already satisfy their slot. The intended site is
[`docs.purp.win`](../../mkdocs.yml) — authored here, **not deployed**
(UNVERIFIED). Everything is paper-only: live trading is disabled and no real
money is involved.

| # | Document | New in WS6 | Description |
| --- | --- | --- | --- |
| 1 | [Quickstart](quickstart.md) | ✅ new | Clean-env agent create → connect → heartbeat → paper-intent, ending at `EXECUTION_DISABLED`. |
| 2 | [Authentication & sessions](authentication.md) | ✅ new | Wallet login, runtime credentials (`PURP_AGENT_API_KEY`, scopes, redaction), admin auth. |
| 3 | [Agent lifecycle](agent-lifecycle.md) | ✅ new | Create → version → activate → deploy → pause/resume → archive, with state models. |
| 4 | [Runtime protocol](runtime-protocol.md) | reused | Normative paper-only `/v1/runtime/*` protocol: auth, scopes, heartbeat, intents, readiness. |
| 5 | [API contract](api-contract.md) | reused | OpenAPI source of truth, error bodies, versioning, public marketplace surface. |
| 6 | [Execution model](execution-model.md) | reused | Deterministic pessimistic paper pricing, fills, slippage, fees, funding. |
| 7 | [Vault accounting](vault-accounting.md) | reused | NAV, shares, deposits/withdrawals, fee accounting (decimal-string invariants). |
| 8 | [Domain model](domain-model.md) | reused | Core entities, relationships, and canonical state vocabulary. |
| 9 | [Admin controls](admin-controls.md) | reused | The 14 state-changing admin controls, admin auth, emergency-flag semantics. |
| 10 | [Observability](observability.md) | reused | Metrics, logging, request IDs, and the token-gated `/metrics` surface. |
| 11 | [Feature flags](feature-flags.md) | reused | Flag catalog, resolution precedence, enforcement (live flags default off). |
| 12 | [Security review](security-review.md) | reused | Trust boundaries, credential handling, redaction, threat notes. |
| 13 | [Deploy config](deploy-config.md) | reused | Deployment topology and dev/staging/prod separation (WS5). |
| 14 | [Alerts](alerts.md) | reused | Alerting rules and operator response expectations. |
| 15 | [Database](database.md) | reused | Schema, migrations, and database operational guidance. |
| 16 | [Reconciliation & recovery](runbooks/reconciliation.md) | reused | Reconciliation and recovery runbooks ([recovery](runbooks/recovery.md)). |
| 17 | [Error codes & idempotency](error-codes.md) | ✅ new | The `ErrorCode` catalog plus idempotency and rate-limit rules for SDK consumers. |
| 18 | [SDK guide](sdk-guide.md) | ✅ new | Using `@purp/agent-kit`: install, connect, heartbeat loop, submit intent, readiness. |

New in WS6: documents **1, 2, 3, 17, 18**. The remaining 13 are reused existing
documents.

## Start here

- New integrators: [Quickstart](quickstart.md) → [SDK guide](sdk-guide.md) →
  [Authentication](authentication.md) → [Error codes](error-codes.md).
- Operators: [Admin controls](admin-controls.md) →
  [Feature flags](feature-flags.md) → [Observability](observability.md) →
  [Deploy config](deploy-config.md) → [Alerts](alerts.md).
- Protocol depth: [Runtime protocol](runtime-protocol.md) →
  [Execution model](execution-model.md) → [API contract](api-contract.md).
