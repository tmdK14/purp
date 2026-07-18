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
      // Drives ShimmerButton: the spark sweeps across the pill while the conic
      // gradient inside it rotates. Without these the animate-* classes are
      // no-ops and the button renders static.
      keyframes: {
        "shimmer-slide": {
          to: { transform: "translate(calc(100cqw - 100%), 0)" },
        },
        "spin-around": {
          "0%": { transform: "translateZ(0) rotate(0)" },
          "15%, 35%": { transform: "translateZ(0) rotate(90deg)" },
          "65%, 85%": { transform: "translateZ(0) rotate(270deg)" },
          "100%": { transform: "translateZ(0) rotate(360deg)" },
        },
      },
      animation: {
        "shimmer-slide":
          "shimmer-slide var(--speed) ease-in-out infinite alternate",
        "spin-around": "spin-around calc(var(--speed) * 2) infinite linear",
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
