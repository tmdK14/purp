"use client";
/**
 * Typed live-agent query + command hooks (Plan 5).
 *
 * Queries read authoritative backend projections; commands send an
 * Idempotency-Key and, on success, invalidate + re-fetch the authoritative
 * projections (no optimistic financial state). Query keys include the agent id,
 * environment, and version refs where applicable.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { Schemas } from "../purp";
import { purp, newIdempotencyKey } from "../purp";
import { useLive } from "./provider";

type S = Schemas;

function q<T>(key: unknown[], path: string, query?: Record<string, string | number | boolean>) {
  // Live-agent reads NEVER fire before an authenticated session exists (public
  // and login routes, or pre-login, issue no requests).
  const { hasSession } = useLive();
  return useQuery<T>({
    queryKey: key,
    queryFn: () => purp.get<T>(path, { query }),
    enabled: hasSession,
  });
}

// --- reads ---------------------------------------------------------------- //
export const useAgents = () =>
  q<S["LiveAgentSummaryOut"][]>(["live", "agents"], "/v1/live/agents");

export const useAgent = (agentId: number) =>
  q<S["LiveAgentDetailOut"]>(["live", "agents", agentId], `/v1/live/agents/${agentId}`);

export const useReadiness = (agentId: number) =>
  q<S["LiveReadinessOut"]>(["live", "agents", agentId, "readiness"], `/v1/live/agents/${agentId}/readiness`);

export const usePositions = (agentId: number) =>
  q<S["LivePositionOut"][]>(["live", "agents", agentId, "positions"], `/v1/live/agents/${agentId}/positions`);

export const useBalances = (agentId: number) =>
  q<S["LiveBalanceOut"] | null>(["live", "agents", agentId, "balances"], `/v1/live/agents/${agentId}/balances`);

export const useOrders = (agentId: number) =>
  q<S["LiveOrderOut"][]>(["live", "agents", agentId, "orders"], `/v1/live/agents/${agentId}/orders`);

export const useFills = (agentId: number) =>
  q<S["LiveFillOut"][]>(["live", "agents", agentId, "fills"], `/v1/live/agents/${agentId}/fills`);

export const useTimeline = (agentId: number) =>
  q<S["LiveTimelineOut"]>(["live", "agents", agentId, "timeline"], `/v1/live/agents/${agentId}/timeline`);

export const useEffectiveRisk = (agentId: number) =>
  q<S["LiveEffectiveRiskOut"]>(["live", "agents", agentId, "effective-risk"], `/v1/live/agents/${agentId}/effective-risk`);

export const useEmergencyStatus = (agentId: number) =>
  q<S["LiveEmergencyStatusOut"]>(["live", "agents", agentId, "emergency"], `/v1/live/agents/${agentId}/emergency-status`);

export const useRecovery = (agentId: number) =>
  q<S["LiveRecoveryStatusOut"]>(["live", "agents", agentId, "recovery"], `/v1/live/agents/${agentId}/recovery`);

export const useWithdrawalReadiness = (agentId: number) =>
  q<S["LiveWithdrawalReadinessOut"]>(["live", "agents", agentId, "withdrawal"], `/v1/live/agents/${agentId}/withdrawal-readiness`);

export const useRevocationStatus = (agentId: number) =>
  q<{ state: string; user_action_required: boolean; venue_confirmed: boolean }>(
    ["live", "agents", agentId, "revocation"], `/v1/live/agents/${agentId}/credentials/revocation`);

export const useCreationFee = (agentId: number) =>
  q<S["LiveCreationFeeOut"]>(["live", "agents", agentId, "creation-fee"], `/v1/live/agents/${agentId}/creation-fee`);

export const useFeeObligations = (agentId: number) =>
  q<S["LiveFeeObligationOut"][]>(["live", "agents", agentId, "fee-obligations"], `/v1/live/agents/${agentId}/fee-obligations`);

export const useBacktests = (agentId: number) =>
  q<S["LiveBacktestOut"][]>(["live", "agents", agentId, "backtests"], `/v1/live/agents/${agentId}/backtests`);

export const useStrategyVersions = (agentId: number) =>
  q<S["LiveStrategyVersionOut"][]>(["live", "agents", agentId, "strategy-versions"], `/v1/live/agents/${agentId}/strategy-versions`);

// user-scoped
export const useEligibility = (environment: string) =>
  q<S["LiveEligibilityOut"]>(["live", "eligibility", environment], "/v1/live/eligibility", { environment });

export const useNotificationReadiness = (environment: string) =>
  q<S["LiveNotificationReadinessOut"]>(["live", "notification-readiness", environment], "/v1/live/notification-readiness", { environment });

export const useNotifications = (environment: string) =>
  q<S["LiveNotificationListOut"]>(["live", "notifications", environment], "/v1/live/notifications", { environment });

export const usePushReadiness = (environment: string) =>
  q<S["LivePushReadinessOut"]>(["live", "push", environment], "/v1/live/push-subscriptions", { environment });

// --- commands ------------------------------------------------------------- //
function useCommand<TBody, TResp>(
  method: "post",
  pathFor: (b: TBody) => string,
  invalidateFor: (b: TBody) => unknown[][]
) {
  const qc = useQueryClient();
  return useMutation<TResp, unknown, TBody>({
    mutationFn: (body: TBody) =>
      purp.post<TResp>(pathFor(body), { body, idempotencyKey: newIdempotencyKey() }),
    onSuccess: (_data, body) => {
      // No optimistic financial state: invalidate + re-fetch authoritative data.
      for (const key of invalidateFor(body)) qc.invalidateQueries({ queryKey: key });
    },
  });
}

export const useHalt = (agentId: number) =>
  useCommand<{ reason: string }, S["LiveCommandAcceptedOut"]>(
    "post",
    () => `/v1/live/agents/${agentId}/halt`,
    () => [["live", "agents", agentId], ["live", "agents", agentId, "emergency"]]
  );

export const useRequestRecovery = (agentId: number) =>
  useCommand<{ mode: "manual" | "automatic" }, S["LiveCommandAcceptedOut"]>(
    "post",
    () => `/v1/live/agents/${agentId}/recovery`,
    () => [["live", "agents", agentId, "recovery"]]
  );

export const useRequestRevocation = (agentId: number) =>
  useCommand<Record<string, never>, unknown>(
    "post",
    () => `/v1/live/agents/${agentId}/credentials/revocation`,
    () => [["live", "agents", agentId, "revocation"], ["live", "agents", agentId]]
  );

export const useActivation = (agentId: number) =>
  useCommand<S["LiveActivationIn"], S["LiveCommandAcceptedOut"]>(
    "post",
    () => `/v1/live/agents/${agentId}/activation`,
    () => [["live", "agents", agentId], ["live", "agents", agentId, "readiness"]]
  );

export const useAuthorizeAdditionalRisk = (agentId: number) =>
  useCommand<S["LiveAdditionalRiskIn"], S["LiveEffectiveRiskOut"]>(
    "post",
    () => `/v1/live/agents/${agentId}/risk-authorizations`,
    () => [["live", "agents", agentId, "effective-risk"], ["live", "agents", agentId]]
  );
