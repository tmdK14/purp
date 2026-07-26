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
        // Mount-only fade for lists that appear in place. Deliberately CSS
        // rather than a JS animation library: an exit animation that fails to
        // unmount leaves invisible, still-focusable elements in the DOM, and a
        // decorative fade is not worth that risk or the bundle weight.
        "fade-up": {
          from: { opacity: "0", transform: "translateY(8px)" },
          to: { opacity: "1", transform: "translateY(0)" },
        },
      },
      animation: {
        "shimmer-slide":
          "shimmer-slide var(--speed) ease-in-out infinite alternate",
        "spin-around": "spin-around calc(var(--speed) * 2) infinite linear",
        "fade-up": "fade-up 180ms ease-out both",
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
