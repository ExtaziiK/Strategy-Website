"use client";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { preloadCharts } from "@/components/charts";
import { LiveNewsPulse } from "@/components/research/LiveNewsPulse";
import { MonteCarloView } from "@/components/research/MonteCarloView";
import { OptimizeView } from "@/components/research/OptimizeView";
import { PortfolioView } from "@/components/research/PortfolioView";
import { WalkForwardView } from "@/components/research/WalkForwardView";
import { BacktestView } from "@/components/results/BacktestView";
import { CompareView, type CompareSlot } from "@/components/results/CompareView";
import { ResultsSkeleton } from "@/components/states";
import { ExportStrategyMenu } from "@/components/strategy-io/ExportStrategyMenu";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CoinBadge, Kbd, Spinner } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { api } from "@/lib/api";
import { coinOf, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, periodLabel, timeframeLabel } from "@/lib/format";
import { cloneDraft, fromDraft, toDraft, type Draft } from "@/lib/rules";
import { TEMPLATES } from "@/lib/templates";
import type { BacktestResponse, StrategyConfig } from "@/lib/types";
import { hasErrors, validateDraft, type FormErrors } from "@/lib/validate";
import { StrategyForm } from "./StrategyForm";

type Slot = "A" | "B";
const SLOTS: Slot[] = ["A", "B"];
/** Series A cobalt / series B amber: literal mirrors of `CHART.seriesA` / `CHART.seriesB`, because these
 *  also colour canvas chart lines (which cannot read CSS variables). */
const SLOT_COLORS: Record<Slot, string> = { A: "#3b82f6", B: "#f59e0b" };

/** What the results pane is showing. Only `compare` involves Draft B at all. */
export type Workspace = "single" | "compare" | "optimize" | "walk_forward" | "monte_carlo" | "portfolio" | "news";

export function parseWorkspace(raw: string | null | undefined): Workspace {
  if (
    raw === "compare" ||
    raw === "optimize" ||
    raw === "walk_forward" ||
    raw === "monte_carlo" ||
    raw === "portfolio" ||
    raw === "news"
  ) {
    return raw;
  }
  return "single";
}

const WORKSPACES: { value: Workspace; label: ReactNode }[] = [
  { value: "single", label: <><Icon name="chart" size={13} />Backtest</> },
  { value: "compare", label: <><Icon name="compare" size={13} />Compare</> },
  { value: "optimize", label: <><Icon name="sparkle" size={13} />Optimize</> },
  { value: "walk_forward", label: <><Icon name="shield" size={13} />Walk-Forward</> },
  { value: "monte_carlo", label: <><Icon name="dice" size={13} />Monte Carlo</> },
  { value: "portfolio", label: <><Icon name="layers" size={13} />Multi-Coin</> },
  { value: "news", label: <><Icon name="news" size={13} />News</> },
];

interface Run {
  status: "running" | "done" | "error";
  data?: BacktestResponse;
  config?: StrategyConfig;
  name?: string;
  error?: string;
  /** The config that produced `data`, to tell when the settings have changed since. */
  signature?: string;
}

type Runs = Partial<Record<Slot, Run>>;

const patch = (runs: Runs, slot: Slot, run: Run): Runs => (slot === "A" ? { ...runs, A: run } : { ...runs, B: run });

const subscribeNoop = () => () => {};
const isMacPlatform = () => /Mac|iPhone|iPad/.test(navigator.platform);

interface Props {
  mode: "create" | "edit";
  initialName: string;
  initialConfig: StrategyConfig;
  /** Run a backtest as soon as the page opens (editing, templates, duplicates). */
  autoRun?: boolean;
  /** Starting workspace tab (e.g. "portfolio" when opened from Results -> All coins). */
  initialWorkspace?: Workspace;
  onSave: (name: string, config: StrategyConfig) => Promise<void>;
  actions?: ReactNode;
}

