"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { AgentWorkspace } from "@/components/launchpad/agent-workspace";
import { useSession } from "@/lib/launchpad";

/** The persistent agent workspace.
 *
 * The agent id travels as a query parameter rather than a dynamic segment: this
 * app is a static export (next.config `output: "export"`), so a `[agentId]`
 * route would need `generateStaticParams` — impossible for user-created agents.
 * The vaults detail page resolves the same constraint the same way.
 */
function Workspace() {
  const params = useSearchParams();
  const { token, ready } = useSession();
  const id = Number(params.get("id"));

  if (!ready) return <div className="p-12 text-sm text-muted">Loading…</div>;
  if (!token) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-16 text-center">
        <h1 className="text-lg font-semibold text-ink">Connect a wallet</h1>
        <p className="mt-2 text-sm text-muted">
          This workspace is owned by the wallet that created the agent.
        </p>
      </div>
    );
  }
  if (!id || Number.isNaN(id)) {
    return <div className="p-12 text-sm text-muted">No agent selected.</div>;
  }
  return <AgentWorkspace agentId={id} token={token} />;
}

export default function AgentWorkspacePage() {
  return (
    <Suspense fallback={<div className="p-12 text-sm text-muted">Loading…</div>}>
      <Workspace />
    </Suspense>
  );
}
