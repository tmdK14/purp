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
      <div className="mx-auto flex max-w-[1600px] items-center justify-between px-4 py-3">
        <Link href="/" className="flex items-center gap-2.5 text-ink">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/cat.svg" alt="" className="h-6 w-auto" />
          <span className="text-lg font-semibold tracking-tight">
            <span className="text-accent">purp</span>
            <span className="text-white">.win</span>
          </span>
        </Link>
        <nav className="flex items-center gap-6 text-sm text-muted">
          <Link href="/feed" className="hover:text-ink">
            Feed
          </Link>
          <Link href="/screener" className="hover:text-ink">
            Screener
          </Link>
          {/* The shimmer control is a <button>, so the anchor carries the
              navigation and the button is taken out of the tab order and hidden
              from assistive tech — one control, not two nested ones. */}
          <Link href="/vaults" aria-label="Agent Vaults" className="inline-flex">
            <ShimmerButton
              tabIndex={-1}
              aria-hidden="true"
              shimmerColor="#ef5ca1"
              shimmerDuration="3s"
              // --cut is the gap the backdrop leaves around the spark, i.e. the
              // literal thickness of the sweep. The 0.05em default is sub-pixel
              // at this text size and reads as nothing once blurred.
              shimmerSize="0.2em"
              // card on panel: the same "barely lifted off the background" the
              // rest of the chrome uses, with a hairline edge border rather than
              // the component's white/10.
              background="rgba(18,18,20,1)"
              // dark:text-black ships in the component and this app is always
              // dark — left alone the label goes black on a near-black pill.
              className="border-edge px-3.5 py-1.5 text-sm font-normal text-muted transition-colors hover:text-ink dark:text-muted dark:hover:text-ink"
            >
              Agent Vaults
            </ShimmerButton>
          </Link>
          {/* Execution is hidden for now; the route still resolves. Pre-IPO lives
              in the Feed as a tab (see feed/page.tsx). */}
        </nav>
      </div>
    </header>
  );
}

export { Navbar };
