"use client";
import { useCallback, useSyncExternalStore } from "react";

/**
 * Live `window.matchMedia(query).matches`. The server render (and hydration) uses `serverValue`;
 * the real value is adopted right after hydration, so markup never mismatches.
 */
export function useMediaQuery(query: string, serverValue = false): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      const mql = window.matchMedia(query);
      mql.addEventListener("change", onChange);
      return () => mql.removeEventListener("change", onChange);
    },
    [query],
  );
  const getSnapshot = useCallback(() => window.matchMedia(query).matches, [query]);
  return useSyncExternalStore(subscribe, getSnapshot, () => serverValue);
}
