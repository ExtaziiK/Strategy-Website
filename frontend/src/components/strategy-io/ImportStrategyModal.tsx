"use client";
/**
 * Import a strategy from JSON: paste it, pick a file or drop one anywhere on the dialog. Parsing and
 * validation live in `lib/strategy-io`; this file is only the dialog around them.
 */
import { useRouter } from "next/navigation";
import { useId, useMemo, useRef, useState, type DragEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { CONTROL, CONTROL_SM } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Badge, CoinBadge } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { coinOf } from "@/lib/coins";
import { cn, errorMessage, exchangeLabel, periodLabel, timeframeLabel } from "@/lib/format";
import { routes } from "@/lib/routes";
import { directionOf, leverageOf, toDraft } from "@/lib/rules";
import { rememberStrategy } from "@/lib/store";
import {
  MAX_IMPORT_CHARS,
  MAX_NAME_LENGTH,
  STRATEGY_SCHEMA,
  parseStrategyJson,
  ruleCounts,
  stashImportHandoff,
  type ImportFormat,
} from "@/lib/strategy-io";
import { DIRECTIONS, type Strategy } from "@/lib/types";
import { useDialogFocus } from "@/lib/use-dialog-focus";
import { validateDraft } from "@/lib/validate";

const FALLBACK_NAME = "Imported strategy";

const FORMAT_LABELS: Record<ImportFormat, string> = {
  envelope: "HyperBacktest export · v1",
  record: "Strategy record",
  config: "Raw config",
};

const PLACEHOLDER = `{
  "schema": "${STRATEGY_SCHEMA}",
  "name": "RSI mean reversion",
  "config": { "coin": "BTC", "timeframe": "1h", "buy_rules": [ … ], … }
}`;

const hasFiles = (event: DragEvent) => Array.from(event.dataTransfer.types).includes("Files");

function Cell({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className={cn("min-w-0 bg-panel px-3 py-2", className)}>
      <dt className="text-[11px] text-faint">{label}</dt>
      <dd className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[13px] text-fg">{children}</dd>
    </div>
  );
}

