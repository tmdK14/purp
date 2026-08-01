import Link from "next/link";

/**
 * Public agent detail previously rendered an agent's historical, simulated
 * performance. It has been taken offline while the runtime is rebuilt for live
 * trading. The route is kept so existing links resolve to an intentional,
 * truthful state instead of a 404.
 */
export default function PublicAgentPage() {
  return (
    <div className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center px-4 py-24 text-center">
      <h1 className="text-lg font-semibold text-ink">Agent profiles are unavailable</h1>
      <p className="mt-3 text-sm leading-relaxed text-muted">
        Public agent pages are offline while the Launchpad is rebuilt for live
        trading.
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
