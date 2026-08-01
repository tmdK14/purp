"use client";
import React from "react";
import { useQueryParam } from "@/lib/use-query-param";
import { Dashboard } from "@/features/live-agents/dashboard";
import { KillSwitch } from "@/features/live-agents/kill-switch";
import { ExecutionTimeline } from "@/features/live-agents/execution-timeline";
import { ReadinessPanel } from "@/features/live-agents/readiness-panel";
import { RiskPanel } from "@/features/live-agents/risk-panel";
import { StrategyVersions } from "@/features/live-agents/strategy-versions";
import { CreationFee } from "@/features/live-agents/creation-fee";
import { Funding } from "@/features/live-agents/funding";
import { Recovery } from "@/features/live-agents/recovery";
import { Revocation } from "@/features/live-agents/revocation";
import { Withdrawal } from "@/features/live-agents/withdrawal";
import { Eligibility } from "@/features/live-agents/eligibility";
import { EmailVerification } from "@/features/live-agents/email-verification";
import { PushSubscriptions } from "@/features/live-agents/push";
import { NotificationCenter } from "@/features/live-agents/notification-center";
import { WalletManager } from "@/features/wallets/wallet-manager";
import { EmergencyGatewayLink } from "@/features/live-agents/emergency-gateway-link";

export default function AgentWorkspace() {
  const id = useQueryParam("id");
  if (!id) {
    return (
      <main className="mx-auto max-w-4xl p-6" data-testid="agent-workspace">
        <p className="text-sm text-muted">Select an agent from your <a href="/" className="underline">agents list</a>.</p>
      </main>
    );
  }
  const agentId = Number(id);
  return (
    <main className="mx-auto max-w-4xl space-y-6 p-6" data-testid="agent-workspace">
      {/* Emergency controls stay at the very top and are always visible. */}
      <KillSwitch agentId={agentId} />
      <EmergencyGatewayLink />
      <Dashboard agentId={agentId} />
      <ExecutionTimeline agentId={agentId} />
      <ReadinessPanel agentId={agentId} />
      <RiskPanel agentId={agentId} />
      <StrategyVersions agentId={agentId} />
      <CreationFee agentId={agentId} />
      <Funding agentId={agentId} />
      <Recovery agentId={agentId} />
      <Revocation agentId={agentId} />
      <Withdrawal agentId={agentId} />
      <Eligibility />
      <EmailVerification />
      <PushSubscriptions />
      <NotificationCenter />
      <WalletManager />
    </main>
  );
}
