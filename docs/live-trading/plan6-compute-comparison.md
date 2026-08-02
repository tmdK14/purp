# Plan 6A.1 — Compute-Platform Comparison (evidence matrix, no selection)

> **SUPERSEDED for custody/signing by Privy** (see `plan6-privy-architecture.md`). GCP KMS/envelope/Confidential-VM/isolated-signer are no longer used for venue-key custody or signing; this document is retained only for historical context of the emergency controller/gateway (which remain).


**Status:** design evidence only. **No compute platform is selected here.** This document
satisfies the Correction-3 / charter §9 requirement for an evidence-based compute
comparison before any hosting is chosen. Selection is a **human decision**
(`BLOCKED_REQUIRED`, see §7). No cloud call, deployment, or `terraform apply` is performed.

Scope of workloads (from `plan6-pre-execution-report.md` §1.1 and `plan3-gcp-deployment.md`
§1) — three distinct runtime shapes with **different** hosting needs; the charter (§9)
explicitly permits **different platforms per service**:

- **Signer** (`services/signer`, `python -m app.entrypoint`) — private mTLS ingress; forks a
  **short-lived child** per sign request that unwraps the VSK, signs, submits, and exits
  (`services/signer/app/child.py`); the raw VSK exists in child memory (see
  `plan6-signer-custody-threat-model.md`). Needs CPU/fork **outside** an HTTP request,
  hardened process (core dumps disabled), no operator shell in the normal path, snapshot
  and crash-dump exposure minimised.
- **Emergency controller** (`services/emergency-controller`, `python -m app.entrypoint`) —
  a **continuously-running control loop** (`app/runner.py`, `health_quorum`), holds no
  credential, reaches the signer + Lighter reads + DB over private networking. Must run its
  loop with allocated CPU when no request is inbound; must **not** scale to zero.
- **Emergency gateway** (`services/emergency-gateway`, `python -m app.entrypoint`) — the
  only externally-reachable emergency surface, behind IAP/authenticated LB, closed
  4-operation API, holds no credential. Request/response shape; scale-to-zero tolerable if
  cold-start latency is bounded and disclosed.

> The existing consumer API + worker (`apps/api`) remain on Railway per
> `plan6-pre-execution-report.md` §1.1 and are **out of scope** for this signer/emergency
> comparison. Their host is evaluated only for co-location/region compatibility in
> `plan6-region-evidence.md`.

## 1. Candidate platforms

| # | Platform | One-line character |
|---|---|---|
| P1 | **Cloud Run** (services + jobs) | Managed serverless containers; request-scoped by default; optional always-on CPU / min-instances. |
| P2 | **GKE Autopilot** | Managed Kubernetes; Google runs nodes; pod-level billing; no node SSH. |
| P3 | **GKE Standard** | Self-managed node pools on Kubernetes; full node control. |
| P4 | **Compute Engine** (managed instance group) | Raw VMs; full OS control. |
| P5 | **Confidential VM** (Compute Engine / GKE node with Confidential Computing) | VM/node with memory encryption (AMD SEV / Intel TDX); otherwise like P3/P4. |
| P6 | **Hybrid** | Different platform per service (e.g. signer on P5, controller on P2/P4, gateway on P1). |

**Authoritative docs to cite** (named, not fetched here — verify exact wording in the
tool-provisioned review environment):

- Cloud Run: "Cloud Run documentation" → *About instance lifecycle*, *CPU allocation and
  pricing* (`cloud.google.com/run/docs/configuring/cpu-allocation`), *Container runtime
  contract*, *About execution environments*, *Cloud Run jobs*, *Ingress settings*,
  *Static outbound IP via Direct VPC egress / VPC connector*, *Mutual TLS*.
- GKE: "GKE documentation" → *Autopilot overview*, *Autopilot and Standard comparison*,
  *Confidential GKE Nodes*, *Workload Identity Federation for GKE*, *Internal Application
  Load Balancer / internal ingress*.
- Compute Engine: "Compute Engine documentation" → *Confidential VM overview*, *Managed
  instance groups*, *OS Login / metadata SSH*, *Persistent disk snapshots*.
- Confidential Computing: "Confidential Computing documentation" → *Confidential VM
  supported configurations*, *Confidential Computing locations*.
- Cross-cutting: *Workload Identity*, *VPC Service Controls*, *Private Google Access*,
  *Cloud KMS locations*.

## 2. Evaluation matrix

Legend: **Yes** / **No** / **Partial** / **Config** (achievable with named configuration) /
**TBV** (to-be-verified in the tool/cloud environment — not confirmable from this
credential-less sandbox). Every "Yes/Partial/Config" cell names the doc that would prove it.

