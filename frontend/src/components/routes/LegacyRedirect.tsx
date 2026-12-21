"use client";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { legacyRoute } from "@/lib/routes";

/** Sends old /strategy/<id>/results|edit links to their new address. */
export function LegacyRedirect() {
  const router = useRouter();
  useEffect(() => {
    const target = legacyRoute(window.location.pathname);
    if (target) router.replace(target);
  }, [router]);
  return null;
}
