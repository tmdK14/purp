# Plan 6A.1 — Provider Candidate Matrix: Email

**Status: RESEARCH ONLY (Correction 8 / §14).** Candidate providers for the
**email** notification category (incident / operational email delivery). Step (1)
*candidate research*; ends at a **recommendation**. No provider selected; no
account, contract, or credential created; no adapter authorized. No account
exists.

> **No selection here.** Selection requires separate, explicit human approval.

## Mandatory provider sequence

1. **Candidate research** ← *this document*
2. Legal / privacy / security review
3. Recommendation
4. **Explicit selection approval** (`BLOCKED_REQUIRED`; no owner invented)
5. Contract / account onboarding
6. Adapter implementation (behind `EmailProviderPort` / `NotificationSenderPort`)
7. Webhook-security review (delivery/bounce webhook signature verification)
8. Sandbox verification
9. Real **testnet-staging** verification

## Failure posture (binding)

- **Email DEGRADES VISIBLY — it must NOT block emergency execution.** The
  production default (`apps/api/app/trading/notifications/providers/ports.py` →
  `ClosedEmailProvider` / `ClosedNotificationSender`) raises `SendError`
  (`retryable=False`) rather than silently emitting or silently dropping. A send
  failure is surfaced (metric `purp_notification_delivery_*`, incident record,
  degrade-visible UI state) but **never gates** a halt, cancel, reconcile, exit,
  or the emergency gateway. Notification is a side channel, not a control path.
- **Contrast with eligibility/screening:** email/push are *degrade-visible*, not
  *fail-closed-safe* — a missing email must never stop an emergency action, and a
  provider outage must be observable, not silent.
- **Credentials separate per environment.** No production sending key in a lower
  environment; sandbox/sender identities are per-environment.
- **Redaction:** email bodies/recipients are referenced by opaque refs in the
  domain layer (`recipient_ref`, `subject_ref`, `body_ref`); no session tokens,
  screening detail, or wallet evidence appear in message metadata that is logged.

## Adapter contract this category must satisfy

```
EmailProviderPort.send(*, recipient_ref, subject_ref, body_ref) -> SendReceipt
# composed under:
NotificationSenderPort.send(*, channel, event_type, incident_id,
                            material_state_version, user_id) -> SendReceipt
# failure -> raise SendError(sanitized, retryable=bool)
```

`SendError.retryable` distinguishes transient (RETRYABLE) from permanent (FAILED);
the raw provider payload is never carried.

## Evidence-citation caveat

URLs / facts cited from official docs by name; **re-verify in step 2** (no network
access here).

---

## Candidate matrix (≥3 viable candidates)

Four established transactional-email providers with signed event webhooks and
sandbox/test modes.

| Dimension | **Amazon SES** | **Postmark** | **SendGrid (Twilio)** | **Mailgun (Sinch)** |
|---|---|---|---|---|
| Official docs (verify) | docs.aws.amazon.com/ses | postmarkapp.com/developer | docs.sendgrid.com | documentation.mailgun.com |
| Supported jurisdictions | Global; multi-region endpoints | Global | Global | Global; US + EU regions |
| Data sources / role | Transactional + bulk email delivery | Transactional-focused | Transactional + marketing | Transactional + marketing |
| Deliverability tooling | SES reputation dashboard, config sets | Strong transactional deliverability | Reputation tooling | Reputation tooling |
| Sandbox | Yes — SES sandbox mode (verified recipients) | Yes — test API token / sandbox | Yes — test/sandbox mode | Yes — sandbox domain |
| Signed webhooks | Delivery/bounce/complaint via SNS (SNS message signature verification) | Yes — HMAC/basic-auth-protected webhook; verify current signing | Yes — Event Webhook **signed (ECDSA)**, verification documented | Yes — HMAC-signed webhook (timestamp+token+signature) |
| API auth | AWS SigV4 (IAM) or SMTP creds | Server API token | API key (bearer) | API key |
| Rate limits | Account send-rate quota (raise via support) | Per-plan | Per-plan | Per-plan |
| Latency | Low; async accept | Low | Low | Low |
| Availability / SLA | AWS SLA | Published uptime; enterprise SLA | Twilio SLA | Sinch SLA |
| Data retention | Config-set / event retention configurable | Message stream retention (e.g. 45 days; verify) | Event retention configurable | Event retention configurable |
| Residency | Per AWS region chosen | US (verify) | US/EU (verify) | US + EU regions |
| Subprocessors | AWS subprocessor list | Published (verify) | Twilio subprocessor list | Sinch subprocessor list |
| Privacy / security docs | SOC/ISO/PCI (AWS); DPA | SOC 2; DPA | SOC 2; DPA | SOC 2; DPA |
| Incident history | AWS Health / status; review step 2 | status.postmarkapp.com | status.sendgrid.com | status page |
| Pricing | Low per-1k; pay-as-you-go | Per-message tiers | Per-email tiers + free tier | Per-message tiers |
| Support | AWS support tiers | Email support | Email + enterprise | Email + enterprise |
| Termination + data deletion | Delete identities/config; standard AWS | Account closure + deletion | Account closure + deletion | Account closure + deletion |
| Vendor lock-in | Low (SMTP + standard API); IAM-coupled if SigV4 | Low–moderate | Moderate | Moderate |
| Fallback behavior (our side) | `SendError` (degrade-visible); retry per `retryable`; never blocks emergency path | Same | Same | Same |

### Official documentation references (cite by name; re-verify in step 2)

- **Amazon SES** — `https://docs.aws.amazon.com/ses/`; event notifications via
  SNS with SNS message signature verification
  `https://docs.aws.amazon.com/sns/latest/dg/sns-verify-signature-of-message.html`.
- **Postmark** — Developer docs `https://postmarkapp.com/developer`; Webhooks
  overview `https://postmarkapp.com/developer/webhooks/webhooks-overview`.
- **SendGrid (Twilio)** — Docs `https://docs.sendgrid.com/`; Signed Event Webhook
  `https://docs.sendgrid.com/for-developers/tracking-events/getting-started-event-webhook-security-features`.
- **Mailgun (Sinch)** — Docs `https://documentation.mailgun.com/`; Webhook
  signature verification section therein.

---

## Recommendation (NON-binding; requires human approval)

**Amazon SES** is the strongest primary if the platform standardizes on the same
cloud/IAM boundary as the rest of the infrastructure (§ IAM matrix): lowest cost,
IAM-native auth (no separate long-lived API secret when using SigV4/workload
identity), and regional residency control. **Postmark** is the strongest
alternative when transactional deliverability and simple signed webhooks are the
priority. **SendGrid** is a viable third with a clearly documented ECDSA-signed
event webhook. **Mailgun** is a viable fourth with EU-region residency.

Recommended for evaluation: **Amazon SES (primary)** + **Postmark (fallback)**.
Because email is degrade-visible, a fallback improves *deliverability resilience*
but is **not** a safety requirement — an outage in both must still not block any
emergency action.

**Recommendation only. Not a selection.**

## Approval boundary (blocking)

- Selection / contract / onboarding **BLOCKED_REQUIRED** pending Legal + Security
  review and explicit approval (role placeholders; no named owner invented).
- Production continues on the fail-closed-refuse `ClosedEmailProvider`.
- No legal adequacy claimed.
