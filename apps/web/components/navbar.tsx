import Link from "next/link";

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
          <Link
            href="/vaults"
            className="rounded-full px-2.5 py-1 text-accent ring-1 ring-accent/20 shadow-[0_0_10px_-3px_rgba(239,92,161,0.5)] transition-shadow hover:shadow-[0_0_14px_-2px_rgba(239,92,161,0.7)]"
          >
            Agent Vaults
          </Link>
          {/* Execution is hidden for now; the route still resolves. Pre-IPO lives
              in the Feed as a tab (see feed/page.tsx). */}
        </nav>
      </div>
    </header>
  );
}

export { Navbar };
