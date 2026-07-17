import Link from "next/link";

// App shell for the product pages (feed / screener / detail): fixed navbar,
// the page body owns its own scroll. The marketing landing at "/" sits outside
// this group and renders its own chrome.
export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <header className="z-30 shrink-0 border-b border-edge bg-panel">
        <div className="mx-auto flex max-w-[1600px] items-center justify-between px-4 py-3">
          <Link href="/feed" className="flex items-center gap-2.5 text-ink">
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
            <Link href="/vaults" className="hover:text-ink">
              Agent Vaults
            </Link>
            {/* Execution is hidden from the nav for now; the route still resolves.
                Pre-IPO moved into the Feed as a tab (see feed/page.tsx). */}
          </nav>
        </div>
      </header>
      <main className="min-h-0 flex-1 overflow-y-auto">{children}</main>
    </div>
  );
}
