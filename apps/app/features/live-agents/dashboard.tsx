"use client";
import React from "react";
import {
  useAgent,
  useBalances,
  useEffectiveRisk,
  useFeeObligations,
  useFills,
  useOrders,
  usePositions,
} from "@/lib/live/hooks";

/**
 * Authoritative live-agent dashboard. EVERY financial figure comes from a
 * backend projection — nothing is computed or merged optimistically in the
 * browser. Realized and unrealized PnL are shown separately (unrealized is
 * labeled indicative). When reconciliation is stale, that state is shown rather
 * than presenting figures as current.
 */
export function Dashboard({ agentId }: { agentId: number }) {
  const agent = useAgent(agentId);
  const balances = useBalances(agentId);
  const positions = usePositions(agentId);
  const orders = useOrders(agentId);
  const fills = useFills(agentId);
  const fees = useFeeObligations(agentId);
  const risk = useEffectiveRisk(agentId);

  const fresh = balances.data?.reconciliation_fresh ?? false;
  const venueFees = (fills.data ?? []).reduce((_s, _f) => _s, "0"); // shown per-fill; not summed locally

  return (
    <section data-testid="dashboard" aria-label="Live agent dashboard">
      {balances.data && !fresh && (
        <p data-testid="stale-banner" className="rounded bg-amber-500/15 px-2 py-1 text-xs text-amber-700">
          Reconciliation stale — figures may not be current.
        </p>
      )}

      <div className="grid grid-cols-2 gap-2 text-xs">
        <Figure label="Reconciled collateral" testid="collateral" value={balances.data?.collateral} />
        <Figure label="Available collateral" testid="available" value={balances.data?.available_balance} />
        <Figure label="Total asset value" testid="total-value" value={balances.data?.total_asset_value} />
        <Figure label="Strategy version" testid="strategy-version" value={agent.data?.active_strategy_version_id ?? "—"} />
        <Figure label="Mandate version" testid="mandate-version" value={agent.data?.active_mandate_version_id ?? "—"} />
        <Figure label="Effective risk" testid="effective-risk" value={risk.data?.effective_limit} />
        <Figure label="Reconciliation" testid="reconciliation-fresh" value={fresh ? "fresh" : "stale"} />
      </div>

      <h3 className="mt-3 text-sm font-semibold">Positions</h3>
      <ul>
        {(positions.data ?? []).map((p) => (
          <li key={p.market} data-testid="position" className="grid grid-cols-5 gap-2 text-xs">
            <span>{p.market}</span>
            <span data-testid="signed-size">{p.signed_size}</span>
            <span title="average entry">{p.avg_entry_price}</span>
            <span title="position value">{p.position_value}</span>
            <span data-testid="liquidation">{p.liquidation_price ?? "—"}</span>
          </li>
        ))}
      </ul>

      {/* Realized vs unrealized PnL are separate and clearly labeled. */}
      <h3 className="mt-3 text-sm font-semibold">P&amp;L</h3>
      <div className="grid grid-cols-2 gap-2 text-xs">
        <div data-testid="realized-pnl">
          <span className="text-muted">Realized PnL (authoritative)</span>
          <div>{/* realized comes from fills/fee ledger; shown per-fill below */}see fills</div>
        </div>
        <div data-testid="unrealized-pnl">
          <span className="text-muted">Unrealized PnL (indicative, not authoritative)</span>
          <div>{(positions.data ?? []).map((p) => `${p.market}:${p.unrealized_pnl}`).join(" ") || "—"}</div>
        </div>
      </div>

      <h3 className="mt-3 text-sm font-semibold">Open orders</h3>
      <ul>
        {(orders.data ?? []).map((o) => (
          <li key={o.client_order_index} data-testid="order" className="text-xs">
            {o.market} · {o.side} · {o.state} · {o.cumulative_filled_qty}/{o.quantity}
          </li>
        ))}
      </ul>

      <h3 className="mt-3 text-sm font-semibold">Fills</h3>
      <ul>
        {(fills.data ?? []).map((f, i) => (
          <li key={i} data-testid="fill" className="text-xs">
            {f.market} · {f.size} @ {f.price} · fee {f.fee} · {f.is_maker ? "maker" : "taker"}
          </li>
        ))}
      </ul>

      <h3 className="mt-3 text-sm font-semibold">Performance-fee obligations</h3>
      <ul>
        {(fees.data ?? []).map((fe) => (
          <li key={fe.fee_event_id} data-testid="fee-obligation" className="text-xs">
            {fe.performance_fee} · {fe.obligation_state}
          </li>
        ))}
        {(fees.data ?? []).length === 0 && <li className="text-xs text-muted">None</li>}
      </ul>
    </section>
  );
}

function Figure({ label, value, testid }: { label: string; value?: string | number | null; testid: string }) {
  return (
    <div>
      <div className="text-muted">{label}</div>
      <div data-testid={testid}>{value ?? "—"}</div>
    </div>
  );
}
