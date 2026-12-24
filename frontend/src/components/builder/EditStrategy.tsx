"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { BuilderSkeleton } from "@/components/states";
import { ButtonLink } from "@/components/ui/button";
import { Alert } from "@/components/ui/misc";
import { ApiError, api } from "@/lib/api";
import { errorMessage } from "@/lib/format";
import { routes } from "@/lib/routes";
import { cachedStrategy, rememberStrategy } from "@/lib/store";
import type { Strategy, StrategyConfig } from "@/lib/types";
import { StrategyBuilder, type Workspace } from "./StrategyBuilder";

export default function EditStrategy({ id, initialWorkspace = "single" }: { id: string; initialWorkspace?: Workspace }) {
  const router = useRouter();
  const [strategy, setStrategy] = useState<Strategy | null>(() => cachedStrategy(id));
  const [error, setError] = useState<{ message: string; notFound: boolean } | null>(null);

  useEffect(() => {
    if (strategy) return;
    const controller = new AbortController();
    api.getStrategy(id, controller.signal).then(
      (s) => {
        rememberStrategy(s);
        setStrategy(s);
      },
      (err) => {
        if (controller.signal.aborted) return;
        setError({ message: errorMessage(err, "Could not load the strategy."), notFound: err instanceof ApiError && err.status === 404 });
      },
    );
    return () => controller.abort();
  }, [id, strategy]);

  useEffect(() => {
    if (strategy) document.title = `Edit ${strategy.name} · BTC Backtester`;
  }, [strategy]);

  const onSave = async (name: string, config: StrategyConfig) => {
    const saved = await api.updateStrategy(id, name, config);
    rememberStrategy(saved);
    router.push(routes.results(id));
  };

  if (error) {
    return (
      <Alert
        tone="error"
        title={error.notFound ? "Strategy not found" : "Couldn't load the strategy"}
        action={<ButtonLink href="/" size="sm">Strategies</ButtonLink>}
      >
        {error.notFound ? "It may have been deleted." : error.message}
      </Alert>
    );
  }
  if (!strategy) return <BuilderSkeleton />;

  return (
    <StrategyBuilder
      key={`${strategy.id}:${initialWorkspace}`}
      mode="edit"
      initialName={strategy.name}
      initialConfig={strategy.config}
      initialWorkspace={initialWorkspace}
      autoRun={initialWorkspace === "single"}
      onSave={onSave}
      actions={
        <ButtonLink href={routes.results(id)} size="sm" variant="ghost" icon="arrowLeft">
          Results
        </ButtonLink>
      }
    />
  );
}
