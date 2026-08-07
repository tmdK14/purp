# Plan 6A.1 — Group 1: Deployment-state inventory + import/drift plan

**Read-only public reachability probes only** (no authenticated cloud discovery — no
credentials in this environment; authenticated inventory is item A1–A7 in the access
handoff). A public 200 is a **reachability observation**, not proof of revision, commit,
environment, database, migration head, secrets, or private-service health.

## Reachability probes — timestamp `2026-08-02T12:21:36Z`

| Deployable | URL | Result | Interpretation |
|---|---|---|---|
| Consumer API | `https://purp-api-production.up.railway.app/health` | **200** in **37.8s** (cold start) | reachable; the ~38s cold start is a real **SLO/observability input** (Railway free-tier sleep). Revision/commit/DB/migration head **NOT confirmed** (needs A1/A5/A6). |
| Agent app | `https://app.purp.win/` | **200** | reachable; served commit not confirmed (needs A2/A6). |
| Marketing/web | `https://purp.win/` | **200** | reachable; served commit not confirmed. |

## Status per deployable (six values) + import/recreate/retain/retire

| Deployable | Status | Ownership (to confirm via handoff) | Drift vs repo | **Recommendation** | prevent_destroy? |
|---|---|---|---|---|---|
| Consumer API (Railway) | **externally verified reachable** (unhealthy-cold; full health unverified) | Railway org/project (A1) | unknown until A1/A6 | **Retain-unmanaged initially, then IMPORT** into TF once metadata is confirmed; the **testnet-staging** API is a NEW TF-managed deploy (do not disturb the current prod deploy in 6A.2) | n/a (Railway) — protect prod via no-touch |
| API worker (Railway) | **deployment config exists · previously reported** | Railway (A1) | unknown | same as API — retain, import later | n/a |
| Agent app (Cloudflare Pages `purp-app`) | **externally verified reachable** | Cloudflare (A2) | unknown until A2/A6 | **Retain**; testnet-staging is a separate Pages env/project or preview; import Pages project metadata into TF (`cloudflare` module) | Pages project: treat as stateful (no accidental delete) |
| Marketing/web (Cloudflare Pages `purp-win`) | **externally verified reachable** | Cloudflare (A2) | unknown | Retain; same import approach | stateful |
| Render blueprint (`render.yaml`, sqlite/demo) | **deployment config exists** (may be idle/decommissioned) | Render (A3) | — | **Confirm then RETIRE if unused** (sqlite/demo, superseded by Railway) | n/a |
| Isolated signer (`services/signer`) | **code + Docker config · NOT deployed** | — | — | **Create** (NEW) in 6B on the approved compute platform; private mTLS only | n/a until created |
| Emergency controller | **code + Docker config · NOT deployed** | — | — | **Create** (NEW) in 6B | n/a |
| Emergency gateway | **code + Docker config · NOT deployed** | — | — | **Create** (NEW) in 6B on an **independent origin** | n/a |

## Stateful-resource protection (charter Correction 4)

Every stateful resource created by Terraform in 6A.2 gets `lifecycle { prevent_destroy =
true }`: the Terraform **state bucket**, **managed PostgreSQL**, **KMS keys**, durable
**audit-log** storage, and **backup** resources. Existing prod deployables (Railway/Cloudflare)
are **not** modified in 6A.2 — testnet-staging is provisioned as a separate, isolated
environment; imports of existing resources happen only after ownership + drift are confirmed
via the access handoff, and never during 6A.1 (`terraform import` is a 6A.2-gated action).

## Blocked (recorded)

Authenticated provider inventory (deployment ID, revision, commit, env vars, DB target,
migration head, drift) is **blocked** pending read-only credentials (access-handoff A1–A7).
Until then the running commit for each deployable is **unknown** and must not be assumed.
