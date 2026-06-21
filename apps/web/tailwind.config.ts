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
        // Dark trading-terminal palette — restrained, low-contrast chrome.
        panel: "#0a0d12", // app background / sticky bar
        card: "#11151c", // raised surfaces (barely lifted off the panel)
        edge: "#1b222b", // faint hairline borders
        muted: "#7e8794", // secondary text
        ink: "#e6e9ee", // primary text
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
