# Plan 6A.1 — Provider Candidate Matrix: Wallet Sanctions / Risk Screening

**Status: RESEARCH ONLY (Correction 8 / §14).** Candidate providers for the
**wallet sanctions / risk screening** category (on-chain address screening
against sanctions lists and risk exposure). Step (1) *candidate research*; ends at
a **recommendation**. No provider is selected; no account, contract, or credential
is created; no adapter is authorized. No provider account exists.

> **No selection here.** Selection requires separate, explicit human approval.

## Mandatory provider sequence

1. **Candidate research** ← *this document*
2. Legal / privacy / security review
3. Recommendation
4. **Explicit selection approval** (`BLOCKED_REQUIRED`; no owner invented)
5. Contract / account onboarding
6. Adapter implementation (behind `WalletScreeningProviderPort`)
7. Webhook-security review
8. Sandbox verification
9. Real **testnet-staging** verification

## Failure posture (binding)

- **Screening is FAIL-CLOSED.** The production default
  (`apps/api/app/trading/compliance/providers/ports.py` →
  `UnavailableWalletScreeningProvider`) returns `PROVIDER_UNAVAILABLE` and
  **never** `CLEAR`. Mapping (`wallet_screening.py::screening_to_eligibility`):
  `SANCTIONED → REJECTED` (sanctions reason), `FLAGGED → MANUAL_REVIEW`,
  `UNKNOWN → UNKNOWN`, `PROVIDER_UNAVAILABLE → PROVIDER_UNAVAILABLE`, and a
  `CLEAR` result **grants nothing on its own**. A degraded/erroring provider can
  only withhold, never clear.
- **Credentials separate per environment.** Testnet screening evidence never
  satisfies a production gate.
- **Sensitive wallet evidence is never logged** (redaction requirement, §17):
  risk categories are bounded codes; raw exposure detail, counterparty lists, and
  sanctions-match specifics stay out of labels, logs, and traces. Persist only an
  opaque `provider_evidence_ref`.

## Adapter contract this category must satisfy

```
WalletScreeningProviderPort.screen_wallet(*, user_id, environment, wallet_address)
    -> ProviderScreeningResult(result, provider, provider_event_id,
                               risk_category?, provider_evidence_ref?, expires_at?)
```

`result ∈ {CLEAR, FLAGGED, SANCTIONED, UNKNOWN, PROVIDER_UNAVAILABLE}`.

## Evidence-citation caveat

URLs / product facts cited from each vendor's **official documentation** by name.
No network access here; **re-verify in step 2**. Coverage of specific sanctions
regimes (OFAC SDN, EU, UN, UK OFSI) and supported chains must be re-confirmed
against current provider docs before reliance.

---

## Candidate matrix (≥3 viable candidates)

Four established blockchain-analytics / sanctions-screening vendors. All provide
address-level screening APIs and sanctions-list coverage.

| Dimension | **Chainalysis** | **TRM Labs** | **Elliptic** | **Merkle Science** |
|---|---|---|---|---|
| Official docs (verify) | docs.chainalysis.com | docs.trmlabs.com | developers.elliptic.co | merklescience.com (docs on request) |
| Product surface used | Address Screening API + KYT/Entity screening | Wallet Screening / Sanctions API | Lens / Navigator wallet screening | Compass wallet screening |
| Sanctions coverage | OFAC SDN + others; free public sanctions API also offered | OFAC/EU/UN/UK; broad | OFAC/EU/UN/UK; broad | OFAC/EU/UN/UK; broad |
| Data sources | Proprietary attribution + on-chain graph | Proprietary attribution + risk indicators | Proprietary dataset + typologies | Proprietary dataset + typologies |
| Chain coverage | Very broad (BTC/ETH/L2s/many) | Very broad | Broad | Broad |
| False-positive / remediation | Case management; entity attribution review; appeal via CSM | Case management; investigation tooling | Case management; investigation | Case management |
| Sandbox | Test/sandbox keys + demo data (verify) | Sandbox/test keys (verify) | Sandbox (verify) | Sandbox (verify) |
| Signed webhooks | Screening is request/response; alerting webhooks where offered (verify signing) | Request/response + alerting (verify signing) | Request/response (verify) | Request/response (verify) |
| API auth | API key (token header) | API key (bearer) | API key | API key |
| Rate limits | Per-plan documented; verify | Per-plan; verify | Per-plan; verify | Per-plan; verify |
| Latency | Synchronous screening call (sub-second typical; verify) | Synchronous (verify) | Synchronous (verify) | Synchronous (verify) |
| Availability / SLA | Enterprise SLA via contract | Enterprise SLA | Enterprise SLA | Enterprise SLA |
| Data retention | Configurable; contractual | Configurable | Configurable | Configurable |
| Residency | US / EU options (verify) | US / EU (verify) | UK / EU / US (verify) | US / APAC (verify) |
| Subprocessors | Published list (verify) | Published (verify) | Published (verify) | Published (verify) |
| Privacy / security docs | SOC 2 / ISO 27001 claimed; DPA | SOC 2 / ISO 27001; DPA | SOC 2 / ISO 27001; DPA | SOC 2 / ISO 27001; DPA |
| Incident history | Review status / disclosures in step 2 | Same | Same | Same |
| Pricing | Enterprise / per-query tiers | Enterprise / per-query | Enterprise / per-query | Enterprise / per-query |
| Support | Enterprise CSM | Enterprise CSM | Enterprise CSM | Enterprise CSM |
| Termination + data deletion | Contractual deletion | Contractual | Contractual | Contractual |
| Vendor lock-in | Moderate — risk taxonomy proprietary; verdicts portable | Moderate | Moderate | Moderate |
| Fallback behavior (our side) | Error/timeout → `PROVIDER_UNAVAILABLE` (fail closed; withholds) | Same | Same | Same |

### Official documentation references (cite by name; re-verify in step 2)

- **Chainalysis** — Docs `https://docs.chainalysis.com/`; Address Screening API
  `https://docs.chainalysis.com/api/address-screening/`; public sanctions API
  `https://public.chainalysis.com/docs/index.html`.
- **TRM Labs** — Docs `https://docs.trmlabs.com/`; Wallet Screening / Sanctions
  API sections therein.
- **Elliptic** — Developer docs `https://developers.elliptic.co/`; Wallet / Lens
  screening endpoints therein; company site `https://www.elliptic.co/`.
- **Merkle Science** — `https://www.merklescience.com/` (Compass product);
  developer documentation provided under NDA/contract (verify in step 2).

---

## Recommendation (NON-binding; requires human approval)

**Chainalysis** and **TRM Labs** are the two strongest primary candidates:
broadest chain + sanctions coverage, mature synchronous screening APIs, and
established compliance posture. **Elliptic** is a strong third (UK/EU heritage,
strong typology data). **Merkle Science** is a viable fourth.

Recommended for evaluation: **one primary** (Chainalysis or TRM Labs) is
sufficient because screening is fail-closed — an outage withholds rather than
clears, so high availability is a UX concern, not a safety one. A **second
screening provider as fallback is optional** and, if adopted, both results must be
combined conservatively (the *worst* verdict wins: any `SANCTIONED`/`FLAGGED`
dominates; a lone `CLEAR` from one provider while the other is unavailable does
**not** clear).

**Recommendation only. Not a selection.**

## Approval boundary (blocking)

- Selection / contract / onboarding **BLOCKED_REQUIRED** pending Compliance +
  Legal + Security review and explicit approval (role placeholders; no named owner
  invented).
- Production continues on the fail-closed `UnavailableWalletScreeningProvider`.
- No legal adequacy claimed.
