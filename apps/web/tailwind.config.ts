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
        panel: "#0d1117",
        card: "#161b22",
        edge: "#21262d",
        muted: "#8b949e",
      },
    },
  },
  plugins: [],
};

export default config;
