"use client";
import { Icon } from "@/components/ui/icons";
import { Badge } from "@/components/ui/misc";
import type { ProtectionLevels, RuleProgressItem, RuleSection, StrategyProgress } from "@/lib/bot-types";
import { cn, formatNumber, formatPct, formatPrice, formatSignedUsd } from "@/lib/format";

const SECTION_META: Record<RuleSection, { label: string; group: "long" | "short"; tone: string }> = {
  buy: { label: "Long Entry", group: "long", tone: "text-buy" },
  filter: { label: "Long Filter", group: "long", tone: "text-brand-soft" },
  sell: { label: "Long Exit", group: "long", tone: "text-sell" },
  short: { label: "Short Entry", group: "short", tone: "text-short" },
  short_filter: { label: "Bear Filter", group: "short", tone: "text-brand-soft" },
  cover: { label: "Short Cover", group: "short", tone: "text-short-exit" },
};

const GROUP_ORDER: Record<RuleSection, number> = {
  buy: 0,
  filter: 1,
  sell: 2,
  short: 0,
  short_filter: 1,
  cover: 2,
};

/**
 * Entry readiness and exit readiness answer two different questions, so they are never counted
 * together: "2/3 met" on a mixed set tells an operator nothing about whether a trade can open.
 */
const ENTRY_SECTIONS: ReadonlySet<RuleSection> = new Set(["buy", "filter", "short", "short_filter"]);
const EXIT_SECTIONS: ReadonlySet<RuleSection> = new Set(["sell", "cover"]);

export interface EntryReadiness {
  group: "long" | "short";
  label: string;
  met: number;
  total: number;
  ready: boolean;
  /** Distance of the nearest rule still blocking the entry, e.g. "−15.9% below". */
  hint: string | null;
}

/** Entry + filter readiness for one side, ignoring every exit rule. */
export function entryReadiness(rules: RuleProgressItem[], group: "long" | "short"): EntryReadiness | null {
  const entries = rules.filter((r) => ENTRY_SECTIONS.has(r.section) && SECTION_META[r.section]?.group === group);
  if (entries.length === 0) return null;
  const met = entries.filter((r) => r.met).length;
  const blocking = entries.find((r) => !r.met);
  return {
    group,
    label: group === "long" ? "Long Entry" : "Short Entry",
    met,
    total: entries.length,
    ready: met === entries.length,
    hint: blocking ? distanceLabel(blocking, 1) : null,
  };
}

/** The level that closes the open position right now, e.g. "Cover > $49,123". */
export function exitTriggerLabel(rules: RuleProgressItem[], side: "long" | "short"): string | null {
  const section: RuleSection = side === "long" ? "sell" : "cover";
  const rule = rules.find((r) => r.section === section && r.unit === "price" && r.rhs_value !== null);
  if (!rule) return null;
  const below = /<|crosses below/.test(rule.label);
  return `${side === "long" ? "Exit" : "Cover"} ${below ? "<" : ">"} $${formatPrice(rule.rhs_value as number)}`;
}

/** `$104,120` for price rules, `18.4%` for bounded ones, plain numbers otherwise. */
function ruleValue(value: number | null, unit: RuleProgressItem["unit"]): string {
  if (value === null) return "—";
  if (unit === "price") return `$${formatPrice(value)}`;
  if (unit === "pct") return `${value.toFixed(1)}%`;
  return formatNumber(value);
}

/**
 * Price rules carry a relative distance; bounded ones (drawdown, RSI, ADX) carry a plain
 * difference in points, which is how the backend computes `distance_pct`.
 */
function distanceLabel(item: RuleProgressItem, digits = 2): string | null {
  if (item.distance_pct === null) return null;
  const direction = item.distance_pct >= 0 ? "above" : "below";
  if (item.unit === "price") return `${formatPct(item.distance_pct, { digits })} ${direction}`;
  const sign = item.distance_pct > 0 ? "+" : item.distance_pct < 0 ? "−" : "";
  const points = Math.abs(item.distance_pct).toFixed(1);
  return `${sign}${points} ${item.unit === "pct" ? "pts" : ""} ${direction}`.replace(/\s+/g, " ").trim();
}

