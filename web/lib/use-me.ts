"use client";

import { useApi } from "@/lib/use-api";
import type { Me } from "@/lib/types";

/** The account behind the current token. Refetched whenever the token changes —
 *  `useApi` keys on it — so flipping the identity switch updates everything that
 *  reads this. */
export function useMe() {
  return useApi<Me>("/me");
}
