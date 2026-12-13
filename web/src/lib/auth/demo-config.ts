"use client";

import { useQuery } from "@tanstack/react-query";

import { getDemoConfig } from "@/lib/api/endpoints";
import { SSO } from "@/lib/env";

/** Server-side demo mode (SPEC §7). `undefined` while loading, when the api is unreachable, and with SSO. */
export function useDemoConfig() {
  return useQuery({ queryKey: ["demo-config"], queryFn: getDemoConfig, staleTime: Infinity, enabled: !SSO }).data;
}