function RuleCard({ item }: { item: RuleProgressItem }) {
  const meta = SECTION_META[item.section];
  const distance = distanceLabel(item);
  // Bounded thresholds (e.g. `Drawdown(120) > 30%`) get a fill bar: the operator can see the
  // market walking into the Bear-Short regime long before it arrives.
  const showBar = item.unit === "pct" && item.lhs_value !== null && item.rhs_value !== null && item.rhs_value > 0;
  const fill = showBar ? Math.min(100, Math.max(0, (item.lhs_value! / item.rhs_value!) * 100)) : 0;

  return (
    <li
      className={cn(
        "rounded-lg border px-2.5 py-2",
        item.met ? "border-up/25 bg-up/[0.05]" : "border-line bg-canvas/60",
      )}
    >
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-medium leading-5 text-fg" title={item.label}>
            {item.label}
          </p>
          <p className={cn("mt-0.5 text-[11px] font-semibold uppercase tracking-wide", meta.tone)}>{meta.label}</p>
        </div>
        <span
          className={cn(
            "inline-flex h-5 shrink-0 items-center gap-1 rounded-md border px-1.5 text-[11px] font-semibold",
            item.met ? "border-up/30 bg-up/10 text-up" : "border-line bg-raised text-muted",
          )}
        >
          {item.met ? (
            <>
              MET <Icon name="check" size={10} />
            </>
          ) : (
            "WAITING"
          )}
        </span>
      </div>

      <div className="mt-1.5 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs tabular-nums">
        <span className="font-medium text-fg">{ruleValue(item.lhs_value, item.unit)}</span>
        <span className="text-faint">vs</span>
        <span className="text-muted">{ruleValue(item.rhs_value, item.unit)}</span>
        {distance && <span className={cn("ml-auto", item.met ? "text-up" : "text-muted")}>{distance}</span>}
      </div>

      {showBar && (
        <div className="mt-1.5">
          <div className="h-1.5 overflow-hidden rounded-full bg-raised">
            <div
              className={cn(
                "h-full rounded-full transition-all duration-500 motion-reduce:transition-none",
                item.met ? "bg-up" : "bg-warn",
              )}
              style={{ width: `${fill}%` }}
            />
          </div>
          <p className="mt-1 text-xs tabular-nums text-muted">
            {item.lhs_value!.toFixed(1)}% / {item.rhs_value!.toFixed(1)}%
          </p>
        </div>
      )}
    </li>
  );
}

