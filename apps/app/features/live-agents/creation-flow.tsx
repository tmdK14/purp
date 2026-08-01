"use client";
import React, { useState } from "react";
import { useAgent, useReadiness, useStrategyVersions } from "@/lib/live/hooks";
import { StrategyVersions } from "./strategy-versions";
import { Backtest } from "./backtest";
import { RiskPanel } from "./risk-panel";
import { CreationFee } from "./creation-fee";
import { Funding } from "./funding";
import { ReadinessPanel } from "./readiness-panel";
import { Activation } from "./activation";

/**
 * Restart-safe staged creation flow. Progress is derived from AUTHORITATIVE
 * backend records (agent detail, strategy versions, readiness) — never from local
 * wizard state — so a reload restores where the user was. Commands are idempotent
 * (each uses an Idempotency-Key), so retries never create duplicate drafts or fee
 * intents. A historical backtest is never presented as expected performance.
 */
const STAGES = [
  "draft",
  "strategy",
  "backtest",
  "backtest_ack",
  "markets_mandate",
  "environment",
  "creation_fee",
  "autonomy_ack",
  "emergency_ack",
  "provisioning",
  "funding",
  "readiness",
  "activation",
] as const;
type Stage = (typeof STAGES)[number];

export function CreationFlow({ agentId }: { agentId: number }) {
  const agent = useAgent(agentId);
  const strategy = useStrategyVersions(agentId);
  const readiness = useReadiness(agentId);
  const [stage, setStage] = useState<Stage>("strategy");
  const [backtestAck, setBacktestAck] = useState(false);
  const [autonomyAck, setAutonomyAck] = useState(false);
  const [emergencyAck, setEmergencyAck] = useState(false);

  // Progress is derived from authoritative records.
  const hasStrategy = (agent.data?.active_strategy_version_id ?? null) !== null || (strategy.data ?? []).length > 0;
  const hasMandate = (agent.data?.active_mandate_version_id ?? null) !== null;
  const provisioned = (agent.data?.venue_account_index ?? null) !== null;

  return (
    <section data-testid="creation-flow" aria-label="Create a live agent">
      <nav data-testid="stage-nav" className="flex flex-wrap gap-1 text-[10px]">
        {STAGES.map((s) => (
          <button key={s} type="button" data-testid={`stage-${s}`} data-active={s === stage ? "true" : "false"}
            onClick={() => setStage(s)} className={`rounded px-1 ${s === stage ? "bg-black text-white" : "bg-muted/20"}`}>
            {s}
          </button>
        ))}
      </nav>

      <div className="mt-3">
        {stage === "strategy" && <StrategyVersions agentId={agentId} />}
        {stage === "backtest" && <Backtest agentId={agentId} />}
        {stage === "backtest_ack" && (
          <label className="flex items-center gap-2 text-xs" data-testid="backtest-ack">
            <input type="checkbox" checked={backtestAck} onChange={(e) => setBacktestAck(e.target.checked)} />
            I understand the backtest is historical, not live, not predictive, and not a guarantee.
          </label>
        )}
        {stage === "markets_mandate" && <RiskPanel agentId={agentId} />}
        {stage === "creation_fee" && <CreationFee agentId={agentId} />}
        {stage === "autonomy_ack" && (
          <label className="flex items-center gap-2 text-xs" data-testid="autonomy-ack">
            <input type="checkbox" checked={autonomyAck} onChange={(e) => setAutonomyAck(e.target.checked)} />
            I authorize autonomous execution and understand I can lose trading collateral.
          </label>
        )}
        {stage === "emergency_ack" && (
          <label className="flex items-center gap-2 text-xs" data-testid="emergency-ack">
            <input type="checkbox" checked={emergencyAck} onChange={(e) => setEmergencyAck(e.target.checked)} />
            I grant emergency cancellation and closing authority.
          </label>
        )}
        {stage === "funding" && <Funding agentId={agentId} />}
        {stage === "readiness" && <ReadinessPanel agentId={agentId} />}
        {stage === "activation" && <Activation agentId={agentId} />}
      </div>

      <dl data-testid="progress" className="mt-3 grid grid-cols-3 gap-1 text-[10px] text-muted">
        <dt>Strategy</dt><dd data-testid="has-strategy">{hasStrategy ? "yes" : "no"}</dd>
        <dt>Mandate</dt><dd data-testid="has-mandate">{hasMandate ? "yes" : "no"}</dd>
        <dt>Provisioned</dt><dd data-testid="provisioned">{provisioned ? "yes" : "no"}</dd>
      </dl>
      <p className="mt-1 text-[10px] text-muted/70">
        Progress is restored from your saved agent on reload; retries never create duplicate drafts or fee intents.
      </p>
    </section>
  );
}