| Criterion (measurable) | P1 Cloud Run | P2 GKE Autopilot | P3 GKE Standard | P4 Compute Engine | P5 Confidential VM |
|---|---|---|---|---|---|
| **Short-lived child-process (fork/subprocess) support** | Config — allowed inside a container, but the request-scoped CPU model constrains post-response work unless CPU-always-on. Cite *Container runtime contract* + *CPU allocation*. | Yes — arbitrary processes in a pod. Cite *Autopilot workloads*. | Yes | Yes | Yes |
| **Continuously-running loop (controller) with CPU when no request is inbound** | Config — needs **CPU always allocated** + `min-instances ≥ 1`; default request-based CPU throttles between requests. Cite *CPU allocation (always-allocated)*. | Yes — a Deployment runs continuously. | Yes | Yes | Yes |
| **CPU available outside an HTTP request** | Config (always-allocated CPU) else **No**. Cite *CPU allocation*. | Yes | Yes | Yes | Yes |
| **Request + process lifetime ceiling** | Max request timeout 60 min (services); jobs bounded by task timeout. Cite *Setting request timeout* / *Cloud Run jobs*. **TBV** exact caps. | Unbounded (pod lifetime) | Unbounded | Unbounded | Unbounded |
| **Scale-to-zero** | Yes (default) — a **risk** for the controller; acceptable for the gateway if cold-start disclosed. Cite *About instance autoscaling*. | No (min replicas ≥ 1 typical) | No | No | No |
| **mTLS (service-to-service)** | Config — client-cert mTLS supported, often terminated at LB/mesh. Cite *Cloud Run mTLS*. **TBV** end-to-end. | Config — via mesh (Cloud Service Mesh/Istio) or app-level. | Config (mesh/app) | Config (app-level) | Config (app-level) |
| **Private ingress (no public IP)** | Config — Ingress = "Internal" + Direct VPC. Cite *Ingress settings*. | Yes — internal LB / ClusterIP. | Yes | Yes (no external IP) | Yes |
| **Static / fixed egress IP** | Config — Direct VPC egress or VPC connector + Cloud NAT. Cite *Static outbound IP*. Needed for Lighter egress allowlisting. | Config — Cloud NAT. | Config — Cloud NAT. | Config — Cloud NAT / reserved IP. | Config — Cloud NAT. |
| **Workload Identity (no key file)** | Yes — service identity. Cite *Service identity*. | Yes — *Workload Identity Federation for GKE*. | Yes | Yes (attached SA) | Yes |
| **Crash-dump exposure surface** | Low — managed host; no operator disk access; still relies on the app's `RLIMIT_CORE=0` (`app/child.py`). | Low-Med — pod may write core to an ephemeral volume unless disabled. | Med — node disk accessible to cluster admins. | Med-High — VM disk + core files accessible to VM admins. | Med, but **memory encrypted in use** narrows live-memory capture. Cite *Confidential VM*. |
| **Administrator / operator access to the running host** | None (fully managed). | None to nodes (Autopilot blocks node SSH). Cite *Autopilot security*. | Cluster + node admins (SSH possible). | Full VM SSH/OS Login. | Full VM SSH, but memory-encrypted. |
| **Live process inspection (debugger/ptrace) risk** | Low (no shell). | Low (no node shell) — but `kubectl exec` into a pod is possible if RBAC allows. | Med (`kubectl exec` + node access). | High (ptrace on host). | Med — host debug possible but guest memory encrypted vs host. |
| **Snapshot access to memory/disk** | None exposed. | Node disks managed; no operator snapshot of pod memory. | Admins can snapshot node disks. | Admins can snapshot disks (VSK not at rest — see custody model). | Disk snapshot possible; **memory not readable via host** (Confidential). |
| **Raw-VSK in-memory isolation** | Managed tenancy; no operator memory access; shared-host trust in Google. | Managed; no node access. | Node admin could inspect memory. | VM admin could inspect memory. | **Strongest** — memory encryption defends against host/hypervisor introspection. Cite *Confidential Computing*. |
| **Restart / health behaviour** | Automatic; revision-based; re-unwrap from KMS on restart (no key at rest). | Deployment self-heals; liveness/readiness probes. | Same. | MIG auto-heal + health checks. | Same as P3/P4. |
| **Region availability** | Broad. **TBV** against chosen region + KMS/HSM co-location (`plan6-region-evidence.md`). | Broad. TBV. | Broad. TBV. | Broad. TBV. | **Constrained** — Confidential VM machine types are region/zone-limited. Cite *Confidential Computing locations*. **TBV**. |
| **Operational complexity** | Lowest. | Low-Med. | High (node ops). | High (OS patching, MIG). | High + Confidential constraints. |
| **Est. monthly cost (relative, TBV)** | Lowest at low volume (scale-to-zero) — but always-on CPU + min-instances erodes this. | Med (pod-billed, min replicas). | Med-High (node pools 24/7). | Med (right-sized VM 24/7). | Higher (Confidential premium + smaller machine catalogue). Cite *Cloud Run pricing*, *GKE pricing*, *Compute Engine pricing*, *Confidential VM pricing*. **`infracost` run required** (deferred). |

