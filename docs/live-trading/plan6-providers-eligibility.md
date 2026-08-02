# Plan 6A.1 — Provider Candidate Matrix: Eligibility

**Status: RESEARCH ONLY (Correction 8 / §14).** This document presents candidate
providers for the **eligibility** category (identity / jurisdiction eligibility
determination). It is step (1) *candidate research* of the mandatory sequence and
ends at a **recommendation**. It does **not** select a provider, does **not**
create an account, contract, or credential, and does **not** authorize adapter
work. No provider account exists; nothing here implies one does.

> **No selection here.** Selection requires a separate, explicit human approval
> (see "Approval boundary" below). An automated agent cannot approve a provider.

## Mandatory provider sequence (do not skip or reorder)

1. **Candidate research** ← *this document*
2. Legal / privacy / security review
3. Recommendation (with rationale)
4. **Explicit selection approval** (named human owner — currently
   `BLOCKED_REQUIRED`; no owner invented here)
5. Contract / account onboarding
6. Adapter implementation (behind `EligibilityProviderPort`)
7. Webhook-security review (signature verification, replay protection)
8. Sandbox verification
9. Real **testnet-staging** verification

Adapters are **not** written around a speculative, unapproved provider.

## Failure posture (binding)

- **Eligibility is FAIL-CLOSED.** The production default
  (`apps/api/app/trading/compliance/providers/ports.py` →
  `UnavailableEligibilityProvider`) returns `PROVIDER_UNAVAILABLE` and **never**
  `APPROVED`. An unwired, degraded, timed-out, or erroring provider can only ever
  *withhold* eligibility, never grant it. Any adapter built for a selected
  provider must preserve this: a non-authoritative or ambiguous verdict maps to
  `PROVIDER_UNAVAILABLE` / `UNKNOWN`, not `APPROVED`.
- **Credentials are separate per environment** (local-dev, automated-tests,
  testnet-staging, production/mainnet-disabled, future production/mainnet-enabled).
  A testnet key never satisfies a production gate; no production credential is
  used in a lower environment.

## Adapter contract this category must satisfy

The selected provider is wired behind the existing port (no interface change):

```
EligibilityProviderPort.check_eligibility(*, user_id: int, environment: str)
    -> ProviderEligibilityResult(state, provider, provider_event_id,
                                 reason_code?, provider_evidence_ref?, expires_at?)
```

`state ∈ {APPROVED, REJECTED, MANUAL_REVIEW, UNKNOWN, PROVIDER_UNAVAILABLE, ...}`.
Only a genuine, authoritative provider `APPROVED` maps to eligible; everything
else fails closed. `provider_evidence_ref` is an **opaque reference**, never raw
identity documents or screening detail (redaction requirement, §17).

## Evidence-citation caveat

URLs and product facts below are cited from each vendor's **official public
documentation** by name. This environment has **no network/cloud access**
(per the execution manifest), so the cited pages **must be re-verified during the
legal/privacy/security review** (step 2) before any recommendation is acted on.
Pricing, SLAs, subprocessor lists, and jurisdiction coverage change frequently
and are treated as *inputs to verify*, not settled facts.

---

## Candidate matrix (≥3 viable candidates)

Four candidates are presented (market permits). All are established identity /
KYC / eligibility-verification vendors with published developer documentation,
signed webhooks, and sandbox environments.

