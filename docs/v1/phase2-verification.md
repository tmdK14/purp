# Phase 2 Verification Evidence

Every row below was produced by a command executed against the heads named in
this document. Nothing here is inferred from a workflow definition. Anything not
actually executed is marked **UNVERIFIED**, including checks whose definitions
exist and look correct.

**A workflow definition is not execution evidence.** No GitHub Actions run has
occurred for any commit in this document.

## Heads under verification

| Repository | Branch | Head |
| --- | --- | --- |
| purp (backend) | codex/v2-runtime-sdk-impl | `dd0a80a341ac2a50671d17d2db713f82a35f17a7` |
| purp-agent-kit | codex/v2-sdk-cli | `cb23379efdf7ac3ac4e284efe872af4842244a1d` |
| purp-app (frontend) | codex/v2-developer-onboarding | `4f417c3b67fa0a242ef373e55d9c903b933b88a4` |

The backend row names the commit every result below was executed against.
Commits after it on this branch that touch only `docs/` — including the one
carrying this document — change no code and no OpenAPI artifact, so they do not
affect any result here and no consumer pin needs to move for them. Verify with
`git diff --stat dd0a80a..HEAD`, which must show `docs/` paths only.

None of these commits has been pushed. purp-agent-kit has no configured git
remote.

## Execution environment

| Component | Version |
| --- | --- |
| OS | Windows 10 Pro 10.0.19045 |
| Python | 3.14.0 |
| Node | 24.13.1 |
| npm | 11.8.0 |
| Database under test | SQLite |

Every result below was produced on this single Windows/SQLite/Node 24
configuration. Linux, PostgreSQL, Redis, and Node 20 results do not exist.

## Contract state

| Check | Result |
| --- | --- |
| `purp/openapi/openapi.json` SHA-256 | `D0AB8523006F49A6CD8D4893405DB92240E8480720DAE2828AF5C7DCE99971A4` |
| Size | 553,989 bytes |
| `purp-app/openapi/openapi.json` | Byte-identical (same SHA-256 and size) |
| `python scripts/export_openapi.py --check` | Passed — "OpenAPI is current" |
| Agent-kit `npm run protocol:check` against the backend artifact | Passed — "no drift detected" |
| Frontend `npm run api:check` | Passed — synchronized, `openapi-typescript --check` clean |

## Backend — executed

| Check | Command | Result |
| --- | --- | --- |
| Full suite | `python -m pytest -q` | **758 passed**, 26 warnings, 342.85s |
| OpenAPI drift | `python scripts/export_openapi.py --check` | Passed |
| Fresh migration | `alembic upgrade head` on an empty SQLite database | Passed, 8 migrations to `74ac0c85427e` |
| Migration completeness | `alembic check` | Passed — "No new upgrade operations detected" |
| Whitespace | `git diff --check fe0a1cd..HEAD` | Passed |

The 26 warnings are one Starlette `TestClient` deprecation and 25 SQLAlchemy
SQLite datetime-adapter deprecations. Both are pre-existing.

## Live packed-SDK gate — executed

| Property | Value |
| --- | --- |
| Command | `python scripts/verify_live_sdk.py --agent-kit <kit> --expected-agent-kit-revision cb23379efdf7ac3ac4e284efe872af4842244a1d` |
| Pinned revision | Matches the agent-kit head exactly and matches the CI pin |
| Transport | Real `uvicorn.Server` on 127.0.0.1, packed `@purp/cli` tarball installed into an external consumer |
| Readiness header | `X-Purp-Readiness-Run` |
| Attestations reaching `passed` | **All ten** |
| Final run status | `readiness_status=passed` |
| Exit code | 0 |

The ten attestations observed: `authentication`, `context`, `decision_write`,
`duplicate_idempotency`, `heartbeat`, `intent_schema`, `invalid_market`,
`log_write`, `market_data`, `risk_limits`.

## Agent kit — executed

| Check | Command | Result |
| --- | --- | --- |
| Full suite | `npm test` | **292 passed**, 12 files |
| Types | `npx tsc --noEmit` | Passed |
| Build | `npm run build` | Passed |
| Packed artifacts | `npm run pack:verify` | Passed |
| Production dependencies | `npm audit --omit=dev` | 0 vulnerabilities |
| Protocol drift | `npm run protocol:check` | Passed |

Publication safety: all four packed artifacts assert `version === "0.2.0"` and
`private === true`. This was confirmed by mutation — removing `private` from
`@purp/sdk` made `pack:verify` fail with "sdk must stay private until explicit
release authority", and the flag was then restored.

