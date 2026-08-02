# Plan 6A.1 — Provider Candidate Matrix: Push

**Status: RESEARCH ONLY (Correction 8 / §14).** Candidate providers for the
**push** notification category (web/mobile push for incident + operational
alerts). Step (1) *candidate research*; ends at a **recommendation**. No provider
selected; no account, contract, or credential created; no adapter authorized. No
account exists.

> **No selection here.** Selection requires separate, explicit human approval.

## Mandatory provider sequence

1. **Candidate research** ← *this document*
2. Legal / privacy / security review
3. Recommendation
4. **Explicit selection approval** (`BLOCKED_REQUIRED`; no owner invented)
5. Contract / account onboarding
6. Adapter implementation (behind `PushProviderPort` / `NotificationSenderPort`)
7. Webhook-security review (delivery-receipt webhook signing where offered)
8. Sandbox verification
9. Real **testnet-staging** verification

## Failure posture (binding)

- **Push DEGRADES VISIBLY — it must NOT block emergency execution.** The
  production default (`apps/api/app/trading/notifications/providers/ports.py` →
  `ClosedPushProvider`) raises `SendError` (`retryable=False`) rather than
  silently emitting or dropping. A push failure is surfaced (metric, incident
  record, degrade-visible UI) but **never gates** halt/cancel/reconcile/exit or
  the emergency gateway.
- Existing readiness model (`apps/api/app/v1/live/routes_comms.py` +
  `push_verification.py`): a subscription is `TESTED` only after a successful test
  send; readiness is reported (`purp` push readiness) without blocking control
  paths.
- **Credentials separate per environment.** VAPID keys / provider keys / service
  accounts are per-environment; no production key in a lower environment.
- **Redaction:** endpoints/payloads are referenced by opaque refs
  (`endpoint_ref`, `payload_ref`); no session tokens, screening detail, or wallet
  evidence in push metadata that is logged.

## Adapter contract this category must satisfy

```
PushProviderPort.send(*, endpoint_ref, payload_ref) -> SendReceipt
# composed under NotificationSenderPort.send(...); failure -> raise SendError
```

## Evidence-citation caveat

URLs / facts cited from official docs by name; **re-verify in step 2** (no network
access here). Note the platform distinction: some options are *managed provider
services*, one is the *open Web Push standard* (self-hosted, no third-party
account) — relevant to vendor lock-in and subprocessor exposure.

---

## Candidate matrix (≥3 viable candidates)

Four options: three managed services plus the open Web Push standard.

| Dimension | **Firebase Cloud Messaging (FCM)** | **OneSignal** | **Web Push (VAPID, self-hosted)** | **Amazon SNS (mobile push)** |
|---|---|---|---|---|
| Official docs (verify) | firebase.google.com/docs/cloud-messaging | documentation.onesignal.com | RFC 8030/8291/8292 + MDN Push API | docs.aws.amazon.com/sns |
| Type | Managed (Google) | Managed (3rd-party) | Open standard, self-operated | Managed (AWS) |
| Supported platforms | Web, Android, iOS (via APNs) | Web, Android, iOS, email/SMS | Web (browsers supporting Push API) | iOS/Android/Web via platform apps |
| Supported jurisdictions | Global (Google infra) | Global | Global (browser push endpoints) | Global (AWS regions) |
| Data sources / role | Delivery transport only | Delivery + audience/analytics | Delivery transport only (you hold keys) | Delivery transport |
| Sandbox / test | Test tokens; separate project per env | Test devices/segments | Local/staging keys; test subscriptions | Sandbox platform apps |
| Signed delivery webhooks | Delivery receipts limited; BigQuery export (verify) | Delivery/confirmed webhooks (verify signing) | No provider webhook (you own the server) | Delivery status to CloudWatch/SNS (verify) |
| API auth | Service account (OAuth2 / workload identity) | REST API key + app id | VAPID application server keys (ECDSA P-256) | AWS SigV4 (IAM) |
| Rate limits | High; per-project quotas | Per-plan | Bounded by push endpoints/browser | Per-account quotas |
| Latency | Low | Low | Low (direct to push service) | Low |
| Availability / SLA | Google infra (no standalone FCM SLA; verify) | Published; enterprise SLA | Depends on browser push services + your server | AWS SLA |
| Data retention | Minimal message retention (TTL) | Configurable event retention | You control (self-hosted) | Minimal |
| Residency | Google global (limited control) | Verify | Full control (self-hosted) | Per AWS region |
| Subprocessors | Google | OneSignal + subprocessors | **None third-party** (self-hosted) | AWS |
| Privacy / security docs | Google Cloud SOC/ISO; DPA | SOC 2; DPA | N/A (your compliance) | AWS SOC/ISO; DPA |
| Incident history | Google status | status.onesignal.com | Browser push service status | AWS Health |
| Pricing | Free (FCM) | Free tier + paid | Infra cost only (self-hosted) | Per-message |
| Support | Firebase support | Email + enterprise | Community / self | AWS support tiers |
| Termination + data deletion | Delete project | Account closure + deletion | You control | Delete platform apps |
| Vendor lock-in | Moderate (SDK-coupled) | Higher (proprietary audience model) | **Lowest** (open standard) | Moderate (IAM-coupled) |
| Fallback behavior (our side) | `SendError` (degrade-visible); never blocks emergency path | Same | Same | Same |

### Official documentation references (cite by name; re-verify in step 2)

- **Firebase Cloud Messaging** — `https://firebase.google.com/docs/cloud-messaging`;
  HTTP v1 API + service-account auth sections therein.
- **OneSignal** — `https://documentation.onesignal.com/`; REST API + webhooks
  sections therein.
- **Web Push (open standard)** — RFC 8030 (Web Push)
  `https://datatracker.ietf.org/doc/html/rfc8030`, RFC 8291 (message encryption),
  RFC 8292 (VAPID) `https://datatracker.ietf.org/doc/html/rfc8292`; MDN Push API
  `https://developer.mozilla.org/en-US/docs/Web/API/Push_API`.
- **Amazon SNS (mobile push)** — `https://docs.aws.amazon.com/sns/`; mobile push
  and message signature verification sections therein.

---

## Recommendation (NON-binding; requires human approval)

For a web-first product, the **open Web Push standard (VAPID, self-hosted)** is
the strongest primary on privacy grounds: **no third-party subprocessor**, keys
held per-environment, and lowest vendor lock-in — at the cost of operating the
push server and per-browser endpoint handling. **FCM** is the strongest managed
alternative (free, workload-identity auth, broad platform reach) if native
mobile push is required. **OneSignal** is a viable third (fastest to integrate,
richer webhooks) but adds a proprietary audience subprocessor. **Amazon SNS** is a
viable fourth if standardizing on the same cloud/IAM boundary.

Recommended for evaluation: **Web Push/VAPID (primary)** with **FCM (fallback)**
for platforms Web Push does not cover. Because push is degrade-visible, the
fallback is a reach/resilience improvement, **not** a safety requirement — an
outage must not block any emergency action.

**Recommendation only. Not a selection.**

## Approval boundary (blocking)

- Selection / contract / onboarding **BLOCKED_REQUIRED** pending Legal + Security
  review and explicit approval (role placeholders; no named owner invented).
- Production continues on the fail-closed-refuse `ClosedPushProvider`.
- No legal adequacy claimed.
