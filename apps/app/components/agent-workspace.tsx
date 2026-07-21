"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { AgentControlsPanel } from "@/components/launchpad/agent-controls";
import { AgentProfileCard } from "@/components/launchpad/agent-profile";
import { ConversationPanel } from "@/components/launchpad/conversation-panel";
import { EvidencePanel } from "@/components/launchpad/evidence-panel";
import { LiveAgentView } from "@/components/launchpad/live-agent-view";
import { RouteLab } from "@/components/launchpad/route-lab";
import { api } from "@/lib/api";
import { STATUS_LABEL, STATUS_TONE, useAgentStream, usePanelSizes } from "@/lib/launchpad";
import type {
  AgentActivity, AgentAlert, AgentConversationMessage, AgentControls, AgentDeployment,
  AgentDetail, AgentNetworkMessage, AgentNetworkPermission, TestType,
} from "@/lib/types";

type MobileTab = "conversation" | "workspace" | "evidence";

/** The persistent three-panel workspace (§4).
 *
 * Desktop shows all three; tablet drops evidence into a drawer; mobile tabs
 * between them. Panel widths are dragged and persisted, so the workspace comes
 * back the way it was left.
 */
function AgentWorkspace({ agentId, token }: { agentId: number; token: string }) {
  const [agent, setAgent] = useState<AgentDetail | null>(null);
  const [messages, setMessages] = useState<AgentConversationMessage[]>([]);
  const [deployments, setDeployments] = useState<AgentDeployment[]>([]);
  const [activity, setActivity] = useState<AgentActivity[]>([]);
  const [alerts, setAlerts] = useState<AgentAlert[]>([]);
  const [networkMessages, setNetworkMessages] = useState<AgentNetworkMessage[]>([]);
  const [networkPermissions, setNetworkPermissions] = useState<AgentNetworkPermission[]>([]);
  const [selectedRoute, setSelectedRoute] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<MobileTab>("workspace");
  const [drawer, setDrawer] = useState(false);
  const [sizes, setSizes] = usePanelSizes("purp_launchpad_panels", [340, 340]);

  const load = useCallback(async () => {
    try {
      const [detail, thread, deploys, acts, alertRows] = await Promise.all([
        api.agent(token, agentId),
        api.agentMessages(token, agentId),
        api.agentDeployments(token, agentId),
        api.agentActivity(token, agentId),
        api.agentAlerts(token, agentId),
      ]);
      setAgent(detail);
      setMessages(thread);
      setDeployments(deploys);
      setActivity(acts);
      setAlerts(alertRows);

      // Network data is fetched separately and allowed to fail: the network can
      // be disabled per deployment, and one optional tab going dark must not
      // blank the whole workspace.
      const [netMessages, netPermissions] = await Promise.allSettled([
        api.agentNetworkMessages(token, agentId),
        api.agentNetworkPermissions(token, agentId),
      ]);
      setNetworkMessages(netMessages.status === "fulfilled" ? netMessages.value : []);
      setNetworkPermissions(netPermissions.status === "fulfilled" ? netPermissions.value : []);
      setSelectedRoute((current) => current ?? detail.routes[0]?.id ?? null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load this agent.");
    }
  }, [agentId, token]);

  useEffect(() => {
    load();
  }, [load]);

  // The stream only tells us that something changed; the reload is the source of
  // truth. Keeps one code path for state rather than two that can disagree.
  useAgentStream(agentId, token, load);

  async function run<T>(action: () => Promise<T>) {
    setBusy(true);
    setError("");
    try {
      await action();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "That did not work.");
    } finally {
      setBusy(false);
    }
  }

  const conversation = (
    <ConversationPanel
      messages={messages}
      busy={busy}
      onSend={async (content) => {
        const clientId = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
        await run(() => api.sendAgentMessage(token, agentId, content, clientId));
      }}
    />
  );

  const evidence = (
    <EvidencePanel
      agent={agent}
      messages={messages}
      activity={activity}
      alerts={alerts}
      networkMessages={networkMessages}
      networkPermissions={networkPermissions}
      busy={busy}
      onAddSource={async (source_type, value, title) => {
        await run(() => api.addAgentSource(token, agentId, { source_type, value, title }));
      }}
      onUploadSource={async (file) => {
        await run(() => api.uploadAgentSource(token, agentId, file));
      }}
      onDeleteSource={(id) => run(() => api.deleteAgentSource(token, agentId, id))}
      onRevokePermission={(permissionId) =>
        run(() => api.revokeAgentNetworkPermission(token, agentId, permissionId))
      }
      onSendNetworkMessage={async (message) => {
        await run(() => api.sendAgentNetworkMessage(token, agentId, message));
      }}
      onAllowAll={() =>
        run(() =>
          api.setAgentNetworkPermission(token, agentId, {
            counterparty_agent_id: null,
            allow: true,
            // Narrowed to observations: opening an agent to *any* type would let
            // strangers challenge its strategy, which is a different decision
            // than letting them share what they see.
            allowed_types: ["market_observation"],
          }),
        )
      }
    />
  );

  // A killed or failed deployment is history, not the current state. Falling
  // back to `deployments[0]` meant a killed agent occupied the live view
  // forever and "Ready to deploy" never reappeared, so the agent could never be
  // restarted from the UI.
  const active =
    deployments.find((d) => d.status === "running") ??
    deployments.find((d) => d.status === "paused") ??
    null;
  const finished = deployments.filter((d) => d.status === "killed" || d.status === "failed");
  const approved = agent?.routes.find((r) => r.approved_at);

  const workspace = (
    <div className="space-y-6 p-4">
      {error && (
        <p className="rounded-md border border-rose-500/30 bg-rose-500/5 p-2.5 text-sm text-rose-300">
          {error}
        </p>
      )}
      {/* Once deployed, the running agent leads — the design surfaces below it
          stay available but stop being the point of the page. */}
      {active && (
        <LiveAgentView deployment={active} token={token} onChanged={load} />
      )}

      {!active && approved && (
        <DeployPanel
          approved={approved}
          busy={busy}
          redeploy={finished.length > 0}
          onDeploy={(mode, idempotencyKey) =>
            run(() =>
              api.deployAgent(token, agentId, {
                mode,
                starting_equity_usd: 10_000,
                idempotency_key: idempotencyKey,
              }),
            )
          }
        />
      )}

      <AgentProfileCard profile={agent?.profile ?? null} />
      <RouteLab
        routes={agent?.routes ?? []}
        selectedId={selectedRoute}
        busy={busy}
        templatesOnly={agent ? !agent.model_provider_available : false}
        onSelect={setSelectedRoute}
        onGenerate={() => run(() => api.generateRoutes(token, agentId, 3))}
        onTest={(routeId, type: TestType) => run(() => api.testRoute(token, routeId, type))}
        onApprove={(routeId) => run(() => api.approveRoute(token, routeId))}
        onRevise={(routeId, instruction) => run(() => api.reviseRoute(token, routeId, instruction))}
      />
      <AgentControlsPanel
        controls={agent?.profile?.controls ?? {}}
        busy={busy}
        onSave={(next: AgentControls) => run(() => api.setAgentControls(token, agentId, next))}
      />
    </div>
  );

  return (
    // h-full, not a viewport calc: the app layout's <main> is already sized to
    // the space below the navbar, so hardcoding its height here would silently
    // break the moment the navbar's padding changes.
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-edge bg-panel px-4 py-2.5">
        <div className="min-w-0">
          <h1 className="truncate text-sm font-semibold text-ink">
            {agent?.name || "Loading…"}
          </h1>
          <p className="text-[11px] text-muted">
            <span className={agent ? STATUS_TONE[agent.status] : ""}>
              {agent ? STATUS_LABEL[agent.status] : ""}
            </span>
            {agent?.model_budget_usd ? (
              <span className="ml-2">
                model spend ${agent.model_spend_usd.toFixed(2)} / $
                {agent.model_budget_usd.toFixed(2)}
              </span>
            ) : null}
          </p>
        </div>
        <div className="flex items-center gap-1">
          {/* §2: paper and live must be unmistakable. This asserted "paper" for
              every deployment, including a shadow or live one created through
              the API — the one place a wrong label is most costly. */}
          <span
            className={`hidden rounded-full border px-2 py-0.5 text-[10px] uppercase tracking-wide sm:inline ${
              active?.mode === "live"
                ? "border-rose-500/50 bg-rose-500/10 text-rose-300"
                : active?.mode === "shadow"
                  ? "border-amber-500/50 bg-amber-500/10 text-amber-300"
                  : "border-edge text-muted"
            }`}
          >
            {active?.mode === "live"
              ? "Live · real capital at risk"
              : active?.mode === "shadow"
                ? "Shadow · orders recorded, not sent"
                : "Paper · no capital at risk"}
          </span>
          <button
            type="button"
            onClick={() => setDrawer((open) => !open)}
            className="rounded-md border border-edge px-2 py-1 text-xs text-muted hover:text-ink lg:hidden xl:hidden"
          >
            Evidence
          </button>
        </div>
      </header>

      {/* Mobile: tabbed. */}
      <div className="flex shrink-0 border-b border-edge md:hidden">
        {(["conversation", "workspace", "evidence"] as MobileTab[]).map((option) => (
          <button
            key={option}
            type="button"
            onClick={() => setTab(option)}
            className={`flex-1 px-2 py-2 text-xs capitalize transition-colors ${
              tab === option
                ? "border-b-2 border-accent text-ink"
                : "border-b-2 border-transparent text-muted"
            }`}
          >
            {option}
          </button>
        ))}
      </div>

      <div className="flex min-h-0 flex-1">
        <aside
          style={{ width: sizes[0] }}
          className={`min-h-0 shrink-0 border-r border-edge bg-panel md:block ${
            tab === "conversation" ? "block w-full" : "hidden"
          }`}
        >
          {conversation}
        </aside>
        <Divider
          onResize={(delta) => setSizes([clamp(sizes[0] + delta, 260, 560), sizes[1]])}
        />

        {/* A section, not a <main>: the app layout already provides the page's
            main landmark, and nesting a second one leaves assistive tech with
            two competing "main content" targets. */}
        <section
          aria-label="Agent workspace"
          className={`min-h-0 flex-1 overflow-y-auto bg-panel md:block ${
            tab === "workspace" ? "block" : "hidden"
          }`}
        >
          {workspace}
        </section>

        <Divider
          onResize={(delta) => setSizes([sizes[0], clamp(sizes[1] - delta, 260, 560)])}
          className="hidden xl:block"
        />
        <aside
          style={{ width: sizes[1] }}
          className={`min-h-0 shrink-0 border-l border-edge bg-panel xl:block ${
            tab === "evidence" ? "block w-full" : "hidden"
          }`}
        >
          {evidence}
        </aside>
      </div>

      {/* Tablet: evidence as a drawer. */}
      {drawer && (
        <div className="fixed inset-0 z-40 hidden md:block xl:hidden">
          <button
            type="button"
            aria-label="Close evidence"
            onClick={() => setDrawer(false)}
            className="absolute inset-0 bg-black/60"
          />
          <div className="absolute right-0 top-0 h-full w-[380px] border-l border-edge bg-panel">
            {evidence}
          </div>
        </div>
      )}
    </div>
  );
}

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}

