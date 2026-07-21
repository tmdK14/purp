import type { Config } from "tailwindcss";

import webConfig from "../web/tailwind.config";

/** The palette, keyframes and fonts are apps/web's, imported rather than copied.
 *
 * Brand tokens drifting between the two sites would be the most visible possible
 * failure of this split, so there is exactly one definition of them. Only
 * `content` differs: Tailwind has to scan this app's own sources plus the shared
 * apps/web files it renders, or classes used only by those shared components get
 * dropped from the stylesheet.
 */
const config: Config = {
  ...webConfig,
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "../web/components/**/*.{ts,tsx}",
    "../web/lib/**/*.{ts,tsx}",
  ],
};

export default config;
