/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Static export, same as apps/web: everything is fetched client-side from
  // NEXT_PUBLIC_API_BASE_URL, so this deploys to Cloudflare Pages as plain
  // assets with no server runtime.
  output: "export",
  images: { unoptimized: true },
  trailingSlash: true,
  // The generated live-agent API client is consumed from the shared package.
  transpilePackages: ["@purp/client"],
  experimental: {
    // This app imports its shared code (lib/api, lib/types, lib/wallet, and the
    // generic components) straight out of ../web via a tsconfig path fallback.
    // Without externalDir, Next refuses to compile sources that live outside
    // the project root and the build fails on the first shared import.
    externalDir: true,
  },
};

export default nextConfig;
