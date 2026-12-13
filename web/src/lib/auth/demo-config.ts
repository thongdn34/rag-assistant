"use client";

import { useQuery } from "@tanstack/react-query";

import { getDemoConfig } from "@/lib/api/endpoints";

/** Server-side demo mode (SPEC §7). `undefined` while loading or when the api is unreachable. */
export function useDemoConfig() {
  return useQuery({ queryKey: ["demo-config"], queryFn: getDemoConfig, staleTime: Infinity }).data;
}