export function StrategyBuilder({
  mode,
  initialName,
  initialConfig,
  autoRun = false,
  initialWorkspace = "single",
  onSave,
  actions,
}: Props) {
  const [drafts, setDrafts] = useState<Record<Slot, Draft>>(() => {
    const a = toDraft(initialName, initialConfig);
    return { A: a, B: cloneDraft(a, initialName ? `${initialName} (B)` : "Variant B") };
  });
  const [workspace, setWorkspace] = useState<Workspace>(initialWorkspace);
  const [active, setActive] = useState<Slot>("A");
  const [panelOpen, setPanelOpen] = useState(true);
  const [runs, setRuns] = useState<Runs>(() => (autoRun ? { A: { status: "running" } } : {}));
  const [showErrors, setShowErrors] = useState<Record<Slot, boolean>>({ A: false, B: false });
  const [nameRequired, setNameRequired] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const controllers = useRef<Partial<Record<Slot, AbortController>>>({});
  const panelRef = useRef<HTMLDivElement>(null);
  const resultsRef = useRef<HTMLElement>(null);
  const bEdited = useRef(false);
  const isMac = useSyncExternalStore(subscribeNoop, isMacPlatform, () => false);

  const compare = workspace === "compare";
  const slot: Slot = compare ? active : "A";
  const draft = drafts[slot];
  const errors = useMemo<FormErrors>(() => {
    const found = showErrors[slot] ? validateDraft(draft) : {};
    if (nameRequired && !draft.name.trim()) found.name = "Name the strategy to save it.";
    return found;
  }, [draft, slot, showErrors, nameRequired]);

  const startRun = useCallback((which: Slot, config: StrategyConfig, name: string) => {
    controllers.current[which]?.abort();
    const controller = new AbortController();
    controllers.current[which] = controller;
    const signature = JSON.stringify(config);
    api.runBacktest({ config }, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setRuns((r) => patch(r, which, { status: "done", data, config, name, signature }));
      },
      (err) => {
        if (!controller.signal.aborted) {
          setRuns((r) => patch(r, which, { ...r[which], status: "error", error: errorMessage(err, "The backtest failed.") }));
        }
      },
    );
    return controller;
  }, []);

  useEffect(() => {
    if (!autoRun) return;
    preloadCharts();
    const controller = startRun("A", fromDraft(toDraft(initialName, initialConfig)), initialName.trim() || "Strategy A");
    return () => controller.abort();
  }, [autoRun, initialConfig, initialName, startRun]);

  useEffect(() => {
    const pending = controllers.current;
    return () => {
      for (const controller of Object.values(pending)) controller?.abort();
    };
  }, []);

  const run = useCallback(
    (which: Slot[]) => {
      setNotice(null);
      // Number fields flag text they can't accept yet (e.g. "150" as a percentage).
      const invalid = panelRef.current?.querySelector<HTMLElement>("[data-invalid]");
      if (invalid) {
        invalid.focus();
        setNotice("Fix the highlighted field first.");
        return;
      }
      for (const s of which) {
        if (hasErrors(validateDraft(drafts[s]))) {
          setShowErrors((v) => ({ ...v, [s]: true }));
          if (compare) setActive(s);
          setNotice(compare ? `Strategy ${s} has settings to fix.` : "Some settings need fixing.");
          return;
        }
      }
      preloadCharts();
      for (const s of which) {
        const name = drafts[s].name.trim() || `Strategy ${s}`;
        setRuns((r) => patch(r, s, { ...r[s], status: "running", error: undefined }));
        startRun(s, fromDraft(drafts[s]), name);
      }
      if (window.matchMedia("(max-width: 1023px)").matches) {
        resultsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    },
    [drafts, compare, startRun],
  );

  const runAll = useCallback(() => {
    // "Run backtest" should always land you on the backtest, even from a research tab.
    if (workspace !== "single" && workspace !== "compare") setWorkspace("single");
    run(compare ? SLOTS : ["A"]);
  }, [run, compare, workspace]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.repeat) {
        e.preventDefault();
        runAll();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [runAll]);

  const updateDraft = (next: Draft) => {
    if (slot === "B") bEdited.current = true;
    setDrafts((d) => (slot === "A" ? { ...d, A: next } : { ...d, B: next }));
  };

  const copyAToB = () => {
    bEdited.current = true;
    setDrafts((d) => ({ ...d, B: cloneDraft(d.A, d.A.name.trim() ? `${d.A.name.trim()} (B)` : "Variant B") }));
    setActive("B");
  };

  const switchWorkspace = (next: Workspace) => {
    if (next === "compare" && !bEdited.current) {
      // Seed B from A the first time, so the two panels start from the same strategy.
      setDrafts((d) => ({ ...d, B: cloneDraft(d.A, d.A.name.trim() ? `${d.A.name.trim()} (B)` : "Variant B") }));
    }
    setActive(next === "compare" ? "B" : "A");
    setNotice(null);
    setWorkspace(next);
  };

  /**
   * A cell the user picked in the optimizer becomes Draft A, and is backtested straight away: the
   * whole point of the screen is to go from "this combination wins" to "show me its equity curve"
   * in one click.
   */
  const applyResearchConfig = useCallback(
    (next: StrategyConfig) => {
      const runName = drafts.A.name.trim() || "Strategy A";
      setDrafts((d) => ({ ...d, A: { ...toDraft(d.A.name, next), periodMode: d.A.periodMode } }));
      setShowErrors((v) => ({ ...v, A: false }));
      setNotice(null);
      setActive("A");
      setWorkspace("single");
      preloadCharts();
      setRuns((r) => patch(r, "A", { ...r.A, status: "running", error: undefined }));
      startRun("A", next, runName);
      if (window.matchMedia("(max-width: 1023px)").matches) {
        resultsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    },
    [drafts.A.name, startRun],
  );

  const applyTemplate = (key: string) => {
    const template = TEMPLATES.find((t) => t.key === key);
    if (!template) return;
    updateDraft(toDraft(draft.name.trim() ? draft.name : template.name, template.config));
    setNotice(null);
  };

  const save = async () => {
    setNotice(null);
    if (!draft.name.trim()) {
      setNameRequired(true);
      setNotice("Name the strategy to save it.");
      return;
    }
    if (hasErrors(validateDraft(draft))) {
      setShowErrors((v) => ({ ...v, [slot]: true }));
      setNotice("Some settings need fixing.");
      return;
    }
    setSaving(true);
    try {
      await onSave(draft.name.trim(), fromDraft(draft));
    } catch (err) {
      setNotice(errorMessage(err, "Could not save the strategy."));
      setSaving(false);
    }
  };

  // Draft A is the subject of the research tabs: Compare is the only mode that involves Draft B.
  const configA = useMemo(() => fromDraft(drafts.A), [drafts.A]);
  const selectCoinFromPortfolio = useCallback(
    (coin: CoinSymbol) => applyResearchConfig({ ...configA, coin }),
    [applyResearchConfig, configA],
  );
  const signatures = useMemo(
    () => ({ A: JSON.stringify(configA), B: JSON.stringify(fromDraft(drafts.B)) }),
    [configA, drafts.B],
  );
  const running = SLOTS.some((s) => runs[s]?.status === "running");
  // Rebuilt only when a run changes (or a never-run slot is renamed), so typing other settings in
  // Compare mode leaves the memoised CompareView alone.
  const nameA = drafts.A.name;
  const nameB = drafts.B.name;
  const slots = useMemo(() => {
    const names: Record<Slot, string> = { A: nameA, B: nameB };
    return SLOTS.map(
      (s): CompareSlot => ({
        id: s,
        color: SLOT_COLORS[s],
        status: runs[s]?.status,
        error: runs[s]?.error,
        name: runs[s]?.name ?? names[s],
        data: runs[s]?.data,
        config: runs[s]?.config,
      }),
    ) as [CompareSlot, CompareSlot];
  }, [runs, nameA, nameB]);
  const saveLabel = `${mode === "edit" ? "Save changes" : "Save strategy"}${compare ? ` (${slot})` : ""}`;
  const shortcut = `${isMac ? "⌘" : "Ctrl"} ↵`;

  return (
    // Desktop: the settings panel spans the full height on the right, so its Run button is in view
    // from the start. Mobile: header, settings, results, in that order.
    <div
      className={cn(
        "grid grid-cols-1 gap-x-6 gap-y-5 lg:grid-rows-[auto_1fr]",
        panelOpen && "lg:grid-cols-[minmax(0,1fr)_400px]",
      )}
    >
      <div className="flex flex-wrap items-end gap-x-4 gap-y-3 lg:col-start-1 lg:row-start-1">
        <div className="min-w-[min(100%,18rem)] flex-1">
          <h1 className="truncate text-2xl font-semibold text-fg">{mode === "edit" ? `Edit ${initialName}` : "New strategy"}</h1>
          <p className="mt-1 text-sm text-muted">
            {mode === "edit"
              ? "Try changes freely: nothing is saved until you press Save."
              : "Combine conditions, pick your coin (BTC, ETH, SOL, DOGE, HYPE, XMR), and backtest on historical candles."}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions}
          {/* Exports the draft being edited (A, or the active side in Compare), unsaved changes included. */}
          <ExportStrategyMenu getStrategy={() => ({ name: draft.name, config: fromDraft(draft) })} />
          <Select size="sm" aria-label="Load a template" value="" onChange={(e) => applyTemplate(e.target.value)} className="w-auto">
            <option value="" disabled>
              Load template…
            </option>
            {TEMPLATES.map((t) => (
              <option key={t.key} value={t.key}>
                {t.name}
              </option>
            ))}
          </Select>
          <Segmented label="Workspace" value={workspace} onChange={switchWorkspace} options={WORKSPACES} className="h-8" />
          <div className="hidden lg:block">
            <Button size="sm" variant="secondary" icon="panel" aria-pressed={panelOpen} onClick={() => setPanelOpen((v) => !v)}>
              {panelOpen ? "Hide settings" : "Show settings"}
            </Button>
          </div>
        </div>
      </div>

        <aside
          ref={panelRef}
          aria-label="Strategy settings"
          className={cn("min-w-0 lg:sticky lg:top-[4.5rem] lg:col-start-2 lg:row-span-2 lg:row-start-1 lg:self-start", !panelOpen && "lg:hidden")}
        >
          <div className="flex flex-col rounded-lg border border-line bg-panel lg:max-h-[calc(100dvh-6.5rem)]">
            {compare && (
              <div className="flex items-center gap-1.5 border-b border-line p-2">
                <div role="tablist" aria-label="Strategy being edited" className="grid min-w-0 flex-1 grid-cols-2 gap-0.5 rounded-md border border-line bg-canvas p-0.5">
                  {SLOTS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      role="tab"
                      aria-selected={active === s}
                      onClick={() => setActive(s)}
                      className={cn(
                        "flex min-w-0 cursor-pointer items-center gap-1.5 rounded px-2 py-1.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                        active === s ? "bg-hover text-fg" : "text-muted hover:text-fg",
                      )}
                    >
                      <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: SLOT_COLORS[s] }} />
                      <span className="truncate">
                        {s} · {drafts[s].name.trim() || "Untitled"}
                      </span>
                    </button>
                  ))}
                </div>
                <Button size="xs" variant="ghost" icon="copy" title="Replace B with a copy of A" onClick={copyAToB}>
                  A→B
                </Button>
              </div>
            )}
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-4">
              <StrategyForm key={slot} draft={draft} onChange={updateDraft} errors={errors} />
            </div>
            <div className="sticky bottom-0 z-10 rounded-b-lg border-t border-line bg-panel p-3 lg:static">
              {notice && (
                <p role="alert" className="mb-2 flex items-start gap-1.5 text-xs text-down">
                  <Icon name="alert" size={14} className="mt-px shrink-0" />
                  {notice}
                </p>
              )}
              <div className="flex gap-2">
                <Button variant="secondary" icon="save" loading={saving} onClick={save} className="flex-1">
                  {saveLabel}
                </Button>
                <Button variant="primary" icon="play" loading={running} onClick={runAll} className="flex-[1.3]">
                  {compare ? "Run both" : "Run backtest"}
                  <span className="hidden sm:inline-flex">
                    <Kbd>{shortcut}</Kbd>
                  </span>
                </Button>
              </div>
            </div>
          </div>
        </aside>

        <section ref={resultsRef} aria-label="Results" className="min-w-0 scroll-mt-20 lg:col-start-1 lg:row-start-2">
          {workspace === "compare" ? (
            slots.some((s) => s.status) ? (
              <CompareView slots={slots} />
            ) : (
              <EmptyResults compare onRun={runAll} shortcut={shortcut} />
            )
          ) : workspace === "optimize" ? (
            <OptimizeView
              config={configA}
              name={drafts.A.name.trim() || "Strategy A"}
              onApplyConfig={applyResearchConfig}
            />
          ) : workspace === "walk_forward" ? (
            <WalkForwardView config={configA} name={drafts.A.name.trim() || "Strategy A"} />
          ) : workspace === "monte_carlo" ? (
            <MonteCarloView config={configA} name={drafts.A.name.trim() || "Strategy A"} />
          ) : workspace === "portfolio" ? (
            <PortfolioView
              config={configA}
              name={drafts.A.name.trim() || "Strategy A"}
              onSelectCoin={selectCoinFromPortfolio}
            />
          ) : workspace === "news" ? (
            <LiveNewsPulse initialCoin={coinOf(configA)} />
          ) : (
            <SingleResults run={runs.A} stale={runs.A?.status === "done" && runs.A.signature !== signatures.A} onRun={runAll} shortcut={shortcut} />
          )}
        </section>
    </div>
  );
}

