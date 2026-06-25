import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "./lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        // Near-black, neutral palette — monochrome chrome so the single pink
        // accent reads as a nuance, never as noise.
        panel: "#0a0a0b", // app background / sticky bar
        card: "#121214", // raised surfaces (barely lifted off the panel)
        edge: "#202022", // faint hairline borders
        muted: "#82828c", // secondary text
        ink: "#ececee", // primary text
        // Brand pink — use sparingly (logo, focus, one live cue at a time).
        pink: "#ef5ca1",
        accent: "#ef5ca1",
        // Back-compat alias for existing `mint` / `bg-mint` usages → now pink.
        mint: "#ef5ca1",
      },
      fontFamily: {
        sans: [
          "var(--font-inter)",
          "system-ui",
          "-apple-system",
          "Segoe UI",
          "Roboto",
          "Helvetica",
          "Arial",
          "sans-serif",
        ],
        serif: ["var(--font-serif)", "ui-serif", "Georgia", "serif"],
        mono: [
          "var(--font-mono)",
          "ui-monospace",
          "SFMono-Regular",
          "Menlo",
          "Consolas",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};

export default config;
