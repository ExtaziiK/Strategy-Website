import type { Metadata } from "next";
import { Suspense } from "react";
import NewStrategy from "@/components/builder/NewStrategy";
import { BuilderSkeleton } from "@/components/states";

export const metadata: Metadata = { title: "New strategy" };

export default function Page() {
  // useSearchParams (templates, duplicates) needs a Suspense boundary.
  return (
    <Suspense fallback={<BuilderSkeleton />}>
      <NewStrategy />
    </Suspense>
  );
}
