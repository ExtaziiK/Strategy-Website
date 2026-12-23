"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { BuilderSkeleton } from "@/components/states";
import { ButtonLink } from "@/components/ui/button";
import { Alert } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { normalizeCoin } from "@/lib/coins";
import { errorMessage } from "@/lib/format";
import { routes } from "@/lib/routes";
import { cachedStrategy, rememberStrategy } from "@/lib/store";
import { findTemplate } from "@/lib/templates";
import { EXCHANGES, defaultConfig, type Strategy, type StrategyConfig } from "@/lib/types";
import { StrategyBuilder } from "./StrategyBuilder";

const BLANK = defaultConfig();
const TIMEFRAME_RE = /^\d+[hdw]$/;

/** /strategy/new, /strategy/new?template=<key> and /strategy/new?from=<id> (duplicate). */
export default function NewStrategy() {
  const router = useRouter();
  const params = useSearchParams();
  const { user } = useAuth();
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

  /**
   * A blank strategy opens on the market the signed-in user actually trades. Duplicates and
   * templates keep their own market — overriding those would quietly change what they are.
   * Each value is re-validated here, because a stored preference older than a config change must
   * never put the builder into a state it cannot represent.
   */
  const defaults = useMemo(() => {
    if (!user) return null;
    const coin = normalizeCoin(user.default_coin);
    const exchange = EXCHANGES.some((e) => e.value === user.default_exchange) ? user.default_exchange : BLANK.exchange;
    const timeframe = TIMEFRAME_RE.test(user.default_timeframe) ? user.default_timeframe : BLANK.timeframe;
    return { coin, exchange, timeframe };
  }, [user]);

  const initial = useMemo<{ name: string; config: StrategyConfig }>(() => {
    if (source) return { name: `${source.name} (copy)`, config: source.config };
    if (template) return { name: template.name, config: template.config };
    return { name: "", config: defaults ? { ...BLANK, ...defaults } : BLANK };
  }, [source, template, defaults]);

  // The builder seeds its own state from props, so it needs a new key once defaults arrive.
  const defaultsKey = source || template || !defaults ? "" : `${defaults.coin}:${defaults.exchange}:${defaults.timeframe}`;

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
      key={`${templateKey ?? ""}:${fromId ?? ""}:${defaultsKey}`}
      mode="create"
      initialName={initial.name}
      initialConfig={initial.config}
      autoRun={Boolean(source || template)}
      onSave={onSave}
    />
  );
}
