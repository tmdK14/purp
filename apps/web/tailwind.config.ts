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
        panel: "#ffffff",
        card: "#f7f7f8",
        edge: "#e6e6e8",
        muted: "#6b7280",
        ink: "#0a0a0a",
        // Hyperliquid signature mint, plus a darker shade for text on white.
        mint: "#50d2c1",
        accent: "#0d9488",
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