## Frontend — executed

| Check | Command | Result |
| --- | --- | --- |
| Contract | `npm run api:check` | Passed |
| Types | `npx tsc --noEmit` | Passed |
| Unit/component | `npm test` | **39 passed**, 7 files |
| Browser | `npm run test:e2e` (Playwright Chromium) | **3 passed** |
| Static export | `npm run build` | Passed, 12/12 pages prerendered |
| Whitespace | `git diff --check ecb2e33..HEAD` | Passed |

## UNVERIFIED

Each item below has a CI definition that has never been executed. None may be
described as passing.

| Gate | Status | Why |
| --- | --- | --- |
| PostgreSQL 16 migration, concurrency and race gates | **UNVERIFIED** | Never executed; no PostgreSQL service was run |
| Redis 7 shared-limiter gate | **UNVERIFIED** | Never executed; no Redis service was run |
| Redis 7 required-outage fail-closed gate | **UNVERIFIED** | Never executed |
| Ubuntu/POSIX process-group termination | **UNVERIFIED** | Windows-only execution environment |
| POSIX SIGKILL escalation after grace period | **UNVERIFIED** | Windows-only execution environment |
| POSIX `0o600` credential file permissions | **UNVERIFIED** | Windows-only execution environment |
| Windows clean-runner descendant termination | **UNVERIFIED** | Developer machine only, not a clean runner |
| Node 20 package gates | **UNVERIFIED** | Local runtime is Node 24.13.1 |
| Python 3.12 backend behaviour | **UNVERIFIED** | CI pins Python 3.12 (`contracts.yml:50`); every result here ran on 3.14.0 |
| Any GitHub Actions workflow run | **UNVERIFIED** | No commit has been pushed |
| Backend suite against PostgreSQL | **UNVERIFIED** | The 758-test aggregate ran on SQLite |
| Frontend `npm run lint` | **UNVERIFIED** | No ESLint configuration exists; the script drops into an interactive setup prompt and has never run |

### Pins are currently unfetchable

All three workflows check out cross-repository commits that exist only locally.
On a clean runner every one of them fails at the checkout step:

- The backend workflow checks out `tmdK14/purp-agent-kit` at `cb23379…`, and
  that repository has no configured remote.
- The agent-kit workflow checks out `tmdK14/purp` at `b8a1131…`.
- The frontend workflow checks out `tmdK14/purp` at `dd0a80a…`.

Until an authorized push exists, these workflows are **definitions only and are
not runnable**.

## Pin graph

| From | To | Rationale |
| --- | --- | --- |
| Backend `dd0a80a` | Agent kit `cb23379` | Repaired kit. The previously pinned `68b673b` lacked Purp runtime-key redaction and generated its protocol from an older backend, so the credential-leak gate pointed at the SDK most likely to leak |
| Agent kit `cb23379` | Backend `b8a1131` | Deliberately not advanced to `dd0a80a`. The OpenAPI artifact is byte-identical, and advancing it would require a new kit commit that the backend would then need to repin — an endless chase |
| Frontend `4f417c3` | Backend `dd0a80a` | The frontend is a leaf; nothing pins it, so advancing introduces no cycle |

The graph terminates. No pin requires another pin to be updated in response.

## Known deferred debt

Owner-approved and out of scope for Phase 2:

- 27 management/SSE `HTTPException` sites use `DetailError` rather than the
  runtime V1 envelope.
- `RuntimeCapabilitiesOut.execution_enabled` is `bool` rather than
  `Literal[False]`. The SDK now fails closed if a server reports `true`.
- Management 422 schemas are permissive `anyOf`.
- No generated backend source of truth for scope/status/version constants.
- Context cache is insertion-order bounded rather than true LRU.
- Trade-intent `close_only` enforcement is a Phase 3 prerequisite.
- Populated-data downgrade guards do not cover every metadata-loss case;
  forward-fix policy applies.
- Pre-existing trailing whitespace on 8 agent-kit test lines fails
  `git diff --check 60e4b7d..HEAD`. Cosmetic, and predates this work.
- `public_trade_intents_statement` has no production caller because Phase 2
  ships no public trade-intent projection. A test now proves the statement
  excludes readiness rows, but any Phase 3 projection must be built on it.

## Standing prohibitions

Not performed, and not authorized: `npm publish`, push, deploy, merge, live or
restricted trading, deposits, withdrawals, orders, fills, money movement, and
provider-secret custody.
