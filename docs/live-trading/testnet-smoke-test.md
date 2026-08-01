# Robinhood Chain Lighter testnet smoke test (Plan 2)

A manual, read-only verification that the Plan 2 read stack talks to the live
Robinhood Chain Lighter **testnet** exactly as the fixtures model it. It is a
hand-run operator tool, **not** part of normal CI.

## Purpose

Confirm end to end that `config -> LighterReadClient -> LighterReadGateway ->
reconciliation diff` reaches `https://api.rh-testnet.lighter.xyz` and parses the
live wire shapes for the public reads, and (when a Plan 3 read token is
supplied) the authenticated reads. It exists so we can prove the fixtures match
reality without waiting for the full live-trading path.

## Command

```bash
PURP_LIGHTER_SMOKE=1 \
PURP_LIGHTER_SMOKE_ACCOUNT_INDEX=<int> \
[PURP_LIGHTER_SMOKE_READ_TOKEN=<bearer>] \
python scripts/lighter_testnet_smoke.py
```

## Environment variables

| Variable | Required | Meaning |
| --- | --- | --- |
| `PURP_LIGHTER_SMOKE` | yes | Opt-in gate. Must be `1` or `true`. Absent/empty -> the script prints `SKIPPED` and exits 0. |
| `PURP_LIGHTER_SMOKE_ACCOUNT_INDEX` | yes | Integer subaccount index to read. Absent -> safe skip (exit 0). |
| `PURP_LIGHTER_SMOKE_READ_TOKEN` | no | Bearer token for authenticated reads (orders/trades). Absent -> those steps report `SKIP`, never `FAIL`. |

The account index is operator-supplied and is echoed in the report. No address,
API key, or token is ever printed.

## Read-only boundary (hard requirement)

Every venue interaction is an authenticated or public **GET**. The script:

- never creates an API key;
- never binds or reads a signing key;
- never signs an order;
- never transmits a transaction;
- never revokes, amends, or withdraws an order;
- never changes any venue state.

It reuses only the Plan 2 read components (`LighterReadClient`,
`LighterReadGateway`, `lighter_base_url`, and `app.trading.reconciliation.diff`)
and a smoke-only read-auth port that returns the supplied token or an empty
string. An empty token makes the client omit the `Authorization` header, which
is exactly what the public testnet endpoints require. The script imports nothing
from the execution or live-agent layers and constructs no signer.

## Endpoints exercised

Public on testnet (no auth needed): `systemConfig`, `orderBookDetails`,
`nextNonce`, `account`.

Authenticated (need a Plan 3 read token; return code `20001` without one):
`accountActiveOrders`, `accountInactiveOrders`, `trades`. When no token is
supplied these steps are reported as `SKIP` with the reason
"auth required — obtained only behind the Plan 3 signer". Their parsing is fully
covered by the fixture-backed unit tests in
`apps/api/app/tests/venues/lighter/test_read_gateway.py`.

## Checks

1. `systemConfig` reachable (public, HTTP 200).
2. market metadata (`get_market_snapshot` -> N markets).
3. `nextNonce` for the account (public).
4. account snapshot (`get_account_snapshot` -> collateral + positions count).
5. active orders (auth) — SKIP without a token.
6. inactive orders (auth) — SKIP without a token.
7. trades / fills (auth) — SKIP without a token.
8. positions + balances (derived from the account snapshot already read).
9. reconciliation preview (READ-ONLY, no DB, no venue writes): diffs the venue
   positions against an empty local view and the venue open orders against an
   empty local set, plus a fresh (age 0) stale-data check, then reports whether
   `exposure_change_allowed` would be True and lists any incident reasons.

## Interpreting the report

- Each step prints `[PASS]`, `[FAIL]`, or `[SKIP]` with a sanitized detail line.
- The footer prints `N/M checks passed (K skipped)` and a final `RESULT` line.
- The reconciliation preview diffs against **zero** local state, so if the
  subaccount holds any position or open order it will legitimately report
  `POSITION_MISMATCH` / `ORDER_MISMATCH` incidents and
  `exposure_change_allowed=False`. That is expected: the preview exercises the
  diff path, it is not asserting a reconciled account.
- Exit code is `0` on success and on every safe-skip path. It is non-zero only
  when a reachable **public** read failed (network or parse). Skipped
  authenticated reads never fail the run.

## CI status

This script is **not** wired into any CI workflow. It only does work when the
operator explicitly sets `PURP_LIGHTER_SMOKE=1` and an account index; otherwise
it exits 0 without any network call. The CI-safe guard test
`apps/api/app/tests/test_lighter_smoke_skips.py` asserts the safe-skip behavior
and that the script contains no state-changing or signing tokens.
