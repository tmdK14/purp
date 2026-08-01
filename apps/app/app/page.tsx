import Link from "next/link";

/**
 * The public Explore listing showed retired agents and their historical
 * performance. It has been taken offline while the runtime is rebuilt for live
 * trading. The route is kept so existing links resolve to an intentional,
 * truthful state instead of a 404.
 */
export default function LaunchpadPage() {
  return (
    <div className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center px-4 py-24 text-center">
      <h1 className="text-lg font-semibold text-ink">Explore is unavailable</h1>
      <p className="mt-3 text-sm leading-relaxed text-muted">
        The agent Launchpad is being rebuilt for live trading. The public agent
        listing is offline while that work is underway.
      </p>
      <Link
        href="/create"
        className="mt-6 rounded-lg border border-edge px-4 py-2 text-sm text-ink hover:border-accent/50"
      >
        About the rebuild
      </Link>
    </div>
  );
}