function RuleGroup({
  title,
  rules,
  accent,
  group,
}: {
  title: string;
  rules: RuleProgressItem[];
  accent: string;
  group: "long" | "short";
}) {
  if (rules.length === 0) return null;
  // Entry/filter rules decide whether a position can open; exit rules decide when it closes. They
  // are reported as two independent readings, never as one fraction.
  const entries = rules.filter((r) => ENTRY_SECTIONS.has(r.section));
  const exits = rules.filter((r) => EXIT_SECTIONS.has(r.section));
  const metEntries = entries.filter((r) => r.met).length;
  const entryReady = entries.length > 0 && metEntries === entries.length;
  const exitTriggered = exits.some((r) => r.met);

  return (
    <div className="min-w-0 flex-1">
      <div className="mb-1.5 flex flex-wrap items-center gap-2">
        <span
          className={cn(
            "inline-flex h-5 items-center rounded-md border px-1.5 text-[11px] font-semibold uppercase tracking-wide",
            accent,
          )}
        >
          {title}
        </span>
        {entries.length > 0 && (
          <span
            className={cn("inline-flex items-center gap-1 text-xs tabular-nums", entryReady ? "font-semibold text-up" : "text-muted")}
          >
            {entryReady ? (
              <>
                Entry Ready <Icon name="check" size={11} />
              </>
            ) : (
              `Entry: ${metEntries}/${entries.length} met`
            )}
          </span>
        )}
      </div>

      {entries.length > 0 && (
        <ul className="space-y-1.5">
          {entries.map((rule, index) => (
            <RuleCard key={`${rule.section}-${index}-${rule.label}`} item={rule} />
          ))}
        </ul>
      )}

      {exits.length > 0 && (
        <div className={cn(entries.length > 0 && "mt-2.5 border-t border-line pt-2.5")}>
          <div className="mb-1.5 flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted">
              {group === "long" ? "Exit Rule" : "Cover Rule"}
            </span>
            <span className={cn("text-xs", exitTriggered ? "font-semibold text-sell" : "text-muted")}>
              {exitTriggered ? "Triggered" : "Waiting"}
            </span>
          </div>
          <ul className="space-y-1.5">
            {exits.map((rule, index) => (
              <RuleCard key={`${rule.section}-${index}-${rule.label}`} item={rule} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

interface Level {
  key: string;
  label: string;
  price: number;
  /** Tailwind text colour for the chip, and the CSS colour used for the rail tick. */
  text: string;
  tick: string;
}

function buildLevels(protection: ProtectionLevels, side: "long" | "short"): Level[] {
  const levels: Level[] = [];
  const push = (key: string, label: string, price: number | null | undefined, text: string, tick: string) => {
    if (price !== null && price !== undefined && Number.isFinite(price) && price > 0) {
      levels.push({ key, label, price, text, tick });
    }
  };
  push("liquidation", "Liquidation", protection.liquidation_price, "text-down", "var(--color-down)");
  push("stop", "Emergency SL", protection.stop_loss_price, "text-down", "var(--color-down)");
  push("entry", "Entry", protection.entry_price, "text-fg", "var(--color-fg)");
  push(
    "watermark",
    side === "long" ? "Peak Watermark" : "Trough Watermark",
    protection.watermark,
    side === "long" ? "text-buy" : "text-short",
    side === "long" ? "var(--color-buy)" : "var(--color-short)",
  );
  push("lock", "Profit-Lock", protection.breakeven_lock_price, "text-sky-400", "#38bdf8");
  push("trigger", "Lock Trigger", protection.breakeven_trigger_price, "text-sky-400", "#38bdf8");
  push("takeProfit", "Take Profit", protection.take_profit_price, "text-up", "var(--color-up)");
  push("trailing", "Trailing Stop", protection.trailing_stop_price, "text-warn", "var(--color-warn)");
  return levels;
}

/** Armed profit-lock distance from entry, as the strategy's `+X%` guarantee. */
function lockGainPct(entry: number | null, lock: number | null, side: "long" | "short"): number | null {
  if (!entry || !lock) return null;
  return side === "long" ? ((lock - entry) / entry) * 100 : ((entry - lock) / entry) * 100;
}

function ProtectionLadder({
  protection,
  side,
  unrealizedPnlUsd,
  unrealizedPnlPct,
}: {
  protection: ProtectionLevels;
  side: "long" | "short";
  unrealizedPnlUsd: number;
  unrealizedPnlPct: number;
}) {
  const levels = buildLevels(protection, side);
  const current = protection.current_price;
  const domain = [...levels.map((l) => l.price), ...(current ? [current] : [])];
  if (domain.length === 0) return null;

  const min = Math.min(...domain);
  const max = Math.max(...domain);
  const span = max - min;
  const position = (price: number) => (span > 0 ? ((price - min) / span) * 100 : 50);

  const armed = protection.breakeven_armed;
  const gain = lockGainPct(protection.entry_price, protection.breakeven_lock_price, side);
  const progress = Math.min(100, Math.max(0, protection.breakeven_progress_pct ?? 0));
  const nativeSynced =
    protection.native_sl_synced_price !== null &&
    protection.effective_stop_price !== null &&
    Math.abs(protection.native_sl_synced_price - protection.effective_stop_price) /
      Math.max(1, Math.abs(protection.effective_stop_price)) <=
      0.001;

  return (
    <div className="mt-3 rounded-lg border border-line bg-canvas/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Icon name="shield" size={13} className="text-brand-soft" />
        <h4 className="text-[11px] font-semibold uppercase tracking-wide text-muted">Protection Price Ladder</h4>
        <Badge tone={side === "long" ? "buy" : "short"}>{side.toUpperCase()}</Badge>
        <span
          className={cn(
            "ml-auto text-[13px] font-semibold tabular-nums",
            unrealizedPnlUsd > 0 ? "text-up" : unrealizedPnlUsd < 0 ? "text-down" : "text-muted",
          )}
        >
          {formatSignedUsd(unrealizedPnlUsd)}
          <span className="ml-1 text-xs font-normal text-muted">
            ({formatPct(unrealizedPnlPct, { digits: 2 })})
          </span>
        </span>
      </div>

      {/* The rail: danger on the losing side, profit on the winning side. */}
      <div className="relative mt-6 mb-1 h-2">
        <div
          className="absolute inset-0 rounded-full"
          style={{
            background:
              side === "long"
                ? "linear-gradient(90deg, color-mix(in oklab, var(--color-down) 55%, transparent), var(--color-line-strong) 45%, color-mix(in oklab, var(--color-up) 55%, transparent))"
                : "linear-gradient(90deg, color-mix(in oklab, var(--color-up) 55%, transparent), var(--color-line-strong) 55%, color-mix(in oklab, var(--color-down) 55%, transparent))",
          }}
        />
        {levels.map((level) => (
          <span
            key={level.key}
            title={`${level.label}: $${formatPrice(level.price)}`}
            className="absolute top-[-3px] h-[14px] w-[2px] -translate-x-1/2 rounded-full"
            style={{ left: `${position(level.price)}%`, backgroundColor: level.tick }}
          />
        ))}
        {current !== null && (
          <span
            className="absolute top-[-11px] -translate-x-1/2 whitespace-nowrap"
            style={{ left: `${position(current)}%` }}
          >
            <span className="block rounded border border-fg/30 bg-raised px-1 text-[11px] font-semibold tabular-nums text-fg shadow-sm shadow-black/50">
              ${formatPrice(current)}
            </span>
          </span>
        )}
      </div>

      <div className="mt-3 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
        {levels.map((level) => (
          <div key={level.key} className="rounded-md border border-line bg-panel px-2 py-1.5">
            <p className="text-[11px] font-medium uppercase tracking-wide text-muted">{level.label}</p>
            <p className={cn("text-[13px] font-semibold tabular-nums", level.text)}>${formatPrice(level.price)}</p>
          </div>
        ))}
      </div>

      {/* Profit-Lock: the single most reassuring thing on this card once it arms. */}
      {(protection.breakeven_trigger_price !== null || armed) && (
        <div
          className={cn(
            "mt-2.5 rounded-lg border px-2.5 py-2",
            armed ? "border-sky-400/45 bg-sky-400/[0.08] shadow-[0_0_18px_-6px_rgba(56,189,248,0.6)]" : "border-line bg-panel",
          )}
        >
          {armed ? (
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex h-5 items-center gap-1 rounded-md border border-sky-400/50 bg-sky-400/15 px-1.5 text-[11px] font-bold uppercase tracking-wide text-sky-300">
                <Icon name="lock" size={10} />
                Profit Lock Armed
              </span>
              <span className="text-[13px] font-semibold tabular-nums text-sky-200">
                @ ${formatPrice(protection.breakeven_lock_price ?? 0)}
                {gain !== null && <span className="ml-1 text-xs">({formatPct(gain, { digits: 1 })})</span>}
              </span>
              <span
                className={cn(
                  "ml-auto inline-flex h-5 items-center gap-1 rounded-md border px-1.5 text-[11px] font-medium",
                  nativeSynced ? "border-up/30 bg-up/10 text-up" : "border-warn/30 bg-warn/10 text-warn",
                )}
                title={
                  nativeSynced
                    ? `Native Hyperliquid stop resting at $${formatPrice(protection.native_sl_synced_price ?? 0)}`
                    : "No native exchange stop: the bot enforces this level on its 15s poll cycle"
                }
              >
                {nativeSynced ? (
                  <>
                    Native SL Synced <Icon name="check" size={10} />
                  </>
                ) : (
                  "15s Bot Guard"
                )}
              </span>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-baseline gap-2 text-xs">
                <span className="font-medium text-muted">Profit-Lock arming</span>
                <span className="tabular-nums text-muted">
                  Trigger @ ${formatPrice(protection.breakeven_trigger_price ?? 0)}
                </span>
                <span className="ml-auto font-semibold tabular-nums text-sky-300">{progress.toFixed(0)}% progress</span>
              </div>
              <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-raised">
                <div
                  className="h-full rounded-full bg-sky-400 transition-all duration-700"
                  style={{ width: `${progress}%` }}
                />
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function StrategyProgressPanel({ progress }: { progress: StrategyProgress }) {
  const sorted = [...progress.rules].sort((a, b) => GROUP_ORDER[a.section] - GROUP_ORDER[b.section]);
  const longRules = sorted.filter((r) => SECTION_META[r.section]?.group === "long");
  const shortRules = sorted.filter((r) => SECTION_META[r.section]?.group === "short");
  const cooldownTotal = progress.cooldown_total_candles || 0;
  const cooldownLeft = progress.cooldown_remaining_candles || 0;

  return (
    <div className="mt-3 rounded-lg border border-line bg-canvas/40 p-3">
      <div className="mb-2.5 flex flex-wrap items-center gap-2">
        <Icon name="sparkle" size={13} className="text-brand-soft" />
        <h4 className="text-[11px] font-semibold uppercase tracking-wide text-muted">Live Rule Progress</h4>
        {progress.btc_price !== null && (
          <span className="text-xs tabular-nums text-muted">
            BTC <span className="font-semibold text-fg">${formatPrice(progress.btc_price)}</span>
          </span>
        )}
        {progress.position_side === null && (
          <Badge tone="neutral" className="ml-auto">
            Flat — waiting for entry
          </Badge>
        )}
      </div>

      {progress.rules.length === 0 ? (
        <p className="py-2 text-xs text-muted">
          No rule progress yet — the bot needs one closed candle of history to evaluate its rules.
        </p>
      ) : (
        <div className="flex flex-col gap-3 lg:flex-row">
          <RuleGroup title="Long Side" group="long" rules={longRules} accent="border-buy/30 bg-buy/10 text-buy" />
          <RuleGroup
            title="Short Side"
            group="short"
            rules={shortRules}
            accent="border-short/30 bg-short/10 text-short"
          />
        </div>
      )}

      {cooldownLeft > 0 && (
        <div className="mt-2.5 rounded-lg border border-warn/30 bg-warn/[0.07] px-2.5 py-2">
          <div className="flex flex-wrap items-baseline gap-2 text-xs">
            <Icon name="clock" size={12} className="text-warn" />
            <span className="font-medium text-warn">
              Cooldown active: {cooldownLeft} / {cooldownTotal || cooldownLeft} candles remaining
            </span>
            <span className="text-faint">— entries pause to prevent whipsaws</span>
          </div>
          <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-raised">
            <div
              className="h-full rounded-full bg-warn transition-all duration-500"
              style={{
                width: `${cooldownTotal > 0 ? ((cooldownTotal - cooldownLeft) / cooldownTotal) * 100 : 0}%`,
              }}
            />
          </div>
        </div>
      )}

      {progress.position_side !== null && (
        <ProtectionLadder
          protection={progress.protection}
          side={progress.position_side}
          unrealizedPnlUsd={progress.unrealized_pnl_usd}
          unrealizedPnlPct={progress.unrealized_pnl_pct}
        />
      )}
    </div>
  );
}
