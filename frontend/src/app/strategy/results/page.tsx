import type { Metadata } from "next";
import { Suspense } from "react";
import ResultsRoute from "@/components/routes/ResultsRoute";
import { PageHeaderSkeleton, ResultsSkeleton } from "@/components/states";

export const metadata: Metadata = { title: "Results" };

export default function Page() {
  return (
    <Suspense
      fallback={
        <div className="space-y-6">
          <PageHeaderSkeleton />
          <ResultsSkeleton label="Loading…" />
        </div>
      }
    >
      <ResultsRoute />
    </Suspense>
  );
}
