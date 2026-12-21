import { PageHeaderSkeleton, ResultsSkeleton } from "@/components/states";

export default function Loading() {
  return (
    <div className="space-y-6">
      <PageHeaderSkeleton />
      <ResultsSkeleton label="Loading…" />
    </div>
  );
}
