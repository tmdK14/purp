# Plan 6A.1 — Network Boundaries & Connection Matrix

**Status: DESIGN ONLY (§9, §12).** This is the authored connection matrix for the
Plan 6 topology. No cloud resource, network, DNS entry, or firewall rule is
created here. All values are the **intended** design to be codified in Terraform
(authored, not applied) and reviewed before any 6A.2 provisioning.

Grounding: `services/*/app/entrypoint.py` (private mTLS boundaries),
`docs/live-trading/plan3-gcp-deployment.md` (§1 topology, §3 networking, §4 DB
roles), `apps/api/app/main.py` (health endpoints, security headers).

## Binding rules (from §12)

1. **The signer has NO generic public endpoint.** It is reachable only privately
   over mTLS from the emergency-controller and the API's constrained
   signer-client. No public IP, no public route, no arbitrary RPC.
2. **The API gains NO arbitrary signing capability.** The API may request a
   *specific, policy-bounded* protected action from the signer; it can never ask
   the signer to sign an arbitrary payload, and it never holds a VSK/DEK/KEK.
3. **The emergency gateway is an INDEPENDENT authenticated origin**, reachable
   when the API, frontend, and even the signer are down. It holds no credential
   and signs nothing; it forwards a closed 4-operation surface to the controller.
4. **Every connection declares fail-open vs fail-closed** (below). Control/custody
   paths fail **closed**; read/notification paths may **degrade visibly**.
5. **Shared-failure-domain disclosure** (database, network, identity provider,
   DNS provider, hosting project, service account, secrets): avoidable shared
   domains are eliminated; unavoidable ones are recorded (see final section).

## Legend

- **Fail-closed** = on failure/ambiguity the connection denies/withholds (safe for
  custody, control, eligibility, screening).
- **Fail-open** = on failure the dependent path proceeds *without* this input.
  Used **only** for non-safety reads/notifications, and only where marked
  "degrade-visible".
- **mTLS** = mutual TLS with per-service identities + rotation (managed CA).

---

## Connection matrix

### 1. Browser ↔ API (public)

| Attribute | Value |
|---|---|
| Protocol | HTTPS (TLS 1.2+; HSTS `max-age=63072000; includeSubDomains` per `main.py`) |
| Authentication | Wallet-auth session / bearer for `/v1/*` owner+user routes; admin via `X-Admin-Token`; metrics via `X-Metrics-Token` |
| Authorization | Per-principal scopes; owner ≠ runtime ≠ user ≠ admin (never conflated) |
| Encryption | TLS in transit; edge terminates then re-encrypts to origin |
| Timeout | Edge/CDN request timeout; API cold-start observed ~10s (SLO input, §17) |
| Retry | Client/edge retries idempotent GET only; mutations guarded by `Idempotency-Key` |
| Idempotency | `Idempotency-Key` required on `/v1/live` commands; process-level mutation limiter |
| Rate limit | Edge WAF + in-process mutation limiter (`purp_rate_limit_rejections_total`) |
| Failure mode | Degrade-visible (read); mutations fail closed with typed envelope |
| Fail posture | **Fail-closed** for mutations; **degrade-visible** for reads |

### 2. API ↔ PostgreSQL

| Attribute | Value |
|---|---|
| Protocol | PostgreSQL wire protocol over TLS (private networking) |
| Authentication | IAM DB-auth **preferred** over password (host TBD, §10); per-role creds from Secret Manager |
| Authorization | Application role: DML only, **no DDL** (migration role separate; §4 db_roles) |
| Encryption | TLS required; private IP / connector (no public DB exposure) |
| Timeout | Connection + statement timeouts; bounded pool |
| Retry | Bounded reconnect with backoff; no unbounded retry storms |
| Idempotency | DB transactions; idempotent command ledger at app layer |
| Rate limit | Connection-pool ceiling (connection-limit disclosure, §10) |
| Failure mode | `purp_db_errors_total`; NAV/accounting paths fail closed |
| Fail posture | **Fail-closed** (no silent SQLite/localhost fallback — `validate_database_config`) |

### 3. API signer-client → Signer

