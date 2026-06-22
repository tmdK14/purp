import "./globals.css";
import type { Metadata } from "next";
import { Inter } from "next/font/google";
import Link from "next/link";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: { default: "purp.win", template: "%s · purp.win" },
  description:
    "Ranks perpetual-futures markets by objective trading conditions: liquidity, spread, OI, funding, volume, basis, volatility.",
  icons: { icon: "/cat.svg" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={inter.variable}>
      {/* App shell: fixed navbar, the page body owns its own scroll. This keeps
          page chrome from sliding under the navbar (no awkward half-overlap). */}
      <body className="flex h-screen flex-col overflow-hidden antialiased">
        <header className="z-30 shrink-0 border-b border-edge bg-panel">
          <div className="mx-auto flex max-w-[1600px] items-center justify-between px-4 py-3.5">
            <Link href="/" className="flex items-center gap-2.5 text-ink">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/cat.svg" alt="" className="h-9 w-auto" />
              <span className="text-3xl font-semibold tracking-tight">
                purp<span className="italic">.win</span>
              </span>
            </Link>
            <nav className="flex items-center gap-7 text-[15px] text-muted">
              <Link href="/" className="hover:text-ink">
                Feed
              </Link>
              <Link href="/screener" className="hover:text-ink">
                Screener
              </Link>
            </nav>
          </div>
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto">{children}</main>
      </body>
    </html>
  );
}
