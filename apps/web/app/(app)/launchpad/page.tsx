"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useState } from "react";

import { ConnectWallet } from "@/components/launchpad/connect-wallet";
import { GoalComposer, type StagedFile } from "@/components/launchpad/goal-composer";
import { api } from "@/lib/api";
import { useWallet } from "@/lib/wallet";

/** The Launchpad entry point.
 *
 * §1 says the primary interface is a conversation, not a configuration form, and
 * §5 opens with one large prompt. So the composer leads and the explanatory
 * material sits beneath it — a visitor who already knows what they want types it
 * and never reads the rest.
 */
export default function LaunchpadPage() {
  const router = useRouter();
  const { token, ready } = useWallet();
  const [files, setFiles] = useState<StagedFile[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");

  const submit = useCallback(
    async ({ goal, files: staged }: { goal: string; files: StagedFile[] }) => {
      if (!token) {
        setError("Connect a wallet first — agents are owned by the wallet that creates them.");
        return;
      }
      setBusy(true);
      setError("");
      try {
        setProgress("Interpreting the goal…");
        const agent = await api.createAgent(token, {
          goal_text: goal,
          idempotency_key: `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
        });

        // Ingestion runs only now, because it needs the agent id. Each file is
        // uploaded individually and a failure is reported rather than swallowed:
        // an agent that silently lost a source would reason from evidence the
        // user believes it has.
        const failed: string[] = [];
        for (const [index, item] of staged.entries()) {
          setProgress(`Uploading ${index + 1} of ${staged.length}: ${item.name}`);
          try {
            await api.uploadAgentSource(token, agent.id, item.file);
          } catch {
            failed.push(item.name);
          }
          URL.revokeObjectURL(item.url);
        }

        setFiles([]);
        const query = failed.length
          ? `?id=${agent.id}&upload_failed=${encodeURIComponent(failed.join(","))}`
          : `?id=${agent.id}`;
        router.push(`/launchpad/agents/${query}`);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not create the agent.");
        setBusy(false);
        setProgress("");
      }
    },
    [token, router],
  );

  return (
    <div className="mx-auto max-w-[900px] px-4 py-10">
      <header className="max-w-2xl">
        <h1 className="text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
          Agent <span className="text-accent">Launchpad</span>
        </h1>
        <p className="mt-3 text-sm leading-relaxed text-muted">
          Describe what you want in your own words. Purp interprets the goal, proposes
          several genuinely different strategies, tests each one against collected
          history, and shows you exactly which rules fired and where every number came
          from. You approve one before anything runs.
        </p>
      </header>

      <section className="mt-8">
        <GoalComposer
          files={files}
          setFiles={setFiles}
          onSubmit={submit}
          busy={busy}
          disabled={ready && !token}
        />

        {busy && progress && <p className="mt-3 text-xs text-muted">{progress}</p>}

        {error && (
          <p className="mt-3 rounded-md border border-rose-500/30 bg-rose-500/5 p-2.5 text-sm text-rose-300">
            {error}
          </p>
        )}

        {ready && !token && (
          <div className="mt-3">
            <ConnectWallet reason="Agents are owned by the wallet that creates them. Nothing is signed except a sign-in message." />
          </div>
        )}

        <div className="mt-4 flex flex-wrap gap-2">
          <Link
            href="/launchpad/my-agents"
            className="rounded-md border border-edge bg-panel px-3 py-1.5 text-sm text-muted transition-colors hover:text-ink"
          >
            My agents
          </Link>
          <Link
            href="/launchpad/network"
            className="rounded-md border border-edge bg-panel px-3 py-1.5 text-sm text-muted transition-colors hover:text-ink"
          >
            Agent network
          </Link>
        </div>
      </section>

    </div>
  );
}
