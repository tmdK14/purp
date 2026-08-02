# Plan 6A.1 — Region Selection: Criteria + Evidence Template (region UNSELECTED)

**Status:** criteria + evidence-collection template only. **No region is selected.** Charter
§9/§11 and Decision 9 keep the region **unapproved pending evidence**. Latency figures
**require measurement from candidate-region vantage points**, which is **blocked in this
credential-less sandbox** (no cloud, per `plan6a1-execution-manifest.md`); every latency cell
is marked **TBM (to-be-measured)**. This document defines *how* the region will be justified
and *what evidence* an approver must see — it does not choose one.

## 0. Why region matters here

The region choice couples four things that must co-locate or be deliberately traded off:

1. **Signer/controller compute** (`plan6-compute-comparison.md`) — Confidential VM machine
   types are **region-limited**.
2. **Cloud KMS / Cloud HSM** location — the KEK's location (`plan3-gcp-deployment.md` §2).
3. **Managed PostgreSQL** placement (`plan6-postgres-host-comparison.md`).
4. **Venue/API latency** to Lighter (`api.rh-testnet.lighter.xyz` / `api.rh.lighter.xyz`,
   `lighter-api-contract.md` §1) — the only latency that touches order-submission timing.

The existing consumer API is on Railway (`plan6-pre-execution-report.md` §1.1); its region is
a co-location input, not a constraint on the signer boundary.

## 1. Selection criteria (measurable, weighted-by-approver)

| # | Criterion | How measured | Threshold / target | Source to cite |
|---|---|---|---|---|
| C1 | **Venue/API latency (signer→Lighter)** | p50/p95/p99 RTT of authenticated reads + a `sendTx` dry path, sampled ≥N times over ≥24h from a VM **in each candidate region** | Target: lowest p95 to the venue; hard cap set by the order-timing SLO (charter §17) | Measured evidence (TBM); Lighter endpoints `lighter-api-contract.md` §1 |
| C2 | **DB placement / DB round-trip** | p50/p95 signer↔PostgreSQL and controller↔PostgreSQL RTT in-region vs cross-region | Same-region single-digit ms; cross-region penalty quantified | Measured (TBM); "Cloud SQL locations" / host docs |
| C3 | **KMS/HSM location support** | Confirm the candidate region offers Cloud KMS **and** Cloud HSM (`protectionLevel: HSM`) | Region must support HSM for the mainnet KEK path (custody model §6) | "Cloud KMS locations", "Cloud HSM" docs |
| C4 | **Confidential Compute availability** | Confirm Confidential VM / Confidential GKE machine types exist in-region | Required if signer = option (d) (`plan6-signer-custody-threat-model.md`) | "Confidential Computing locations" doc |
| C5 | **Service availability / SLA** | Regional vs multi-region SLA; zone count | ≥3 zones for HA options | "Compute Engine SLA", "Cloud SQL HA" docs |
| C6 | **Disaster recovery** | Cross-region backup/replica options; PITR retention; documented RPO/RTO | Meets the RPO/RTO targets in `plan6-postgres-host-comparison.md` | Host DR docs |
| C7 | **Data residency / legal** | Jurisdiction of the region; residency obligations for user + screening data | Must satisfy the §18 legal matrix (unresolved) | Legal review (BLOCKED_REQUIRED) |
| C8 | **Cost** | Regional price deltas for compute + KMS/HSM + PostgreSQL + egress | Quantified per region via `infracost` (deferred) | "…pricing" docs; `infracost` (TBM) |

## 2. Candidate-region evidence template (fill per candidate)

Region candidates are **not enumerated/ranked here** (that requires the measured latency in
C1). Copy this block per candidate `<REGION>` and complete it in the tool/cloud environment.

```
### Candidate: <REGION>            e.g. us-east4 / us-central1 / europe-west1 / <other>
- C1 venue latency:    p50=<TBM> p95=<TBM> p99=<TBM>  (samples=<n>, window=<h>, vantage=VM in <REGION>)
- C2 DB round-trip:    signer↔pg p95=<TBM>  controller↔pg p95=<TBM>
- C3 KMS/HSM:          Cloud KMS=<yes/no>  Cloud HSM=<yes/no>          [cite: Cloud KMS locations]
- C4 Confidential:     Confidential VM types=<list/none>               [cite: Confidential Computing locations]
- C5 availability:     zones=<n>  regional-SLA=<%>                     [cite: SLA doc]
- C6 DR:               cross-region backup=<yes/no>  PITR=<retention>  RPO=<target>  RTO=<target>
- C7 residency/legal:  jurisdiction=<...>  residency-constraint=<...>  [BLOCKED_REQUIRED: legal review]
- C8 cost:             compute=<$TBM>  kms/hsm=<$TBM>  pg=<$TBM>  egress=<$TBM>  [infracost, deferred]
- Notes / disqualifiers:
```

## 3. Measurement procedure (executed in the tool/cloud environment — NOT here)

1. Provision a **throwaway** minimal VM in each candidate region (a 6A.2-gated action; **no
   apply in 6A.1**). No key material, no VSK — latency probing only.
2. **C1:** from each VM, sample authenticated Lighter reads (respecting the 60 req/min limit,
   `lighter-api-contract.md` §8) and a signing-domain-safe dry path; record p50/p95/p99 over
   ≥24h across the daily peak. Never submit a real order for latency measurement.
3. **C2:** measure RTT to a same-region and a cross-region PostgreSQL endpoint.
4. **C3/C4/C5:** confirm from the named location docs + a `gcloud ... locations`-style
   read-only listing (blocked here; recorded as a follow-up).
5. **C8:** run `infracost breakdown` per region (deferred toolchain).
6. Record every figure with vantage, sample count, and window; unmeasured cells stay **TBM**.

## 4. Recommendation-for-approval structure

The region recommendation submitted to the approver must contain:

1. The completed §2 block for **every** candidate region considered.
2. A **ranking table** ordering candidates by the approver-weighted C1–C8 scores, with the
   raw measured numbers (no hand-waving).
3. An explicit **co-location statement**: which region simultaneously satisfies signer
   compute (C4), KMS/HSM (C3), PostgreSQL (C2/C6), and acceptable venue latency (C1); or, if
   none does, the **documented trade-off** (e.g. compute in region X, HSM in region Y) with
   the latency/DR penalty quantified.
4. The **legal/residency** determination (C7) signed by the Legal/Compliance owner
   (`BLOCKED_REQUIRED`).
5. A single **recommended region + rationale**, presented **for approval** — not applied.

## 5. Open decisions requiring human approval (`BLOCKED_REQUIRED`)

- **Selected region(s)** (and whether signer/KMS/DB co-locate or split) — Owner: **Ops owner +
  Security owner** after the measured evidence exists.
- **Data-residency / legal acceptance** of the region jurisdiction — Owner: **Qualified legal
  counsel + Compliance owner**.
- **Approval to provision throwaway measurement VMs** (a 6A.2-gated action) — Owner: **Ops
  owner**.

**Blocked-here disclosure:** all C1/C2 latency and C8 cost cells are **TBM** — this sandbox
has no cloud credentials and cannot stand up a candidate-region vantage point
(`plan6a1-execution-manifest.md`). No region is ranked or selected in this document.
