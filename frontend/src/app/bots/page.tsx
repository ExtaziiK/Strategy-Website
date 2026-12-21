"use client";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { BotsPage } from "@/components/bots/BotsPage";
import { Spinner } from "@/components/ui/misc";

function BotsRouteInner() {
  const params = useSearchParams();
  return <BotsPage initialStrategyId={params.get("strategy")} />;
}

export default function BotsRoutePage() {
  return (
    <Suspense
      fallback={
        <div className="flex items-center gap-2 py-8 text-sm text-muted">
          <Spinner size={16} /> Loading trading bots…
        </div>
      }
    >
      <BotsRouteInner />
    </Suspense>
  );
}
