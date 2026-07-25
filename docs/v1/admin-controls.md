# Purp V1 Admin Controls (WS2)

Operator reference for the fourteen state-changing admin controls added in
Phase 6 WS2 (Tasks 6-14), plus the login/credential procedure and the
emergency-flag effective-state semantics every control relies on.

Every control listed below is a state-changing HTTP endpoint under
`/v1/admin/...`, reachable via either a human `AdminSession` bearer token
(`require_admin_principal`, most controls) or the shared machine
`X-Admin-Token` (`PUT /v1/admin/feature-flags` is machine-admin only; see
"Two kinds of admin authority" below). Each is fronted by
`execute_admin_control` (`app/v1/admin_controls.py`), the single framework
every control funnels through, which enforces:

1. Authorization already happened (the endpoint's own dependency).
2. `reason` (8-500 chars, no control characters) and `confirm is True`.
3. Idempotency claim, keyed on `(endpoint, action, resource_id, reason, expected_state)`.
4. A `with_for_update()` row lock on the target.
5. The control's own mutation.
6. An audit event, in the same transaction.
7. Idempotency completion.
8. One commit -- mutation, audit event, and idempotency record land atomically, all or nothing.

Do not call these endpoints from the public static app. Every call requires
`Idempotency-Key`, `reason`, and `confirm: true` in the request body (except
where noted).

## The 14 controls

### 1. Agent pause

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/pause`
- **CLI:** `purp-admin agent pause <agent_id> --reason "..."`
- **Precondition:** the agent has at least one deployment in a
  runtime-capable status (`running`/`degraded`/`disconnected`).
- **Effect:** atomically pauses every runtime-capable deployment of the
  agent (all-or-nothing) and marks each with the `admin_paused` provenance
  marker so `resume` later acts on exactly these deployments and no others.
- **Reversibility:** reversible, via control 2 (resume).
- **Audit event:** `admin.agent.pause`.

### 2. Agent resume

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/resume`
- **CLI:** `purp-admin agent resume <agent_id> --reason "..."`
- **Precondition:** the agent has at least one deployment currently paused
  with the `admin_paused` marker (deployments paused by the owner or by risk
  are never touched).
- **Effect:** resumes exactly the admin-paused deployments whose state
  transition is legal; a deployment that cannot legally resume simply stays
  paused (never forced).
- **Reversibility:** reversible, via control 1 (pause).
- **Audit event:** `admin.agent.resume`.

### 3. Vault deposits close

- **Endpoint:** `POST /v1/admin/vaults/{vault_id}/deposits/close`
- **CLI:** `purp-admin deposits close <vault_id> --reason "..."`
- **Precondition:** the vault's `deposits_enabled` flag is currently true.
- **Effect:** sets `deposits_enabled = false`, blocking new deposit attempts
  on this vault.
- **Reversibility:** reversible, via control 4 (deposits open).
- **Audit event:** `admin.vault.deposits_close`.

### 4. Vault deposits open

- **Endpoint:** `POST /v1/admin/vaults/{vault_id}/deposits/open`
- **CLI:** `purp-admin deposits open <vault_id> --reason "..."`
- **Precondition:** the vault's `deposits_enabled` flag is currently false.
- **Effect:** sets `deposits_enabled = true`. The response also reports
  `effective_deposits_available`, which additionally requires the global
  `paper_deposits_enabled` emergency flag (control 10/11) -- opening one
  vault never overrides a global deposits-disabled flag.
- **Reversibility:** reversible, via control 3 (deposits close).
- **Audit event:** `admin.vault.deposits_open`.

### 5a. Vault close-only manual set

- **Endpoint:** `POST /v1/admin/vaults/{vault_id}/close-only/set`
- **CLI:** `purp-admin vault close-only set <vault_id> --reason "..."`
- **Precondition:** the vault's `manual` close-only source is not already
  set (`close_only_manual_set_at is NULL`); the vault's agent has at least
  one deployment.
- **Effect:** locks the vault close-only under the `manual` reason and
  records who did it (`close_only_manual_set_at`/`close_only_manual_actor`).
  Reuses the risk-state engine's monotonic-severity rule: `manual` outranks
  `paused`/`daily_loss`/`disconnected` but never `drawdown` -- if a stronger
  lock is already active, the manual provenance is still recorded but
  `close_only_reason` correctly stays at the stronger reason.
- **Reversibility:** reversible, via control 5b (close-only clear).
- **Audit event:** `admin.vault.close_only.set`.

### 5b. Vault close-only manual clear

- **Endpoint:** `POST /v1/admin/vaults/{vault_id}/close-only/clear`
- **CLI:** `purp-admin vault close-only clear <vault_id> --reason "..."`
- **Precondition:** the vault's `manual` close-only source is currently set.
- **Effect:** releases only the `manual` source. Never clears a stronger
  lock (`drawdown`) that has already taken over `close_only_reason`. If
  `manual` was still the recorded reason, re-evaluates whether a weaker
  concurrent source (`disconnected`, `daily_loss`) is independently still
  active and, if so, relabels the still-active lock to that surviving
  reason; only fully releases close-only when manual was the sole source.
- **Reversibility:** reversible, via control 5a (close-only set).
- **Audit event:** `admin.vault.close_only.clear`.

### 6. Key revoke (IRREVERSIBLE)

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/keys/{key_id}/revoke`
- **CLI:** `purp-admin key revoke <agent_id> <key_id> --reason "..."`
- **Precondition:** the key is not already revoked.
- **Effect:** revokes a single runtime API key belonging to the agent.
- **Reversibility:** **IRREVERSIBLE.** Once revoked, the credential can
  never again authenticate a runtime request; issue a new credential if the
  runtime still needs one.
- **Audit event:** `admin.key.revoke` (plus the underlying `api_key.revoke`
  event written by the shared revocation helper, in the same transaction).

### 7. Key revoke-all (IRREVERSIBLE)

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/keys/revoke-all`
- **CLI:** `purp-admin key revoke-all <agent_id> --reason "..."`
- **Precondition:** none -- calling this with no eligible keys left is not
  an error; it reports `revoked_key_count: 0`.
- **Effect:** revokes every currently non-revoked runtime API key belonging
  to the agent, all at once, atomically.
- **Reversibility:** **IRREVERSIBLE.** Same as control 6, applied to every
  key in one call.
- **Audit event:** `admin.key.revoke_all`.

### 8a. Market disable

- **Endpoint:** `POST /v1/admin/markets/{market_id}/disable`
- **CLI:** `purp-admin market disable <market_id> --reason "..."`
- **Precondition:** the market is not already admin-disabled.
- **Effect:** sets `markets.admin_disabled = true`, independent of
  `is_active` (the venue-listing signal the stale-market job manages). The
  runtime trade-intent chokepoint rejects new `open`/`increase` intents on
  this market with `MARKET_DISABLED`; `reduce`/`close` keep flowing so a
  vault can still de-risk out of it.
- **Reversibility:** reversible, via control 8b (market enable).
- **Audit event:** `admin.market.disable`.

### 8b. Market enable

- **Endpoint:** `POST /v1/admin/markets/{market_id}/enable`
- **CLI:** `purp-admin market enable <market_id> --reason "..."`
- **Precondition:** the market is currently admin-disabled.
- **Effect:** clears ONLY `markets.admin_disabled` back to false. Never
  forces `is_active` true -- a re-enabled market can still read
  `is_active=false` if the stale-market job has independently judged it
  stale.
- **Reversibility:** reversible, via control 8a (market disable).
- **Audit event:** `admin.market.enable`.

### 9. Paper trading emergency disable / enable

- **Endpoints:** `POST /v1/admin/flags/paper-trading/disable`,
  `POST /v1/admin/flags/paper-trading/enable`
- **CLI:** `purp-admin paper-trading disable --reason "..."` /
  `purp-admin paper-trading enable --reason "..."`
- **Precondition:** disable requires the flag not already disabled; enable
  requires an existing global override to clear.
- **Effect:** disable narrows the global `paper_trading_enabled` emergency
  flag, blocking new `open`/`increase` runtime trade intents at the
  chokepoint. Enable clears the global override, restoring the environment
  baseline -- see "Emergency-flag effective-state semantics" below; it can
  NEVER force-enable trading if the environment itself has it disabled.
- **Reversibility:** reversible (disable/enable are each other's inverse).
- **Audit event:** `admin.flag.paper_trading.disable` /
  `admin.flag.paper_trading.enable`.

### 10. Paper deposits emergency disable / enable

- **Endpoints:** `POST /v1/admin/flags/paper-deposits/disable`,
  `POST /v1/admin/flags/paper-deposits/enable`
- **CLI:** `purp-admin deposits-global disable --reason "..."` /
  `purp-admin deposits-global enable --reason "..."`
- **Precondition:** same shape as control 9, for `paper_deposits_enabled`.
- **Effect:** disable blocks new deposits at the real deposit gate
  (`vaults/deposits.py`); enable clears the global override only.
- **Reversibility:** reversible.
- **Audit event:** `admin.flag.paper_deposits.disable` /
  `admin.flag.paper_deposits.enable`.

### 11. Paper withdrawals emergency disable / enable

- **Endpoints:** `POST /v1/admin/flags/paper-withdrawals/disable`,
  `POST /v1/admin/flags/paper-withdrawals/enable`
- **CLI:** `purp-admin withdrawals-global disable --reason "..."` /
  `purp-admin withdrawals-global enable --reason "..."`
- **Precondition:** same shape as control 9, for `paper_withdrawals_enabled`.
- **Effect:** disable blocks new withdrawals at the real withdrawal gate
  (`vaults/withdrawals.py`); enable clears the global override only.
- **Reversibility:** reversible.
- **Audit event:** `admin.flag.paper_withdrawals.disable` /
  `admin.flag.paper_withdrawals.enable`.

### 12a. Performance-under-review mark

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/performance/under-review/mark`
- **CLI:** `purp-admin agent under-review mark <agent_id> --reason "..."`
- **Precondition:** the agent is not already marked.
- **Effect:** sets `strategy_agents.performance_under_review_at = now`. The
  public agent projection then exposes `performance_under_review=true` and
  the timestamp, but **never** the private `reason` -- that is written ONLY
  into the audit event's `after` payload, never into the response body or
  any public projection. A marked agent is excluded from the ranked/explore
  marketplace query; historical marketplace-metrics rows are never deleted
  or skipped.
- **Reversibility:** reversible, via control 12b (clear).
- **Audit event:** `admin.agent.performance_under_review.mark`.

### 12b. Performance-under-review clear

- **Endpoint:** `POST /v1/admin/agents/{agent_id}/performance/under-review/clear`
- **CLI:** `purp-admin agent under-review clear <agent_id> --reason "..."`
- **Precondition:** the agent is currently marked.
- **Effect:** sets `performance_under_review_at = NULL`, restoring the
  agent's eligibility for the ranked/explore marketplace set. Same
  reason-privacy rule as 12a.
- **Reversibility:** reversible, via control 12a (mark).
- **Audit event:** `admin.agent.performance_under_review.clear`.

### 13. Vault NAV recalculate

- **Endpoint:** `POST /v1/admin/vaults/{vault_id}/nav/recalculate`
- **CLI:** `purp-admin vault nav-recalculate <vault_id> --reason "..."`
- **Precondition:** required marks are available and fresh; otherwise the
  control refuses with `409 NAV_UNAVAILABLE` (not a 500), leaving the
  vault's cached NAV/share_price and snapshot history untouched.
- **Effect:** recomputes and appends ONE authoritative `NavSnapshot`
  (`trigger=admin_manual_recalculation`) using the same Phase 4 accounting
  path (`compute_nav`/`record_snapshot`) every other NAV consumer uses. No
  historical snapshot or ledger row is ever mutated. The vault row is locked
  for the duration, so it cannot race a concurrent accounting-job snapshot
  or another admin recalculation.
- **Reversibility:** append-only (a new snapshot is appended; nothing is
  reversed or undone -- there is no "control 13b").
- **Audit event:** `admin.vault.nav_recalculate`.

### 14. Reconciliation diagnostics (read-only)

- **Endpoint:** `POST /v1/admin/reconciliation/run`
- **CLI:** `purp-admin reconcile --scope <vault|agent|market|accounting-period|global> [--vault-id ... | --agent-id ... | --market-id ... | --period-key ...] [--checks ...] --reason "..."`
- **Precondition:** the named scope target (vault/agent/market) exists;
  every non-`global` scope member requires its matching target field, so a
  missing target 422s before the endpoint body is even constructed -- it can
  never silently widen to `global`.
- **Effect:** computes structured accounting/domain mismatches for the
  requested scope and checks. **READ-ONLY** with respect to domain and
  accounting state -- the only writes are the framework's audit event and
  idempotency record. `dry_run` defaults to (and is validation-pinned at)
  `true`; WS2 has no remediation path, so an explicit `dry_run=false` is
  rejected at request validation.
- **Reversibility:** not applicable (no mutation to reverse).
- **Audit event:** `admin.reconciliation.run` (records scope, checks,
  mismatch count, duration, and result; the mismatch list itself is
  returned in the response body only, not the permanent audit trail).

## Login and credential procedure

Two distinct kinds of admin authority exist and are never conflated:

- **Machine admin** -- a shared, deployment-wide secret (`X-Admin-Token`
  header) for cron/CI/automation. Identifies *a* trusted caller, never a
  specific human. Read from the `PURP_ADMIN_MACHINE_TOKEN` environment
  variable by the CLI; never written to the keychain or disk.
- **Human admin** -- a wallet-signed `AdminSession` bearer token
  (`Authorization: Bearer purp_adm_...`), re-checked against the live
  `settings.admin_address_list` allowlist on every call. Authority is
  withdrawn immediately if the wallet leaves the allowlist, independent of
  session expiry (default TTL 15 minutes, `admin_session_ttl_minutes`).

Presenting both credentials on one request is rejected outright (never
resolved by precedence).

### `purp-admin login` (loopback-nonce wallet flow)

```
python -m purp_admin login [--base-url ...] [--principal ...] [--one-shot]
```

1. The CLI starts a short-lived HTTP listener bound to `127.0.0.1` only, on
   a random port.
2. It generates a fresh, local-only `state` value and a PKCE verifier/
   challenge pair (never logged; only the state *hash* and the PKCE
   *challenge* leave the process before the final exchange).
3. `POST /auth/admin/login-requests` registers the pending login with the
   server, supplying only the PKCE challenge and the state hash.
4. The operator's browser (already holding an ordinary wallet session) opens
   the approval URL and calls `POST /auth/admin/login-requests/{id}/approve`.
   This step is the one place a plain wallet session is legitimately
   sufficient -- it never returns an admin token, only a one-use exchange
   code via a loopback redirect.
5. The loopback listener receives the redirect with the exchange code and
   calls `POST /auth/admin/exchange` with the code, its own PKCE verifier,
   and its own plaintext state. The code is single-use (atomic conditional
   `UPDATE ... WHERE consumed_at IS NULL`); only then is the admin bearer
   token minted.
6. The resulting token is persisted **only** via the OS keychain
   (`keyring`), under principal-scoped storage. There is no plaintext file
   fallback: if the OS keychain backend is unavailable, persistent login
   **fails closed** with `CredentialStoreUnavailable` rather than silently
   degrading to disk storage. Pass `--one-shot` to keep the token in
   process memory only (gone when the process exits, never touches the
   keychain or disk).

### `purp-admin logout`

```
python -m purp_admin logout [--all] [--one-shot]
```

Deletes the locally stored credential (from whichever store principal used)
and revokes the corresponding server-side session
(`POST /auth/admin/logout`, or `POST /auth/admin/logout-all` with `--all`).
Both `logout` endpoints require a real human `AdminSession` -- they are not
part of the unauthenticated login-bootstrap sequence.

### Machine `X-Admin-Token` for CI

Set `PURP_ADMIN_MACHINE_TOKEN` in the CI environment; the CLI reads it
directly and never touches the human-admin credential store (keychain or
memory) in this mode. The server compares it constant-time against
`settings.admin_token`; an unset `admin_token` disables the machine-admin
path entirely (`503`).

### Every control command's built-in safety rails

Regardless of credential kind, `purp-admin`'s control runner
(`commands/controls.py`) always:

- requires a non-empty `--reason` (forwarded to the server, which enforces
  8-500 chars, no control characters);
- prints a preview (target, change, environment, principal) before asking
  for confirmation, and unmistakably labels `key revoke`/`key revoke-all` as
  `IRREVERSIBLE`;
- requires interactive confirmation (`y`/`yes`) unless `--confirm`/`--yes`
  is passed, and `--non-interactive` without `--confirm`/`--yes` fails
  cleanly (for CI) rather than hanging on a prompt;
- refuses to act against a production target unless `--environment
  production` was passed explicitly -- never inferred from the base URL;
- auto-generates an `Idempotency-Key` (overridable via `--idempotency-key`);
- never prints secrets (`redact.py` redacts the response before display).

## Emergency-flag effective-state semantics

The three emergency flags enforced by controls 9-11
(`paper_trading_enabled`, `paper_deposits_enabled`, `paper_withdrawals_enabled`)
resolve via `emergency_flag_state` (`app/v1/feature_flags.py`) with one rule:

```
effective = env_baseline AND (global_override is not False)
```

- **`env_baseline`** is the environment/config default for the flag (see
  `docs/v1/feature-flags.md`).
- **`global_override`** is `True`/`False` if a global `FeatureFlagOverride`
  row exists, else `None` (no override).
- **`effective`** is the env baseline **narrowed** by the global override:
  a disable override can turn an env-enabled flag off, but an override can
  **never force-enable** a flag the environment has disabled.

Concretely:

- **Disable** (`.../disable`) always upserts the global override to
  `enabled=False`. This always narrows `effective` to `false`, regardless
  of `env_baseline`.
- **Enable** (`.../enable`) always **clears** the global override row
  entirely -- it never writes `enabled=True`. `effective` afterward reverts
  to `env_baseline`; if the environment itself has the flag disabled,
  calling `.../enable` leaves the flag effectively disabled (correctly --
  an admin override can never override the environment's own kill switch).

Every response from controls 9-11 reports `env_baseline`, `global_override`,
and `effective` together, so an operator can always see *why* a flag is (or
is not) effectively on. The vault-scoped deposits-open control (4) uses the
identical resolver to compute `effective_deposits_available`, so a vault's
local `deposits_enabled=true` display can never be mistaken for "actually
accepting deposits" while the global flag is off.
