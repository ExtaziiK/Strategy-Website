"use client";
import { Button, ButtonLink } from "@/components/ui/button";

export default function ErrorPage({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center py-24 text-center">
      <p className="text-sm font-medium text-down">Unexpected error</p>
      <h1 className="mt-2 text-2xl font-semibold tracking-tight">Something went wrong</h1>
      <p className="mt-2 text-sm text-muted">{error.message || "The page failed to render."}</p>
      <div className="mt-6 flex gap-2">
        <Button variant="primary" icon="refresh" onClick={reset}>
          Try again
        </Button>
        <ButtonLink href="/" variant="secondary">
          Strategies
        </ButtonLink>
      </div>
    </div>
  );
}
