import Link from "next/link";

import { Navbar } from "@/components/navbar";

// Marketing landing. Atmospheric near-black hero with a single pink glow
// (brand pink as the one chroma), a floating pill nav, and the wordmark hero.
export default function Landing() {
  return (
    <div className="relative flex min-h-screen flex-col overflow-hidden bg-panel">
      {/* Atmospheric pink glow */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            "radial-gradient(ellipse 80% 60% at 50% 116%, rgba(239,92,161,0.30), transparent 62%)," +
            "radial-gradient(ellipse 50% 45% at 85% 8%, rgba(239,92,161,0.10), transparent 60%)," +
            "radial-gradient(ellipse 45% 40% at 10% 0%, rgba(239,92,161,0.08), transparent 60%)",
        }}
      />

      <Navbar className="relative z-10" />

      {/* Hero */}
      <main className="relative z-10 mx-auto flex w-full max-w-4xl flex-1 flex-col items-center justify-center px-4 pb-20 text-center">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/cat.svg" alt="" className="mb-8 h-16 w-auto sm:h-20" />
        <h1 className="text-5xl font-black leading-[0.9] tracking-normal text-ink sm:text-7xl md:text-8xl">
          Everything perps.
        </h1>
        <p className="mt-5 text-base font-medium tracking-tight text-muted sm:text-lg">
          Discover. Compare. Execute.
        </p>
        <div className="mt-9 flex items-center gap-3">
          <Link
            href="/feed"
            className="rounded-full bg-accent px-6 py-3 text-sm font-semibold text-panel transition-opacity hover:opacity-90"
          >
            Open feed
          </Link>
          <Link
            href="/screener"
            className="rounded-full border border-edge px-6 py-3 text-sm font-medium text-ink transition-colors hover:border-accent/50"
          >
            Screener
          </Link>
        </div>
      </main>
    </div>
  );
}
