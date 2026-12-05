import type { NextConfig } from "next";
import path from "node:path";

// The browser only talks to Next. Next proxies API calls to the local Python
// service, which keeps the FastAPI localhost and origin protections intact.
const backend = process.env.INBOX_RELAY_API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: path.join(__dirname),
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${backend}/api/:path*` },
    ];
  },
};

export default nextConfig;
