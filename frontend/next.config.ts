import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Don't let `next dev` write its own AGENTS.md; the repo has one.
  agentRules: false,
};

export default nextConfig;