| Dimension | **Persona** | **Sumsub** | **Onfido (Entrust)** | **Veriff** |
|---|---|---|---|---|
| Official docs (verify) | docs.withpersona.com | docs.sumsub.com | documentation.onfido.com | developers.veriff.com |
| Supported jurisdictions | Global; configurable per-country flows; US state-level logic supported | Global; 220+ countries claimed; strong EU/APAC coverage | Global; strong UK/EU heritage | Global; strong EU coverage |
| Data sources | Gov ID, database checks, selfie/liveness, watchlist add-ons | Gov ID, database, liveness, AML screening add-on | Gov ID, database, biometric, watchlist | Gov ID, biometric/liveness, database |
| Jurisdiction/eligibility gating | Rule engine ("Workflows") can encode prohibited-jurisdiction logic | Applicant rulesets + geo rules | Configurable workflows | Decision + configurable rules |
| False-positive / remediation process | Manual review console + re-submission; appeal workflow | Case-management console; re-verification | Manual review dashboard; re-run | Manual review + resubmission |
| Sandbox | Yes (sandbox environment + test fixtures) | Yes (sandbox + test tokens) | Yes (sandbox tokens/keys) | Yes (test/station sandbox) |
| Signed webhooks | Yes — HMAC signature header; verification documented | Yes — HMAC (`X-Payload-Digest`) documented | Yes — SHA-256 HMAC (`X-SHA2-Signature`) | Yes — HMAC signature (`x-hmac-signature`) |
| API auth | API key / bearer token; scoped keys | App token + secret key | API token (region-scoped) | API key + shared secret (HMAC) |
| Rate limits | Documented per-plan; verify current | Documented; verify | Documented; verify | Documented; verify |
| Latency | Async (webhook-driven) inquiry model | Async webhook model | Async webhook model | Async webhook model |
| Availability / SLA | Enterprise SLA via contract | Enterprise SLA via contract | Enterprise SLA via contract | Enterprise SLA via contract |
| Data retention | Configurable retention + deletion API | Configurable; GDPR deletion | Configurable; GDPR deletion | Configurable; GDPR deletion |
| Residency | US / EU hosting options (verify per contract) | EU / other regions (verify) | EU / US / other regions (verify) | EU-centric (verify) |
| Subprocessors | Published subprocessor list (verify current) | Published list (verify) | Published list (verify) | Published list (verify) |
| Privacy / security docs | SOC 2, ISO 27001 claimed; DPA available | SOC 2, ISO 27001, GDPR; DPA | SOC 2, ISO 27001; DPA | SOC 2, ISO 27001; DPA |
| Incident history | Review vendor status page / disclosures during step 2 | Same | Same | Same |
| Pricing | Per-verification / per-inquiry + platform fee | Per-verification tiered | Per-check | Per-session |
| Support | Email + enterprise/CSM tiers | Email + enterprise | Email + enterprise | Email + enterprise |
| Termination + data deletion | Deletion API + contractual deletion on termination | Deletion + contractual | Deletion + contractual | Deletion + contractual |
| Vendor lock-in | Moderate — Workflows config is proprietary; verdicts portable | Moderate — rulesets proprietary | Moderate | Moderate |
| Fallback behavior (our side) | On error/timeout → `PROVIDER_UNAVAILABLE` (fail closed) | Same | Same | Same |

### Official documentation references (cite by name; re-verify in step 2)

- **Persona** — Developer docs `https://docs.withpersona.com/`; Webhooks
  `https://docs.withpersona.com/docs/webhooks`; Webhook signature verification
  `https://docs.withpersona.com/docs/webhooks-best-practices`.
- **Sumsub** — Docs `https://docs.sumsub.com/`; Webhooks
  `https://docs.sumsub.com/docs/webhooks`; API reference
  `https://docs.sumsub.com/reference`.
- **Onfido (Entrust)** — API docs `https://documentation.onfido.com/`; Webhooks +
  signature validation section within the same API reference.
- **Veriff** — Developer docs `https://developers.veriff.com/`; Webhooks and HMAC
  signature verification sections therein.

> All four publish: a sandbox, signed webhooks, an API-key/secret auth model, a
> manual-review/appeal path, a DPA, and SOC 2 / ISO 27001 claims. Exact current
> values for pricing, rate limits, residency options, and subprocessor lists are
> **to be captured and verified in step 2**, not asserted here.

---

## Recommendation (NON-binding; requires human approval)

For a wallet-native, jurisdiction-sensitive product, **Persona** and **Sumsub**
are the two strongest primary candidates on the basis of (a) programmable
rule/workflow engines capable of encoding prohibited-jurisdiction logic, (b)
documented signed webhooks with replay protection, (c) mature sandbox
environments, and (d) published compliance posture (SOC 2 / ISO 27001 / DPA).
**Onfido** is a credible third with strong UK/EU heritage. **Veriff** is a viable
fourth, EU-centric.

Recommended primary/fallback pairing for evaluation: **Persona (primary)** with
**Sumsub (fallback)** — but a single provider is sufficient for eligibility since
the category is fail-closed and does not require high availability to be *safe*
(it must not grant eligibility when degraded; it may withhold it).

**This is a recommendation for review only.** It is not a selection.

## Approval boundary (blocking)

- Provider selection, contract, and account onboarding are **BLOCKED_REQUIRED**
  until a named human owner (Compliance owner + Legal counsel + Security owner —
  role placeholders; no named owner invented here) completes step 2 and grants
  explicit step-4 approval.
- Until then, production continues to run the fail-closed
  `UnavailableEligibilityProvider`.
- Legal adequacy is **not** claimed by this document.
