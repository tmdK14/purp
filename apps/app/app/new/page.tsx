"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { FormEvent, Suspense, useEffect, useState } from "react";

import { ConnectWallet } from "@/components/launchpad/connect-wallet";
import { api } from "@/lib/api";
import { useWallet } from "@/lib/wallet";

/** Step 1 of §5: one large conversational prompt, nothing else. */
function NewAgentForm() {
  const router = useRouter();
  const params = useSearchParams();
  const { token, ready } = useWallet();
  const [goal, setGoal] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const preset = params.get("goal");
    if (preset) setGoal(preset);
  }, [params]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!goal.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const agent = await api.createAgent(token, {
        goal_text: goal.trim(),
        idempotency_key: `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
      });
      router.push(`/launchpad/agents/?id=${agent.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the agent.");
      setBusy(false);
    }
  }

  if (ready && !token) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-16 text-center">
        <h1 className="text-lg font-semibold text-ink">Connect a wallet first</h1>
        <p className="mt-2 text-sm text-muted">
          Agents are owned by the wallet that creates them.
        </p>
        {/* Sign-in happens here rather than pointing at the Execution page,
            which is hidden from navigation — the old message sent people
            somewhere they could not find. */}
        <div className="mt-4 flex justify-center">
          <ConnectWallet compact />
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-2xl px-4 py-12">
      <h1 className="text-xl font-semibold tracking-tight text-ink sm:text-2xl">
        What should your trading agent accomplish?
      </h1>
      <p className="mt-2 text-sm text-muted">
        Plain language is enough. Mention markets, venues, what should confirm an entry,
        and any limits you want respected.
      </p>

      <form onSubmit={submit} className="mt-6">
        <textarea
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
          rows={8}
          autoFocus
          placeholder="Follow consistently profitable ETH wallets on Hyperliquid and Lighter. Confirm entries with funding and open interest. Avoid buying after large moves. Never risk more than 2% per trade."
          className="w-full resize-none rounded-lg border border-edge bg-card p-4 text-sm leading-relaxed text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none"
        />
        <div className="mt-3 flex items-center justify-between gap-3">
          <p className="text-xs text-muted">
            You will be able to attach files, links, wallets and markets next.
          </p>
          <button
            type="submit"
            disabled={busy || !goal.trim()}
            className="shrink-0 rounded-md border border-accent/50 bg-accent/10 px-4 py-2 text-sm text-ink transition-colors hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? "Interpreting…" : "Create agent"}
          </button>
        </div>
        {error && <p className="mt-3 text-sm text-rose-400">{error}</p>}
      </form>
    </div>
  );
}

export default function NewAgentPage() {
  return (
    <Suspense fallback={<div className="p-12 text-sm text-muted">Loading…</div>}>
      <NewAgentForm />
    </Suspense>
  );
}
