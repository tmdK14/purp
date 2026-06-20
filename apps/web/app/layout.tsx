import "./globals.css";
import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "purp.win — perp market screener",
  description:
    "Ranks perpetual-futures markets by objective trading conditions: liquidity, spread, OI, funding, volume, basis, volatility.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">
        <header className="sticky top-0 z-30 border-b border-edge bg-panel/90 backdrop-blur">
          <div className="mx-auto flex max-w-[1600px] items-center justify-between px-4 py-3">
            <Link href="/" className="flex items-center gap-2">
              <span className="text-lg font-bold tracking-tight text-violet-400">
                purp<span className="text-white">.win</span>
              </span>
              <span className="hidden rounded bg-card px-2 py-0.5 text-[11px] text-muted sm:inline">
                perp market intelligence
              </span>
            </Link>
            <nav className="flex items-center gap-4 text-sm text-muted">
              <Link href="/" className="hover:text-white">
                Screener
              </Link>
              <a
                href="http://localhost:8000/docs"
                target="_blank"
                rel="noreferrer"
                className="hover:text-white"
              >
                API
              </a>
            </nav>
          </div>
        </header>
        <main className="mx-auto max-w-[1600px] px-4 py-6">{children}</main>
        <footer className="mx-auto max-w-[1600px] px-4 py-8 text-xs text-muted">
          Market intelligence and ranking only. Not financial advice, not a trading
          signal, not price prediction.
        </footer>
      </body>
    </html>
  );
}