| Attribute | Value |
|---|---|
| Protocol | mTLS over private internal LB (no public route) |
| Authentication | Mutual TLS identities + service-account workload identity |
| Authorization | **Constrained**: request a specific policy-bounded protected action only; **never arbitrary signing** (rule 2) |
| Encryption | mTLS end-to-end; private VPC |
| Timeout | Short bounded call; signer child is short-lived |
| Retry | Bounded, idempotent by operation reference; nonce-safe |
| Idempotency | Operation reference + venue nonce handling in signer |
| Rate limit | Signer-side policy + per-identity limits |
| Failure mode | Signer refuses if `SIGNING_DOMAIN_UNVERIFIED` / KMS unavailable / policy disabled |
| Fail posture | **Fail-closed** (signer default `UnavailableKmsPort`; no key ⇒ cannot sign) |

### 4. Emergency Controller → Signer

| Attribute | Value |
|---|---|
| Protocol | mTLS over private internal LB |
| Authentication | Mutual TLS + controller service identity |
| Authorization | Emergency reduce-only / cancel / revoke policy actions (bounded) |
| Encryption | mTLS; private VPC; no external IP on either side |
| Timeout | Bounded; emergency exit within ceiling |
| Retry | Bounded retry within emergency ceiling; `EMERGENCY_EXIT_INCOMPLETE` persists |
| Idempotency | Operation reference; venue-confirmed |
| Rate limit | Controller loop cadence; signer policy |
| Failure mode | 45s fail-closed under sustained multi-path failure (health quorum) |
| Fail posture | **Fail-closed** (stale pricing / quorum loss ⇒ halt, not proceed) |

### 5. Emergency Gateway → Emergency Controller

| Attribute | Value |
|---|---|
| Protocol | mTLS over private internal LB |
| Authentication | Gateway bearer token (`PURP_EMERGENCY_GATEWAY_TOKEN`) + mTLS to controller |
| Authorization | Closed 4-operation surface only (halt / cancel / status / revoke); no general RPC |
| Encryption | mTLS; private VPC |
| Timeout | Bounded |
| Retry | Bounded; operations idempotent (halt is idempotent) |
| Idempotency | Yes — repeated halt/revoke is a safe no-op |
| Rate limit | Per-authenticated-caller limit at the gateway |
| Failure mode | If controller unreachable, gateway returns explicit error (no silent success) |
| Fail posture | **Fail-closed** (never fabricates a success; a failed halt is visible) |

### 6. Browser/Operator → Emergency Gateway (independent origin)

| Attribute | Value |
|---|---|
| Protocol | HTTPS behind IAP / authenticated LB (independent origin, distinct DNS name) |
| Authentication | IAP / authenticated LB + gateway token; **separate identity path** from the main API |
| Authorization | Closed 4-op surface; authenticated operators only |
| Encryption | TLS; authenticated ingress |
| Timeout | Bounded |
| Retry | Idempotent operations |
| Idempotency | Yes |
| Rate limit | Per-caller |
| Failure mode | Must remain reachable when API/frontend/signer are down (rule 3) |
| Fail posture | **Fail-closed** on auth; **independently available** by design |

### 7. Controller/Signer ↔ Venue (Lighter)

| Attribute | Value |
|---|---|
| Protocol | HTTPS to Lighter API (`api.rh.lighter.xyz` / `api.rh-testnet.lighter.xyz`) |
| Authentication | Venue API credentials held **only** inside the signer child (VSK); reads may be unauthenticated/keyed |
| Authorization | Egress allowlist: signer → {KMS, Lighter} only; controller → {signer, Lighter reads, DB} only |
| Encryption | TLS; strict egress allowlist (no open egress) |
| Timeout | Bounded per venue call |
| Retry | Bounded, nonce-safe; duplicate/replacement handling |
| Idempotency | Venue nonce + client order reference |
| Rate limit | Respect venue rate limits; backoff |
| Failure mode | Reconcile UNKNOWN orders; never assume fill on timeout |
| Fail posture | **Fail-closed** (unknown state ⇒ reconcile/halt, never optimistic) |

### 8. API ↔ Chain RPC