function SingleResults({ run, stale, onRun, shortcut }: { run?: Run; stale: boolean; onRun: () => void; shortcut: string }) {
  if (!run) return <EmptyResults onRun={onRun} shortcut={shortcut} />;
  if (!run.data || !run.config) {
    if (run.status === "error") {
      return (
        <Alert tone="error" title="The backtest failed" action={<Button size="sm" onClick={onRun}>Try again</Button>}>
          {run.error}
        </Alert>
      );
    }
    return <ResultsSkeleton />;
  }
  const updating = run.status === "running";
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-1 truncate text-base font-semibold">{run.name}</h2>
        <CoinBadge coin={coinOf(run.config)} />
        <Badge>{timeframeLabel(run.config.timeframe)}</Badge>
        <Badge>{periodLabel(run.config)}</Badge>
        {updating && (
          <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
            <Spinner size={12} /> Updating…
          </span>
        )}
        {stale && !updating && (
          <button
            type="button"
            onClick={onRun}
            className="inline-flex h-6 items-center gap-1.5 rounded-md border border-warn/30 bg-warn/10 px-2 text-xs font-medium text-warn transition-colors hover:bg-warn/15 focus-visible:outline-2 focus-visible:outline-brand"
          >
            <Icon name="refresh" size={12} />
            Settings changed: run again
          </button>
        )}
      </div>
      {run.status === "error" && (
        <Alert tone="error" title="The last run failed, showing the previous result">
          {run.error}
        </Alert>
      )}
      <div aria-busy={updating} className={cn("transition-opacity duration-200", updating && "pointer-events-none opacity-50")}>
        <BacktestView data={run.data} config={run.config} name={run.name ?? "backtest"} storageKey="builder:A" tradesOpen={false} />
      </div>
    </div>
  );
}

function EmptyResults({ compare = false, onRun, shortcut }: { compare?: boolean; onRun: () => void; shortcut: string }) {
  return (
    <Card className="flex flex-col items-center px-6 py-16 text-center sm:py-24">
      <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-line bg-raised text-brand-soft">
        <Icon name={compare ? "compare" : "chart"} size={22} />
      </div>
      <h2 className="mt-4 text-base font-semibold text-fg">{compare ? "Compare two variants" : "See how this strategy would have done"}</h2>
      <p className="mt-1.5 max-w-md text-sm text-muted">
        {compare
          ? "Edit A and B in the settings panel, then run both to compare them side by side."
          : "Set your entry and exit conditions, choose a coin, and run a backtest on real market history."}
      </p>
      <Button variant="primary" icon="play" className="mt-6" onClick={onRun}>
        {compare ? "Run both" : "Run backtest"}
      </Button>
      <p className="mt-2.5 text-xs text-faint">or press {shortcut} anywhere</p>
    </Card>
  );
}
