/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Static export so the whole frontend deploys to Cloudflare Pages as static
  // assets. All data is fetched client-side from NEXT_PUBLIC_API_BASE_URL, so no
  // server runtime is needed.
  output: "export",
  images: { unoptimized: true },
  trailingSlash: true,
};

export default nextConfig;
