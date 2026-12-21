import type { Metadata } from "next";
import { Suspense } from "react";
import EditRoute from "@/components/routes/EditRoute";
import { BuilderSkeleton } from "@/components/states";

export const metadata: Metadata = { title: "Edit strategy" };

export default function Page() {
  return (
    <Suspense fallback={<BuilderSkeleton />}>
      <EditRoute />
    </Suspense>
  );
}
