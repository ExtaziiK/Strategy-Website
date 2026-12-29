"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { BuilderSkeleton } from "@/components/states";
import { ButtonLink } from "@/components/ui/button";
import { Alert } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { normalizeCoin } from "@/lib/coins";
import { errorMessage } from "@/lib/format";
import { routes } from "@/lib/routes";
import { toDraft } from "@/lib/rules";
import { cachedStrategy, rememberStrategy } from "@/lib/store";
import { readImportHandoff, type ImportHandoff } from "@/lib/strategy-io";
import { findTemplate } from "@/lib/templates";
import { EXCHANGES, defaultConfig, type Strategy, type StrategyConfig } from "@/lib/types";
import { hasErrors, validateDraft } from "@/lib/validate";
import { StrategyBuilder } from "./StrategyBuilder";

const BLANK = defaultConfig();
const TIMEFRAME_RE = /^\d+[hdw]$/;

const subscribeNoop = () => () => {};
/** `undefined` while hydrating (storage is unknown on the server), so markup never mismatches. */
const serverHandoff = (): ImportHandoff | null | undefined => undefined;

/**
 * /strategy/new, /strategy/new?template=<key>, /strategy/new?from=<id> (duplicate) and
 * /strategy/new?import=<handoff> (from the Import JSON dialog).
 */
export default function NewStrategy() {
  const router = useRouter();
  const params = useSearchParams();
  const { user } = useAuth();
  const templateKey = params.get("template");
  const fromId = params.get("from");
  const importId = params.get("import");
  // Session storage is read through an external-store snapshot rather than in a state initialiser:
  // the server snapshot is `undefined`, so a hydrating render can never disagree with the server.
  const readHandoff = useCallback(() => (importId ? readImportHandoff(importId) : null), [importId]);
  const imported = useSyncExternalStore(subscribeNoop, readHandoff, serverHandoff);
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
    if (imported) return { name: imported.name, config: imported.config };
    if (source) return { name: `${source.name} (copy)`, config: source.config };
    if (template) return { name: template.name, config: template.config };
    return { name: "", config: defaults ? { ...BLANK, ...defaults } : BLANK };
  }, [imported, source, template, defaults]);

  // The builder seeds its own state from props, so it needs a new key once defaults arrive.
  const defaultsKey = imported || source || template || !defaults ? "" : `${defaults.coin}:${defaults.exchange}:${defaults.timeframe}`;

  // Templates and duplicates are known-good, so they backtest on open. An import only does when it
  // would pass the builder's own checks; otherwise it opens with nothing run, ready to be fixed.
  const importRunnable = useMemo(
    () => Boolean(imported && !hasErrors(validateDraft(toDraft(imported.name, imported.config)))),
    [imported],
  );

  const onSave = async (name: string, config: StrategyConfig) => {
    const strategy = await api.createStrategy(name, config);
    rememberStrategy(strategy);
    router.push(routes.results(strategy.id));
  };

  if (importId) {
    if (imported === undefined) return <BuilderSkeleton />;
    if (imported === null) {
      return (
        <Alert
          tone="warn"
          title="This imported strategy is no longer available"
          action={
            <ButtonLink href="/" size="sm" icon="upload">
              Import again
            </ButtonLink>
          }
        >
          Imports are kept in the browser tab that made them. Open Strategies and import the JSON again.
        </Alert>
      );
    }
  }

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
      key={`${templateKey ?? ""}:${fromId ?? ""}:${importId ?? ""}:${defaultsKey}`}
      mode="create"
      initialName={initial.name}
      initialConfig={initial.config}
      autoRun={imported ? importRunnable : Boolean(source || template)}
      onSave={onSave}
    />
  );
}