| Attribute | Value |
|---|---|
| Protocol | HTTPS(/WSS) to chain RPC endpoint(s) |
| Authentication | Provider API key where required (per-environment); else public RPC |
| Authorization | Read + funding-verification calls only; no key custody |
| Encryption | TLS |
| Timeout | Bounded; confirmation-depth polling |
| Retry | Bounded with backoff; reorg-aware |
| Idempotency | Read-oriented; funding intents keyed |
| Rate limit | Provider quota; backoff |
| Failure mode | Funding hard-stop (§13): unverified ⇒ `CONTRACT_REGISTRY_UNVERIFIED`, no substitute |
| Fail posture | **Fail-closed** for funding/verification; degrade-visible for non-critical reads |

### 9. API ↔ External Providers (eligibility / screening / email / push)

| Attribute | Value |
|---|---|
| Protocol | HTTPS outbound + signed inbound webhooks |
| Authentication | Per-provider API key/secret from Secret Manager (per-environment); inbound webhook **signature verification** mandatory |
| Authorization | Category-scoped; no other capability |
| Encryption | TLS both directions |
| Timeout | Bounded per call |
| Retry | Eligibility/screening: bounded, verdict-conservative. Email/push: retry per `SendError.retryable` |
| Idempotency | `(provider, provider_event_id)` de-dup (see compliance/notification services) |
| Rate limit | Per-provider quota; backoff |
| Failure mode | Eligibility/screening **fail-closed** (`PROVIDER_UNAVAILABLE`); email/push **degrade-visible** (never blocks emergency path) |
| Fail posture | **Fail-closed** (eligibility, screening); **degrade-visible** (email, push) |

### 10. Monitoring / scrape / log sink

| Attribute | Value |
|---|---|
| Protocol | HTTPS scrape of `/metrics` (token-gated) + structured JSON logs to sink |
| Authentication | `X-Metrics-Token` (constant-time); log sink via workload identity |
| Authorization | Read-only observability; no mutation capability |
| Encryption | TLS; private scrape path preferred |
| Timeout | Scrape interval bounded; `/metrics` excluded from its own HTTP metrics |
| Retry | Scraper-side |
| Idempotency | N/A (pull model) |
| Rate limit | Scrape cadence |
| Failure mode | Missing scrape ⇒ alerting on absence; **redaction enforced** (§17 never-log set) |
| Fail posture | **Degrade-visible** (observability outage is alertable, never blocks control) |

---

## Shared-failure-domain disclosure (§12)

Goal: eliminate avoidable shared domains between the **normal control plane** and
the **independent emergency path**; record the unavoidable ones.

| Domain | Normal plane | Emergency plane | Shared? | Disposition |
|---|---|---|---|---|
| Database | API/worker DB (app role) | Controller uses **separate least-priv role**; own tables (`db_roles.sql`) | Same instance possible | **Record + mitigate**: prefer separate DB or at minimum separate roles/schemas/keys; emergency read set minimal so a partial DB fault does not disable halt |
| Network | Public API VPC/edge | Independent gateway origin + private LB | Partially separate | **Eliminate overlap**: gateway is an independent origin with its own DNS + ingress; must be reachable when API is down |
| Identity provider | Wallet-auth / session IdP for users | Gateway uses IAP/authenticated LB — **separate identity path** | Not shared | **Eliminated** (distinct auth mechanisms) |
| DNS provider | App/API DNS (Cloudflare) | Gateway DNS name | Same registrar/provider possible | **Record**: a total DNS-provider outage is a shared risk; document + consider a secondary path/runbook |
| Hosting project | GCP project(s) per env | Signer/controller/gateway private services | Could share project | **Record + mitigate**: keep signer project isolated (VPC-SC); gateway isolation reviewed |
| Service account | API SA | Distinct SAs per deployable (signer/controller/gateway) — see `plan6-iam-matrix.md` | Not shared | **Eliminated** (one SA per deployable, least-privilege) |
| Secrets | API secrets | Signer KMS material + gateway token separate; per-environment | Same Secret Manager possible | **Record**: separate secret entries + per-SA read scoping; no cross-read (see IAM matrix) |

**Residual, recorded shared risks** (not eliminable in 6A.1, tracked for approval):
DNS provider and (potentially) hosting project / Secret Manager instance. These are
disclosed here rather than hidden; final elimination vs acceptance is a
**BLOCKED_REQUIRED** human decision (Ops + Security owners — role placeholders).

## Not authorized here

No firewall, VPC, DNS, LB, IAP, or certificate is created. This matrix is an input
to the Terraform authoring (no apply) and to the 6A.1 review package.
