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
        // Dark trading-terminal palette.
        panel: "#0a0d12", // app background / sticky bar
        card: "#141a22", // raised surfaces (cards, inputs)
        edge: "#232b36", // hairline borders
        muted: "#8b95a5", // secondary text
        ink: "#e8ebf0", // primary text
        // Hyperliquid signature mint.
        mint: "#50d2c1",
        accent: "#50d2c1",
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
      },
    },
  },
  plugins: [],
};

export default config;
