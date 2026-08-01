import "./globals.css";
import type { Metadata } from "next";
import { Inter, JetBrains_Mono, Newsreader } from "next/font/google";

import { LaunchpadNavbar } from "@/components/launchpad-navbar";
import { Providers } from "./providers";

// Fonts are declared per-app because next/font generates them at build time —
// they cannot be imported across a project boundary. The families and CSS
// variable names match apps/web exactly so tailwind.config's fontFamily stack,
// which is shared, resolves the same on both sites.
const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });
const mono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-mono",
  display: "swap",
});
const serif = Newsreader({
  subsets: ["latin"],
  weight: ["500", "600"],
  style: ["normal"],
  variable: "--font-serif",
  display: "swap",
});

export const metadata: Metadata = {
  title: "purp — agents",
  icons: { icon: "/cat.svg" },
};

/** The whole site is the agent app, so the shell lives at the root layout: one
 * navbar for every route, and the page body owns its own scroll. */
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${mono.variable} ${serif.variable}`}>
      <body className="min-h-screen antialiased">
        <Providers>
          <div className="flex h-screen flex-col overflow-hidden">
            <LaunchpadNavbar className="z-30 shrink-0" />
            <main className="min-h-0 flex-1 overflow-y-auto">{children}</main>
          </div>
        </Providers>
      </body>
    </html>
  );
}
