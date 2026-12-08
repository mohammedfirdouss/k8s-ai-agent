"use client";

import { useQuery } from "@tanstack/react-query";
import { getHealth } from "@/services/api";

// Backend liveness, re-checked every 30s so the header badge stays current,
// and more often while it is down.
export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: getHealth,
    refetchInterval: (query) => (query.state.status === "error" ? 5_000 : 30_000),
    // One retry so a single dropped request doesn't flag the backend offline.
    retry: 1,
  });
}