function ImportDialog({ onClose, onSaved }: { onClose: () => void; onSaved?: (strategy: Strategy) => void }) {
  const router = useRouter();
  const { user } = useAuth();
  const card = useRef<HTMLDivElement | null>(null);
  const textarea = useRef<HTMLTextAreaElement | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const [text, setText] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  /** `null` until the user edits the name, so a new paste shows its own name. */
  const [nameEdit, setNameEdit] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const titleId = useId();
  const descriptionId = useId();
  const errorId = useId();
  const nameId = useId();

  // A save in flight finishes by navigating; closing underneath it would only hide the outcome.
  const requestClose = () => {
    if (!saving) onClose();
  };
  useDialogFocus(card, requestClose, textarea);

  const result = useMemo(() => (text.trim() ? parseStrategyJson(text) : null), [text]);
  const strategy = result?.ok ? result.strategy : null;
  const parseError = result && !result.ok ? result.error : null;
  const error = fileError ?? parseError;
  const name = (nameEdit ?? strategy?.name ?? "").trim() || FALLBACK_NAME;

  // Settings that are well-formed but out of range: the builder can fix them, the backend would refuse them.
  const issues = useMemo(() => {
    if (!strategy) return [];
    return Object.values(validateDraft(toDraft("", strategy.config))).filter((m): m is string => Boolean(m));
  }, [strategy]);
  const counts = strategy ? ruleCounts(strategy.config) : null;

  const replaceText = (next: string, from: string | null) => {
    setText(next);
    setFileName(from);
    setFileError(null);
    setNameEdit(null);
    setSaveError(null);
  };

  const loadFile = async (file: File) => {
    // A strategy is a few KB; refuse a huge file before reading it into memory.
    if (file.size > MAX_IMPORT_CHARS * 4) {
      setFileError(`${file.name} is too large to be a strategy.`);
      return;
    }
    try {
      replaceText(await file.text(), file.name);
    } catch {
      setFileError(`Couldn't read ${file.name}.`);
    }
  };

  const openInBuilder = () => {
    if (!strategy || saving) return;
    const handoff = stashImportHandoff(name, strategy.config);
    router.push(routes.imported(handoff));
    onClose();
  };

  const save = async () => {
    if (!strategy || issues.length > 0 || saving) return;
    setSaving(true);
    setSaveError(null);
    try {
      const saved = await api.createStrategy(name, strategy.config);
      rememberStrategy(saved);
      onSaved?.(saved);
      router.push(routes.results(saved.id));
      onClose();
    } catch (err) {
      setSaveError(errorMessage(err, "Could not save the strategy."));
      setSaving(false);
    }
  };

  const onDragOver = (event: DragEvent) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    if (!dragging) setDragging(true);
  };
  const onDragLeave = (event: DragEvent) => {
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
    setDragging(false);
  };
  const onDrop = (event: DragEvent) => {
    // Always swallow a file drop on the dialog: the browser would otherwise navigate to the file.
    if (!hasFiles(event)) return;
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file) void loadFile(file);
  };

  const direction = strategy ? DIRECTIONS.find((d) => d.value === directionOf(strategy.config))?.label : null;
  const leverage = strategy ? leverageOf(strategy.config) : 1;
  const status = error
    ? error
    : strategy
      ? `Ready to import ${name}: ${coinOf(strategy.config)}, ${timeframeLabel(strategy.config.timeframe)}, ${counts?.total ?? 0} rules.`
      : "";

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-canvas/80 px-4 py-8 backdrop-blur-sm sm:items-center"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <div
        ref={card}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        tabIndex={-1}
        className="w-full max-w-2xl overflow-hidden rounded-lg border border-line-strong bg-panel shadow-2xl shadow-black/50 outline-none"
      >
        <header className="relative border-b border-line px-5 py-4">
          <button
            type="button"
            onClick={requestClose}
            aria-label="Close import dialog"
            className="absolute right-3 top-3 inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-faint transition-colors hover:bg-hover hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
          >
            <Icon name="x" size={14} />
          </button>
          <div className="pr-8">
            <h2 id={titleId} className="text-base font-semibold text-fg">
              Import strategy
            </h2>
            <p id={descriptionId} className="mt-1.5 text-xs leading-5 text-muted">
              Paste JSON from <span className="text-fg">Export JSON</span>, a raw strategy config, or drop a{" "}
              <span className="font-mono text-fg">.json</span> file anywhere on this dialog.
            </p>
          </div>
        </header>

        <div className="space-y-4 px-5 py-4">
          <div>
            <div className="mb-1.5 flex items-center justify-between gap-3">
              <label htmlFor={`${titleId}-json`} className="text-xs font-medium text-muted">
                Strategy JSON
              </label>
              <div className="flex min-w-0 items-center gap-2">
                {fileName && (
                  <span className="min-w-0 truncate font-mono text-[11px] text-faint" title={fileName}>
                    {fileName}
                  </span>
                )}
                <Button size="xs" variant="secondary" icon="upload" onClick={() => fileInput.current?.click()}>
                  Choose file
                </Button>
                <input
                  ref={fileInput}
                  type="file"
                  accept=".json,application/json"
                  hidden
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void loadFile(file);
                    event.target.value = ""; // picking the same file again still fires
                  }}
                />
              </div>
            </div>
            <div className="relative">
              <textarea
                ref={textarea}
                id={`${titleId}-json`}
                value={text}
                onChange={(event) => replaceText(event.target.value, null)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
                    event.preventDefault();
                    openInBuilder();
                  }
                }}
                placeholder={PLACEHOLDER}
                spellCheck={false}
                autoComplete="off"
                aria-invalid={Boolean(error) || undefined}
                aria-describedby={error ? errorId : undefined}
                rows={9}
                className={cn(
                  CONTROL,
                  "block max-h-[45vh] min-h-36 w-full resize-y rounded-md px-3 py-2.5 font-mono text-xs leading-5",
                  dragging && "border-brand bg-brand/[0.04]",
                )}
              />
              {dragging && (
                <div className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-md border border-dashed border-brand bg-panel/85 text-sm font-medium text-fg">
                  <Icon name="upload" size={16} className="mr-2 text-brand-soft" />
                  Drop the .json file to load it
                </div>
              )}
            </div>
            {error && (
              <p id={errorId} className="mt-1.5 flex items-start gap-1.5 text-xs text-down">
                <Icon name="alert" size={13} className="mt-px shrink-0" />
                {error}
              </p>
            )}
          </div>

          {strategy && counts && (
            <section aria-label="Preview" className="overflow-hidden rounded-md border border-line">
              <div className="flex flex-wrap items-end gap-3 border-b border-line bg-raised/40 px-3 py-2.5">
                <div className="min-w-0 flex-1">
                  <label htmlFor={nameId} className="mb-1 block text-[11px] text-faint">
                    Name
                  </label>
                  <input
                    id={nameId}
                    value={nameEdit ?? strategy.name}
                    onChange={(event) => setNameEdit(event.target.value)}
                    placeholder={FALLBACK_NAME}
                    maxLength={MAX_NAME_LENGTH}
                    autoComplete="off"
                    className={cn(CONTROL, CONTROL_SM, "w-full px-2.5")}
                  />
                </div>
                <Badge className="mb-1.5">{FORMAT_LABELS[strategy.format]}</Badge>
              </div>
              <dl className="grid grid-cols-2 gap-px bg-line sm:grid-cols-3">
                <Cell label="Coin">
                  <CoinBadge coin={coinOf(strategy.config)} showPair />
                </Cell>
                <Cell label="Timeframe">
                  <span className="font-mono">{timeframeLabel(strategy.config.timeframe)}</span>
                </Cell>
                <Cell label="Direction">
                  <span className="truncate">{direction}</span>
                  {leverage > 1 && <span className="font-mono tabular-nums text-muted">· {leverage}×</span>}
                </Cell>
                <Cell label="Rules">
                  <span className="font-mono tabular-nums">{counts.total}</span>
                  <span className="truncate text-xs text-muted">
                    {counts.entry} entry · {counts.exit} exit{counts.filter > 0 ? ` · ${counts.filter} filter` : ""}
                  </span>
                </Cell>
                <Cell label="Period">
                  <span className="truncate">{periodLabel(strategy.config)}</span>
                </Cell>
                <Cell label="Exchange">
                  <span className="truncate">{exchangeLabel(strategy.config.exchange)}</span>
                </Cell>
              </dl>
              {(strategy.warnings.length > 0 || issues.length > 0) && (
                <ul className="space-y-1 border-t border-line px-3 py-2.5 text-xs">
                  {issues.length > 0 && (
                    <li className="flex items-start gap-1.5 text-warn">
                      <Icon name="alert" size={13} className="mt-px shrink-0" />
                      <span>
                        {issues.length === 1 ? "1 setting needs" : `${issues.length} settings need`} fixing before this can run
                        or be saved: <span className="text-fg/80">{issues[0]}</span> Open it in the builder to fix{" "}
                        {issues.length === 1 ? "it" : "them"}.
                      </span>
                    </li>
                  )}
                  {strategy.warnings.map((warning) => (
                    <li key={warning} className="flex items-start gap-1.5 text-muted">
                      <Icon name="info" size={13} className="mt-px shrink-0 text-faint" />
                      {warning}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          {saveError && (
            <p role="alert" className="flex items-start gap-1.5 text-xs text-down">
              <Icon name="alert" size={13} className="mt-px shrink-0" />
              {saveError}
            </p>
          )}

          <p role="status" aria-live="polite" className="sr-only">
            {status}
          </p>
        </div>

        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3">
          <p className="min-w-0 flex-1 text-[11px] leading-4 text-faint">
            {user
              ? `Saves privately to ${user.display_name}'s library.`
              : "Not signed in: a saved strategy is visible to everyone using this server."}
          </p>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="ghost" onClick={requestClose} disabled={saving}>
              Cancel
            </Button>
            <Button
              size="sm"
              variant="secondary"
              icon="save"
              loading={saving}
              disabled={!strategy || issues.length > 0}
              title={issues.length > 0 ? "Fix the flagged settings in the builder first" : undefined}
              onClick={() => void save()}
            >
              Save to library
            </Button>
            <Button size="sm" variant="primary" icon="edit" disabled={!strategy || saving} onClick={openInBuilder}>
              Open in builder
            </Button>
          </div>
        </footer>
      </div>
    </div>
  );
}

/** Mounted only while open, so every open starts from an empty paste box. */
export function ImportStrategyModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  onSaved?: (strategy: Strategy) => void;
}) {
  if (!open) return null;
  return <ImportDialog onClose={onClose} onSaved={onSaved} />;
}
