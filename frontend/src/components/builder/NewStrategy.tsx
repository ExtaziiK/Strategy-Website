"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { BuilderSkeleton } from "@/components/states";
import { ButtonLink } from "@/components/ui/button";
import { Alert } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/format";
import { routes } from "@/lib/routes";
import { cachedStrategy, rememberStrategy } from "@/lib/store";
import { findTemplate } from "@/lib/templates";
import { defaultConfig, type Strategy, type StrategyConfig } from "@/lib/types";
import { StrategyBuilder } from "./StrategyBuilder";

const BLANK = defaultConfig();

/** /strategy/new, /strategy/new?template=<key> and /strategy/new?from=<id> (duplicate). */
export default function NewStrategy() {
  const router = useRouter();
  const params = useSearchParams();
  const templateKey = params.get("template");
  const fromId = params.get("from");
  const [fetched, setFetched] = useState<Strategy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const source = fromId ? (fetched?.id === fromId ? fetched : cachedStrategy(fromId)) : null;

  useEffect(() => {
    if (!fromId || source) return;
    const controller = new AbortController();
    api.getStrategy(fromId, controller.signal).then(
      (strategy) => {
        rememberStrategy(strategy);
        setFetched(strategy);
      },
      (err) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Could not load the strategy."));
      },
    );
    return () => controller.abort();
  }, [fromId, source]);

  const template = findTemplate(templateKey);
  const initial = useMemo<{ name: string; config: StrategyConfig }>(() => {
    if (source) return { name: `${source.name} (copy)`, config: source.config };
    if (template) return { name: template.name, config: template.config };
    return { name: "", config: BLANK };
  }, [source, template]);

  const onSave = async (name: string, config: StrategyConfig) => {
    const strategy = await api.createStrategy(name, config);
    rememberStrategy(strategy);
    router.push(routes.results(strategy.id));
  };

  if (fromId && !source) {
    return error ? (
      <Alert tone="error" title="Couldn't load the strategy to duplicate" action={<ButtonLink href="/strategy/new" size="sm">Start blank</ButtonLink>}>
        {error}
      </Alert>
    ) : (
      <BuilderSkeleton />
    );
  }

  return (
    <StrategyBuilder
      key={`${templateKey ?? ""}:${fromId ?? ""}`}
      mode="create"
      initialName={initial.name}
      initialConfig={initial.config}
      autoRun={Boolean(source || template)}
      onSave={onSave}
    />
  );
}
