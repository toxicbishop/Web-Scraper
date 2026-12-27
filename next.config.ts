import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  ...(process.env.NEXT_STANDALONE === "true" ? { output: "standalone" } : {}),
  async rewrites() {
    const internalApi = process.env.API_INTERNAL_URL?.replace(/\/$/, "");
    if (internalApi) {
      return [{ source: "/api/:path*", destination: `${internalApi}/api/:path*` }];
    }
    if (
      process.env.NODE_ENV === "development" &&
      !process.env.VERCEL &&
      !process.env.NEXT_PUBLIC_API_URL
    ) {
      return [
        {
          source: "/api/:path*",
          destination: "http://127.0.0.1:8000/api/:path*",
        },
      ];
    }
    return [];
  },
};

export default nextConfig;
