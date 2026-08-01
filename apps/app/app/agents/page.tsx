import Link from "next/link";

/**
 * The agent workspace deployed and ran agents on the paper runtime. It has been
 * taken offline while the runtime is rebuilt for live trading. The route is kept
 * so existing links resolve to an intentional, truthful state instead of a 404.
 */
export default function AgentWorkspacePage() {
  return (
    <div className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center px-4 py-24 text-center">
      <h1 className="text-lg font-semibold text-ink">The workspace is unavailable</h1>
      <p className="mt-3 text-sm leading-relaxed text-muted">
        Deploying and running agents is offline while the Launchpad is rebuilt
        for live trading.
      </p>
      <Link
        href="/"
        className="mt-6 rounded-lg border border-edge px-4 py-2 text-sm text-ink hover:border-accent/50"
      >
        Back
      </Link>
    </div>
  );
}
