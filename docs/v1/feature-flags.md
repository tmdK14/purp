# Purp V1 Feature Flags

Feature flags are backend policy. Hiding a frontend button never authorizes an action.

| Environment variable | Flag | Default |
| --- | --- | --- |
| `PURP_AGENT_CREATION_ENABLED` | `agent_creation_enabled` | `true` |
| `PURP_CUSTOM_AGENTS_ENABLED` | `custom_agents_enabled` | `true` |
| `PURP_TEMPLATE_AGENTS_ENABLED` | `template_agents_enabled` | `true` |
| `PURP_PAPER_TRADING_ENABLED` | `paper_trading_enabled` | `true` |
| `PURP_SHADOW_MODE_ENABLED` | `shadow_mode_enabled` | `true` |
| `PURP_PAPER_DEPOSITS_ENABLED` | `paper_deposits_enabled` | `false` |
| `PURP_PAPER_WITHDRAWALS_ENABLED` | `paper_withdrawals_enabled` | `false` |
| `PURP_DEVELOPER_FEES_ENABLED` | `developer_fees_enabled` | `false` |
| `PURP_RESTRICTED_LIVE_ENABLED` | `restricted_live_enabled` | `false` |
| `PURP_PUBLIC_LIVE_ENABLED` | `public_live_enabled` | `false` |
| `PURP_AGENT_NETWORK_ENABLED` | `agent_network_enabled` | `true` |

Paper deposits, withdrawals, and developer-fee behavior default off because Phase 1 defines storage only. Restricted and public live always default off.

## Resolution precedence

Highest to lowest:

1. Agent database override.
2. User database override.
3. Global database override.
4. Environment global default.
5. If the environment default is false, an optional enable-only user or agent allowlist.

Database overrides can explicitly enable or disable. Environment allowlists only enable a named subject beneath a false global default. Malformed allowlist JSON fails closed.

Allowlists are JSON maps from flag name to subject IDs:

```dotenv
PURP_FEATURE_FLAG_USER_ALLOWLISTS={"custom_agents_enabled":["0xabc..."]}
PURP_FEATURE_FLAG_AGENT_ALLOWLISTS={"shadow_mode_enabled":["42"]}
```

Administrative overrides use `PUT /v1/admin/feature-flags`, require the server-side admin principal plus `Idempotency-Key`, and write an audit event with before/after state. Do not call this endpoint from the public static app.

## Enforcement

- `/v1/agents` checks creation plus custom/template flags.
- The legacy `/launchpad/agents` adapter checks the same creation flag.
- Legacy launchpad deployment creation checks paper, shadow, or restricted-live according to requested mode.
- Future deposit, withdrawal, fee, public-live, and agent-network mutations must use `resolve_feature_flag()` in the backend before doing work.
