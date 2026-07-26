import Link from "next/link";

import { ShimmerButton } from "@/components/shimmer-button";
import { cn } from "@/lib/utils";

/** The one navbar, used by the app shell and the marketing landing alike.
 *
 * `className` carries only the positioning each context needs (stacking order,
 * flex behaviour) — the markup itself stays identical everywhere, which is the
 * point: the landing used to drift with its own copy and an extra link.
 */
function Navbar({ className }: { className?: string }) {
  return (
    <header className={cn("border-b border-edge bg-panel", className)}>
      {/* gap- is load-bearing at narrow widths: justify-between alone lets the
          wordmark and the first link touch once the row runs out of room. */}
      <div className="mx-auto flex max-w-[1600px] items-center justify-between gap-3 px-3 py-3 sm:gap-6 sm:px-4">
        <Link href="/" className="flex shrink-0 items-center gap-2 text-ink sm:gap-2.5">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/cat.svg" alt="" className="h-5 w-auto sm:h-6" />
          <span className="text-base font-semibold tracking-tight sm:text-lg">
            <span className="text-accent">purp</span>
            <span className="text-white">.win</span>
          </span>
        </Link>
        <nav className="flex items-center gap-3 text-sm text-muted sm:gap-6">
          <Link href="/feed" className="hover:text-ink">
            Feed
          </Link>
          <Link href="/screener" className="hover:text-ink">
            Screener
          </Link>
          <Link href="/vaults" className="hover:text-ink">
            Agent Vaults
          </Link>
          {/* The shimmer control is a <button>, so the anchor carries the
              navigation and the button is taken out of the tab order and hidden
              from assistive tech — one control, not two nested ones.

              A plain <a>, not next/link: the agent app is a separate site
              (apps/app on app.purp.win), so this leaves the origin and there is
              no client-side route for Next to prefetch. */}
          <a
            href="https://app.purp.win/create"
            aria-label="Create agent"
            className="inline-flex"
          >
            <ShimmerButton
              tabIndex={-1}
              aria-hidden="true"
              shimmerColor="#ef5ca1"
              shimmerDuration="3s"
              // Panel, not card: the pill sits flush with the navbar background
              // instead of reading as a raised grey chip, with only the hairline
              // edge border and the sweep to define it.
              background="rgba(10,10,11,1)"
              // dark:text-black ships in the component and this app is always
              // dark — left alone the label goes black on a near-black pill.
              className="border-edge px-3 py-1.5 text-sm font-normal text-muted transition-colors hover:text-ink dark:text-muted dark:hover:text-ink sm:px-3.5"
            >
              Create agent
            </ShimmerButton>
          </a>
          {/* Execution is hidden for now; the route still resolves. Pre-IPO lives
              in the Feed as a tab (see feed/page.tsx). */}
        </nav>
      </div>
    </header>
  );
}

export { Navbar };
