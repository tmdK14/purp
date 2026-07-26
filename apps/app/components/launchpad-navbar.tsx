import Link from "next/link";

import { ConnectWallet } from "@/components/connect-wallet";
import { cn } from "@/lib/utils";

/** The navbar for app.purp.win.
 *
 * Once someone is building an agent, Feed / Screener / Vaults are noise — the
 * only navigation that matters is between their own agents, everyone else's,
 * and the sign-in that agent ownership depends on. That is the whole reason this
 * app is its own site rather than a section of purp.win.
 *
 * The wordmark, container widths and border match purp.win's `Navbar` exactly,
 * so crossing between the two reads as one product, not two.
 */
function LaunchpadNavbar({ className }: { className?: string }) {
  return (
    <header className={cn("border-b border-edge bg-panel", className)}>
      <div className="mx-auto flex max-w-[1600px] items-center justify-between gap-3 px-3 py-3 sm:gap-6 sm:px-4">
        {/* A plain anchor, not next/link: `/` is Explore on this host, so the
            wordmark has to leave the origin to still mean "back to the site". */}
        <a
          href="https://purp.win"
          className="flex shrink-0 items-center gap-2 text-ink sm:gap-2.5"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/cat.svg" alt="" className="h-5 w-auto sm:h-6" />
          <span className="text-base font-semibold tracking-tight sm:text-lg">
            <span className="text-accent">purp</span>
            <span className="text-white">.win</span>
          </span>
        </a>
        <nav className="flex items-center gap-3 text-sm text-muted sm:gap-6">
          <Link href="/" className="hover:text-ink">
            Explore
          </Link>
          <Link href="/create" className="hidden hover:text-ink sm:inline">
            Create
          </Link>
          <Link href="/my-agents" className="hover:text-ink">
            My agents
          </Link>
          {/* Compact: the ownership explainer belongs next to the act of
              creating an agent, not permanently in the chrome. */}
          <ConnectWallet compact />
        </nav>
      </div>
    </header>
  );
}

export { LaunchpadNavbar };