## 3. Signer-specific reading

The signer's hardest constraints are **raw-VSK memory isolation**, **operator/host access**,
**crash-dump/snapshot exposure**, and **CPU in a forked child after the request**. These push
toward **P5 Confidential VM** (memory encryption; no third-party host introspection),
consistent with the existing prose in `plan3-gcp-deployment.md` §1 (signer on a Confidential
VM). Cloud Run (P1) is **weaker** for the signer because (a) the post-response child work
fights the request-CPU model unless CPU is always allocated, and (b) it does not offer
memory-encryption isolation. GKE Autopilot (P2) removes node access but does not by itself
provide Confidential memory unless Confidential GKE Nodes are enabled (then effectively
P5-on-Kubernetes).

**Recommendation (for approval, not a decision):** evaluate the signer on **P5 Confidential
VM** or **Confidential GKE Nodes**, pending (i) `plan6-region-evidence.md` confirming
Confidential machine + KMS/HSM co-location in the target region, and (ii) the custody
compatibility outcome (`plan6-signer-custody-threat-model.md`). Do **not** finalise until
both are proven.

## 4. Controller-specific reading

The controller needs a **continuous loop with idle-time CPU** and **no scale-to-zero** — a
direct conflict with Cloud Run's default request-scoped model. Best fits: **P2 GKE Autopilot**
(a Deployment with `replicas ≥ 1`, no node ops) or **P4 Compute Engine MIG**. Cloud Run is
usable **only** with always-allocated CPU + `min-instances ≥ 1` (cite *CPU allocation*), which
removes its cost advantage. The controller holds no credential, so it does **not** require
Confidential memory; its isolation requirements are lower than the signer's.

**Recommendation (for approval):** controller on **P2 GKE Autopilot** (lowest ops for an
always-on loop) or co-located with the signer platform to reduce shared-domain surface; decide
against the region + shared-failure-domain analysis (charter §12). Not selected here.

## 5. Gateway-specific reading

Request/response, no credential, must be independently reachable (charter §12 "independent
origin"). **P1 Cloud Run** fits well (managed; private-by-default with IAP/authenticated LB in
front; scale-to-zero tolerable if cold-start is bounded and disclosed as an SLO input —
compare the ~10s API cold-start recorded in `plan6-pre-execution-report.md` §1.1). The gateway
**must not** share the signer's failure domain (§12): if the signer is P5 and the gateway is
P1, that separation is a *feature*, not a defect.

**Recommendation (for approval):** gateway on **P1 Cloud Run** behind IAP, or a minimal
always-on instance if cold-start latency violates the halt-latency SLO (charter §17). Not
selected here.

## 6. Shared-failure-domain note (charter §12)

A hybrid split (P5 signer / P2 controller / P1 gateway) deliberately spreads services across
platforms so the **emergency gateway remains reachable when the signer host is down**. Read
this comparison together with the §12 shared-domain disclosure (database, network, identity
provider, DNS, hosting project, service account, secrets). Co-locating everything on one
platform lowers ops cost but concentrates failure domain — an explicit trade-off for the human
decision-maker.

## 7. Open decisions requiring human approval (`BLOCKED_REQUIRED`)

1. **Signer platform** — Confidential VM vs Confidential GKE Nodes vs (rejected?) Cloud Run.
   Owner: **Security owner + Ops owner** (role placeholders, `BLOCKED_REQUIRED`).
2. **Controller platform** — GKE Autopilot vs Compute Engine MIG vs Cloud Run always-on.
   Owner: **Ops owner**.
3. **Gateway platform** — Cloud Run vs always-on minimal instance. Owner: **Ops owner +
   Security owner**.
4. **Hybrid vs single-platform** trade-off (ops cost vs failure-domain separation). Owner:
   **Security owner**.

**Blocked-here evidence (needs the tool/cloud environment):** exact request/timeout caps,
Confidential machine catalogue per region, mTLS end-to-end confirmation, and all cost figures
(`infracost breakdown` — deferred per `plan6a1-execution-manifest.md`). No figure in this doc
is asserted as measured; all cost + region cells are **TBV**.
