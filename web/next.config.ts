import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  // The portal is client-rendered against a separate API (auth token in localStorage), so there is
  // nothing for Cache Components / Partial Prefetching to cache on the server.
  cacheComponents: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
