import path from "node:path";
import type { NextConfig } from "next";

// STATIC_EXPORT=1 builds plain files into out/ (GitHub Pages). NEXT_PUBLIC_BASE_PATH is the sub-path the
// site is served from there, e.g. "/Strategy-Website". Without them, `next start` and `next dev` work as usual.
const staticExport = process.env.STATIC_EXPORT === "1";
const basePath = process.env.NEXT_PUBLIC_BASE_PATH || undefined;

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  basePath,
  ...(staticExport
    ? { output: "export", trailingSlash: true }
    : {
        // Old links, from before strategy pages took the id as a query parameter.
        async redirects() {
          return [
            { source: "/strategy/:id/results", destination: "/strategy/results?id=:id", permanent: true },
            { source: "/strategy/:id/edit", destination: "/strategy/edit?id=:id", permanent: true },
          ];
        },
      }),
  // A package-lock.json higher up (in the home folder) would otherwise be taken as the workspace root.
  turbopack: { root: path.join(__dirname) },
  outputFileTracingRoot: path.join(__dirname),
};

export default nextConfig;
