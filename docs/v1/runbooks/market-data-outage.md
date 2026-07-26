# Runbook: Market Data Outage (stale / absent venue feed)

Operator procedure for a stale or absent market-data feed -- a venue/collector
stops updating, or the marketplace cache stops refreshing. The controlling
principle: **the trust-guard never fabricates data.** Purp surfaces staleness
rather than inventing prices; the operator's job is to decide when to disable
affected markets and how to recover once the feed returns.

## Trust-guard invariant (BINDING)

Purp does **not** synthesize, carry-forward-as-fresh, or guess market data when
a feed is stale or absent. A missing/stale mark surfaces as **staleness**, not
as a fabricated number. Downstream, NAV/mark-dependent operations fail closed
rather than compute on invented inputs (e.g. control 13 NAV recalculate refuses
with `409 NAV_UNAVAILABLE` when required marks are not fresh; see
`admin-controls.md`). Do not attempt to "fill in" data to make a surface look
healthy -- staleness is the correct, honest state.

## Signals

- Alert **`MarketplaceDataStale`** -- the marketplace cache
  (`job="marketplace_cache"`) has not refreshed in >900s, sustained (see
  `marketplace-data-stale.md`). Marketplace/explore may serve stale listings.
- Elevated NAV-unavailable signals (`purp_nav_unavailable_total`,
  `nav-unavailable-elevated.md`) if marks feeding NAV are stale.
- Collector/upstream failures in structured logs for the affected venue.

## 1. Assess scope

1. Determine **which** feed is affected -- one venue, a set of markets, or the
   whole marketplace cache. Check structured logs for
   `job="marketplace_cache"` failures and for the upstream collector feeding it
   (`marketplace-data-stale.md` first steps;
   `purp_job_runs_total{job="marketplace_cache", result="failure"}`).
2. Distinguish **stale cache** (refresh loop failing) from **absent upstream**
   (the venue itself is down / rate-limiting / IP-blocked). For upstream IP
   blocks, an outbound proxy may be configured (`PURP_HTTP_PROXY`; see
   `docs/v1/deploy-config.md` section 2).
3. Confirm whether marks feeding **NAV/accounting** are affected. If NAV is
   diverging or invariants are firing, this is also an accounting concern --
   see `accounting-incident.md`.

## 2. Decide whether to disable affected markets

The marketplace showing staleness is safe by itself. Disable a market when
**new risk-taking** on stale data must be stopped -- i.e. you do not want agents
opening or increasing positions priced against a feed you no longer trust.

- **Disable** -- WS2 control 8a
  (`purp-admin market disable <market_id> --reason "..."`). This sets
  `markets.admin_disabled = true` independent of the venue-listing `is_active`
  signal. The runtime trade-intent chokepoint then rejects new `open`/`increase`
  intents on that market with `MARKET_DISABLED`, while **`reduce`/`close` keep
  flowing** so a vault can still de-risk out of the position
  (`docs/v1/admin-controls.md`).
- Prefer disabling the **specific** affected markets over broad action. If the
  outage is systemic, escalate to broader freeze options (paper-trading disable,
  control 9) per `accounting-incident.md`.

Note: `admin_disabled` is **separate** from the stale-market job's `is_active`.
The job may independently mark a market `is_active=false` when the venue listing
goes stale; that is automatic and distinct from an operator disable.

## 3. Recover

1. Confirm the upstream venue/collector is healthy again and the cache refresh
   loop is succeeding (`job="marketplace_cache"` success;
   `purp_marketplace_refresh_timestamp` advancing so
   `time() - refresh_timestamp` is back under the 900s threshold).
2. Confirm fresh marks are flowing for the affected markets before re-enabling.
3. **Re-enable** each market -- WS2 control 8b
   (`purp-admin market enable <market_id> --reason "..."`). This clears **only**
   `admin_disabled`; it never forces `is_active` true, so a market the
   stale-market job still judges stale correctly stays inactive until the
   listing signal recovers.
4. If NAV was affected and marks are now fresh, an operator may append a fresh
   authoritative snapshot via control 13 (`vault nav-recalculate`), which
   refuses if marks are still not fresh.

## Related

- `marketplace-data-stale.md` -- the `MarketplaceDataStale` alert and first steps.
- `nav-unavailable-elevated.md` -- elevated NAV-unavailable (stale marks -> NAV).
- `docs/v1/admin-controls.md` -- market disable/enable (controls 8a/8b), NAV recalc.
- `accounting-incident.md` -- when stale marks put accounting/NAV at risk.
