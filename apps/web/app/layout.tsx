import "./globals.css";
import type { Metadata } from "next";
import { Inter } from "next/font/google";
import Link from "next/link";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: "purp.win — perp market screener",
  description:
    "Ranks perpetual-futures markets by objective trading conditions: liquidity, spread, OI, funding, volume, basis, volatility.",
  icons: { icon: "/cat.svg" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={inter.variable}>
      <body className="min-h-screen antialiased">
        <header className="sticky top-0 z-30 border-b border-edge bg-panel/80 backdrop-blur">
          <div className="mx-auto flex max-w-[1600px] items-center justify-between px-4 py-3">
            <Link
              href="/"
              className="flex items-center gap-2 text-2xl font-normal tracking-tight text-ink"
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/cat.svg" alt="" className="h-6 w-auto" />
              purp<span className="italic">.win</span>
            </Link>
            <nav className="flex items-center gap-6 text-sm text-muted">
              <Link href="/" className="hover:text-ink">
                Feed
              </Link>
              <Link href="/screener" className="hover:text-ink">
                Screener
              </Link>
              <a
                href="https://purp-api-production.up.railway.app/docs"
                target="_blank"
                rel="noreferrer"
                className="hover:text-ink"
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
