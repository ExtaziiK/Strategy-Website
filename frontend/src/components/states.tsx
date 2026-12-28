import { ButtonLink } from "./ui/button";
import { Skeleton, Spinner } from "./ui/misc";

export function StrategyNotFound() {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center py-24 text-center">
      <h1 className="text-2xl font-semibold text-fg">Strategy not found</h1>
      <p className="mt-2 text-sm text-muted">It may have been deleted, or the link is incomplete.</p>
      <ButtonLink href="/" variant="primary" icon="arrowLeft" className="mt-6">
        Back to strategies
      </ButtonLink>
    </div>
  );
}

export function ResultsSkeleton({ label = "Fetching candles and simulating trades…" }: { label?: string }) {
  return (
    <div className="space-y-4" aria-busy="true">
      <p className="flex items-center gap-2 text-sm text-muted" role="status">
        <Spinner size={14} />
        {label}
      </p>
      {/* Mirrors MetricsPanel: one hairline KPI strip, then the secondary statistics strip. */}
      <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line md:grid-cols-3 2xl:grid-cols-6">
        {Array.from({ length: 6 }, (_, i) => (
          <div key={i} className="space-y-2 bg-panel px-4 py-3">
            <Skeleton className="h-3 w-16" />
            <Skeleton className="h-6 w-24" />
            <Skeleton className="h-3 w-20" />
          </div>
        ))}
      </div>
      <Skeleton className="h-[112px] rounded-lg" />
      <Skeleton className="h-[420px] rounded-lg sm:h-[540px]" />
      <Skeleton className="h-[330px] rounded-lg" />
    </div>
  );
}

export function BuilderSkeleton() {
  return (
    <div aria-busy="true" className="grid grid-cols-1 gap-x-6 gap-y-5 lg:grid-cols-[minmax(0,1fr)_400px] lg:grid-rows-[auto_1fr]">
      <div className="space-y-2 lg:col-start-1 lg:row-start-1">
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-4 w-80 max-w-full" />
      </div>
      <Skeleton className="h-[640px] rounded-lg lg:col-start-2 lg:row-span-2 lg:row-start-1" />
      <Skeleton className="h-[420px] rounded-lg lg:col-start-1 lg:row-start-2" />
    </div>
  );
}

export function PageHeaderSkeleton() {
  return (
    <div className="space-y-2.5">
      <Skeleton className="h-3.5 w-24" />
      <Skeleton className="h-8 w-64 max-w-full" />
      <div className="flex gap-1.5">
        <Skeleton className="h-5 w-12" />
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-5 w-28" />
      </div>
    </div>
  );
}
