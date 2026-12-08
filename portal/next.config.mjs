// Next.js config for the portal.
// output "export": a static site (out/) with no server, which Vercel serves as files. The portal fetches the
// engine's JSON at runtime from /data/{month}/ (or /preview/{month}/ with npm run dev:preview), so a new
// publish needs a redeploy, never a code change.
/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "export",
  reactStrictMode: true,
};

export default nextConfig;