/** Launch review (§8) and mode choice.
 *
 * The backend accepts paper, shadow and live; the UI previously offered only
 * paper, which meant shadow mode — the thing that has to happen *before* live —
 * was unreachable except through the API.
 *
 * Live is shown but not offered. It needs six independent gates, one of which is
 * a shadow history that cannot exist yet, so presenting it as a button would be
 * offering something that will always refuse. Naming the requirement is more
 * honest than hiding the mode entirely.
 */
function DeployPanel({
  approved, busy, redeploy, onDeploy,
}: {
  approved: { label: string; version: number; spec_hash: string };
  busy: boolean;
  redeploy: boolean;
  onDeploy: (mode: "paper" | "shadow", idempotencyKey: string) => void;
}) {
  const [mode, setMode] = useState<"paper" | "shadow">("paper");
  // Minted once per mounted panel: a double-click reuses it (so the deployment
  // is not created twice), but a later deploy after a kill gets a fresh one.
  // Keying it on the spec hash alone made redeploying the same route impossible
  // — the second attempt collided and silently returned the dead deployment.
  const [attemptKey] = useState(
    () => `${approved.spec_hash.slice(0, 12)}-${Date.now().toString(36)}`,
  );

  return (
    <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/5 p-4">
      <h3 className="text-sm font-semibold text-ink">
        {redeploy ? "Deploy again" : "Ready to deploy"}
      </h3>
      <p className="mt-1 text-xs leading-relaxed text-muted">
        {approved.label} v{approved.version} is approved ({approved.spec_hash.slice(0, 12)}).
        You can pause or kill it at any time.
      </p>

      <div className="mt-3 space-y-1.5">
        <ModeOption
          id="paper"
          selected={mode === "paper"}
          onSelect={() => setMode("paper")}
          title="Paper"
          body="No capital at risk. Fills are simulated at the spec's own slippage assumption, so paper and backtest cost the same."
        />
        <ModeOption
          id="shadow"
          selected={mode === "shadow"}
          onSelect={() => setMode("shadow")}
          title="Shadow"
          body="Runs the entire live path against a connected venue account and stops immediately before submitting, recording exactly what it would have sent. Required before live."
        />
        <div className="rounded-md border border-edge bg-panel/50 p-2.5 opacity-60">
          <div className="text-xs font-medium text-ink">Live · not available</div>
          <p className="mt-0.5 text-[11px] leading-relaxed text-muted">
            Needs the live flag, an allowlisted owner, a connected venue account, an
            enabled venue, a recent venue reconciliation, and a shadow history. Build the
            shadow history first.
          </p>
        </div>
      </div>

      <button
        type="button"
        disabled={busy}
        onClick={() => onDeploy(mode, attemptKey)}
        className="mt-3 rounded-md border border-emerald-500/50 bg-emerald-500/10 px-3 py-1.5 text-sm text-ink transition-colors hover:bg-emerald-500/20 disabled:opacity-40"
      >
        {busy ? "Deploying…" : mode === "paper" ? "Start paper trading" : "Start shadow mode"}
      </button>
      {mode === "shadow" && (
        <p className="mt-2 text-[11px] text-amber-400">
          Shadow needs a connected venue account. Without one the deployment is refused.
        </p>
      )}
    </div>
  );
}

