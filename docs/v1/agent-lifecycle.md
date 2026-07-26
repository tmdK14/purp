# Purp V1 Agent Lifecycle

The owner-side path from a fresh agent identity to a running paper deployment and
back out again. Every mutation is wallet-authenticated, requires the
`account:trade` scope and an `Idempotency-Key` (8–128 chars), and is enforced
against the application state graph in `app/v1/domain.py`
(`AgentStatus` / `DeploymentStatus`). Endpoints live in `app/v1/routes.py`;
transition logic in `app/v1/lifecycle.py`. Paper-only throughout: no live
deployment mode is reachable (see [`feature-flags.md`](feature-flags.md)).

## Endpoints at a glance

| Step | Method & path | Effect |
| --- | --- | --- |
| Create | `POST /v1/agents` | Create a paper-first agent identity. No runtime or capital permission is granted. |
| Read | `GET /v1/agents/{agent_id}` | Owner (or public, when published) read of the identity. |
| Edit | `PATCH /v1/agents/{agent_id}` | Update name/slug/ticker/description/avatar/visibility. Setting `visibility=public` stamps `published_at`. |
| Version create | `POST /v1/agents/{agent_id}/versions` | Create an immutable-on-activation version. |
| Version activate | `POST /v1/agents/{agent_id}/versions/{version_id}/activate` | Make a version the active one. |
| Version list | `GET /v1/agents/{agent_id}/versions` | List immutable versions. |
| Deployment create | `POST /v1/agents/{agent_id}/deployments` | Create a version-bound paper deployment (`environment=paper`, `mode=paper`). |
| Deployment list | `GET /v1/agents/{agent_id}/deployments` | List deployments. |
| Pause | `POST /v1/agents/{agent_id}/pause` | Pause the runtime-capable deployment (owner). |
| Resume | `POST /v1/agents/{agent_id}/resume` | Resume a paused deployment (owner). |
| Credential issue | `POST /v1/agents/{agent_id}/keys` | Issue a deployment-bound runtime key (see [`authentication.md`](authentication.md)). |

There is no dedicated live "deploy" or "archive" HTTP verb in this phase: a
deployment becomes runtime-capable when a connected runtime heartbeats it into
`running` (see [`runtime-protocol.md`](runtime-protocol.md#heartbeat)), and
`archived` is the terminal `AgentStatus` that delists the agent from the public
surface (see the state model below and
[`api-contract.md`](api-contract.md#public-marketplace-surface)).

## Agent status model (`AgentStatus`)

```text
draft ── testing ── paper ── shadow ── restricted_live
  │        │  │        │        │              │
  │        │  └────────┴── paused ─────────────┘
  └────────┴──────────── archived (terminal) ──┘   failed ── (testing│paused│archived)
```

- **draft** — created but not yet exercised; may go to `testing` or `archived`.
- **testing** — a version/deployment exists and is being validated.
- **paper** — running paper deployment; the shipped runtime state.
- **shadow** — shadow-priced runtime (never touches vault cash or public
  performance; see [`runtime-protocol.md`](runtime-protocol.md#execution-boundary)).
- **restricted_live** — reserved; gated off by `restricted_live_enabled=false`.
- **paused** — owner- or admin-paused; can resume to a prior operating state.
- **failed** — an error state; recoverable to `testing`/`paused` or archivable.
- **archived** — terminal. No outbound transitions; the agent leaves the public
  marketplace (`status != "archived"` is part of the eligibility rule).

Exact allowed transitions are the `AgentStatus` map in `app/v1/domain.py`
(`validate_transition`); an undeclared transition raises
`InvalidStateTransition`.

## Deployment status model (`DeploymentStatus`)

```text
pending ── starting ── running ── degraded ── disconnected
                          │  ▲        │             │
                          │  └────────┘             │
                        paused ◄──────────┬─────────┘
                          │               │
                       stopping ── stopped (terminal)     failed (terminal)
```

- **pending** — created (draft), not yet started.
- **starting** — a runtime is coming up.
- **running** / **degraded** / **disconnected** — the server-side monitor moves a
  deployment `running → degraded → disconnected` from database server time based
  on heartbeats; a later valid heartbeat can restore a permitted state.
- **paused** — owner (`/pause`) or admin (`admin.agent.pause`) paused. A paused
  agent's runtime may submit nothing — the pause revokes runtime authority, so
  there is no runtime reduce path under pause. The owner reduce-only close
  override (`POST /v1/agents/{agent_id}/positions/{market}/close`) still works
  regardless of pause (see [`runtime-protocol.md`](runtime-protocol.md#owner-close-override)).
- **stopping → stopped** and **failed** — terminal. Authenticating a runtime key
  against a terminal deployment revokes that deployment's active keys and returns
  `409 DEPLOYMENT_UNAVAILABLE`.

## Pause / resume ownership

- **Owner** pause/resume (`POST .../pause` / `.../resume`) transitions the
  agent's runtime-capable deployment between `running`-family and `paused`, and
  moves the agent between `paused` and `testing`
  (`transition_owner_deployment`, `app/v1/lifecycle.py`).
- **Admin** pause/resume is a separate control that marks deployments with an
  `admin_paused` provenance so a later admin resume acts on exactly those and
  never touches an owner- or risk-paused deployment (see
  [`admin-controls.md`](admin-controls.md#the-14-controls)).

## Relationship to credentials & runtime

A runtime key is bound to one deployment at issue time. Replacing a deployment
requires a new key; paper and (reserved) restricted-live deployments never share
credentials. Once you hold a key, the runtime path is documented in
[`quickstart.md`](quickstart.md) and [`sdk-guide.md`](sdk-guide.md).
