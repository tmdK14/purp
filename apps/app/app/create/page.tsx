import Link from "next/link";

/**
 * The legacy Launchpad has been retired. Agent creation is offline while
 * the runtime is rebuilt for live trading. The route is kept (rather than
 * removed) so existing links resolve to an intentional, truthful state instead
 * of a 404.
 */
export default function CreateAgentPage() {
  return (
    <div className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center px-4 py-24 text-center">
      <h1 className="text-lg font-semibold text-ink">Agent creation is unavailable</h1>
      <p className="mt-3 text-sm leading-relaxed text-muted">
        The Launchpad is being rebuilt for live trading. Creating new agents is
        offline while that work is underway. Nothing here trades simulated or
        real capital in the meantime.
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