function ModeOption({
  id, selected, onSelect, title, body,
}: {
  id: string;
  selected: boolean;
  onSelect: () => void;
  title: string;
  body: string;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`block w-full rounded-md border p-2.5 text-left transition-colors ${
        selected
          ? "border-accent/50 bg-accent/10"
          : "border-edge bg-panel/50 hover:border-accent/30"
      }`}
    >
      <div className="text-xs font-medium text-ink">{title}</div>
      <p className="mt-0.5 text-[11px] leading-relaxed text-muted">{body}</p>
    </button>
  );
}


/** Drag handle. Pointer events so it works with mouse, pen and touch alike. */
function Divider({
  onResize, className = "",
}: { onResize: (delta: number) => void; className?: string }) {
  const last = useRef<number | null>(null);

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      className={`hidden w-1 shrink-0 cursor-col-resize bg-edge transition-colors hover:bg-accent/40 md:block ${className}`}
      onPointerDown={(event) => {
        last.current = event.clientX;
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (last.current === null) return;
        const delta = event.clientX - last.current;
        last.current = event.clientX;
        onResize(delta);
      }}
      onPointerUp={(event) => {
        last.current = null;
        event.currentTarget.releasePointerCapture(event.pointerId);
      }}
    />
  );
}

export { AgentWorkspace };
