import Link from "next/link";

// Marketing landing. Atmospheric near-black hero with a single pink glow
// (brand pink as the one chroma), a floating pill nav, and the wordmark hero.
export default function Landing() {
  return (
    <div className="relative min-h-screen overflow-hidden bg-panel">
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

      {/* Floating pill nav */}
      <header className="relative z-10 mx-auto max-w-5xl px-4 pt-5">
        <div className="flex items-center justify-between rounded-full border border-edge bg-card/60 py-2 pl-4 pr-2 backdrop-blur">
          <Link href="/" className="flex items-center gap-2 text-ink">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/cat.svg" alt="" className="h-6 w-auto" />
            <span className="text-base font-semibold tracking-tight">purp</span>
          </Link>
          <div className="flex items-center gap-1">
            <Link
              href="/screener"
              className="hidden rounded-full px-3.5 py-1.5 text-sm text-muted hover:text-ink sm:block"
            >
              Screener
            </Link>
            <Link
              href="/feed"
              className="rounded-full bg-accent px-4 py-1.5 text-sm font-semibold text-panel transition-opacity hover:opacity-90"
            >
              Launch App
            </Link>
          </div>
        </div>
      </header>

      {/* Hero */}
      <main className="relative z-10 mx-auto flex min-h-[calc(100vh-92px)] max-w-4xl flex-col items-center justify-center px-4 pb-20 text-center">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/cat.svg" alt="" className="mb-8 h-16 w-auto sm:h-20" />
        <h1 className="font-serif text-6xl leading-[0.95] tracking-tight text-ink sm:text-7xl md:text-8xl">
          Everything perps.
        </h1>
        <p className="mt-7 max-w-md text-balance text-base text-muted sm:text-lg">
          Every perp market across every venue, ranked live by what&apos;s actually
          moving.
        </p>
        <div className="mt-9 flex items-center gap-3">
          <Link
            href="/feed"
            className="rounded-full bg-accent px-6 py-3 text-sm font-semibold text-panel transition-opacity hover:opacity-90"
          >
            Open the feed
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
