"use client";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, Spinner } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { COINS, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatDateUTC } from "@/lib/format";
import type { LiveNewsResponse, NewsEventRecord } from "@/lib/types";

type CoinChoice = "ALL" | CoinSymbol;

const REGIME_META: Record<
  LiveNewsResponse["regime"],
  { label: string; tone: "up" | "down" | "warn" | "neutral" }
> = {
  euphoria: { label: "Euphoria", tone: "up" },
  bullish: { label: "Bullish", tone: "up" },
  neutral: { label: "Neutral", tone: "neutral" },
  bearish: { label: "Bearish", tone: "warn" },
  panic: { label: "Panic", tone: "down" },
};

const CATEGORY_LABELS: Record<string, string> = {
  etf_institutional: "ETF / Inst.",
  hack_exploit: "Hack / Exploit",
  regulation_sec: "Regulation",
  macro_fed: "Macro / Fed",
  exchange_insolvency: "Insolvency",
  upgrade_launch: "Upgrade",
  whale_flow: "Whales",
  general: "Market",
};

function fmtSigned(value: number): string {
  const n = Math.round(value);
  return `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n)}`;
}

function scoreTone(score: number): "up" | "down" | "neutral" {
  if (score >= 15) return "up";
  if (score <= -15) return "down";
  return "neutral";
}

function impactTone(impact: NewsEventRecord["impact"]): "down" | "warn" | "neutral" {
  if (impact === "critical") return "down";
  if (impact === "high") return "warn";
  return "neutral";
}

export function LiveNewsPulse({
  initialCoin = "ALL",
  compact = false,
}: {
  initialCoin?: CoinChoice;
  compact?: boolean;
}) {
  const [coin, setCoin] = useState<CoinChoice>(initialCoin);
  const [data, setData] = useState<LiveNewsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectCoin = (next: CoinChoice) => {
    if (next === coin) return;
    setCoin(next);
    setLoading(true);
    setError(null);
  };

  const refresh = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const res = await api.getLiveNews(coin, compact ? 15 : 30);
      setData(res);
    } catch (err) {
      setError(errorMessage(err, "Could not load live crypto news."));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [coin, compact]);

  useEffect(() => {
    const controller = new AbortController();
    api
      .getLiveNews(coin, compact ? 15 : 30, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setData(res);
          setError(null);
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(errorMessage(err, "Could not load live crypto news."));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [coin, compact]);

  const regime = data ? REGIME_META[data.regime] : null;
  // Map -100..+100 onto 0..100% for the horizontal sentiment gauge needle.
  const needlePct = data ? Math.max(0, Math.min(100, (data.sentiment_24h + 100) / 2)) : 50;

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
              <Icon name="news" size={15} className="text-brand-soft" />
              Live Crypto News Pulse
            </h2>
            <p className="mt-0.5 text-xs text-muted">
              Real-time scored headlines from CoinTelegraph, Decrypt, The Block, U.Today, BeInCrypto &amp; Google News
            </p>
          </div>
          <div className="flex items-center gap-2">
            {data && (
              <span className="hidden font-mono text-[11px] text-faint sm:inline">
                Updated {formatDateUTC(data.updated_at, true)}
              </span>
            )}
            <Button
              size="xs"
              variant="secondary"
              icon="refresh"
              loading={refreshing}
              onClick={() => void refresh()}
            >
              Refresh
            </Button>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter news by coin">
          <button
            type="button"
            onClick={() => selectCoin("ALL")}
            className={cn(
              "h-7 cursor-pointer rounded-md border px-2.5 font-mono text-xs transition-colors",
              coin === "ALL"
                ? "border-brand/50 bg-brand/[0.12] font-semibold text-brand-soft"
                : "border-line bg-canvas/60 text-muted hover:text-fg",
            )}
          >
            All Crypto
          </button>
          {COINS.map((c) => (
            <button
              key={c.symbol}
              type="button"
              onClick={() => selectCoin(c.symbol)}
              className={cn(
                "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 font-mono text-xs transition-colors",
                coin === c.symbol
                  ? "border-brand/50 bg-brand/[0.12] font-semibold text-brand-soft"
                  : "border-line bg-canvas/60 text-muted hover:text-fg",
              )}
            >
              <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
              {c.symbol}
            </button>
          ))}
        </div>

        {error && (
          <div className="mt-3">
            <Alert tone="error" title="News feed unavailable">
              {error}
            </Alert>
          </div>
        )}

        {loading && !data ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-muted">
            <Spinner size={14} /> Fetching live headlines…
          </div>
        ) : data ? (
          <div className="mt-4 grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg border border-line bg-canvas/50 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-faint">
                  24h Sentiment
                </span>
                {regime && <Badge tone={regime.tone}>{regime.label}</Badge>}
              </div>
              <p
                className={cn(
                  "mt-1 font-mono text-2xl font-semibold tabular-nums",
                  data.sentiment_24h >= 15
                    ? "text-up"
                    : data.sentiment_24h <= -15
                      ? "text-down"
                      : "text-fg",
                )}
              >
                {fmtSigned(data.sentiment_24h)}
                <span className="ml-1 text-xs font-normal text-faint">/ 100</span>
              </p>
              <div className="relative mt-2 h-1.5 overflow-hidden rounded-full bg-gradient-to-r from-down/60 via-line-strong to-up/60">
                <span
                  className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-canvas bg-fg shadow"
                  style={{ left: `${needlePct}%` }}
                />
              </div>
            </div>

            <div className="rounded-lg border border-line bg-canvas/50 p-3">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-faint">
                Peak News Shock (24h)
              </span>
              <p
                className={cn(
                  "mt-1 font-mono text-2xl font-semibold tabular-nums",
                  data.shock_24h >= 40
                    ? "text-up"
                    : data.shock_24h <= -40
                      ? "text-down"
                      : "text-muted",
                )}
              >
                {data.shock_24h === 0 ? "Calm" : fmtSigned(data.shock_24h)}
              </p>
              <p className="mt-1.5 text-[11px] text-faint">
                Strongest high/critical catalyst driving emergency-exit rules
              </p>
            </div>

            <div className="rounded-lg border border-line bg-canvas/50 p-3">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-faint">
                Headline Flow (24h)
              </span>
              <div className="mt-1 flex items-baseline gap-2">
                <p className="font-mono text-2xl font-semibold tabular-nums text-fg">{data.headline_count_24h}</p>
                <span className="font-mono text-xs text-muted">{data.volume_24h.toFixed(1)}× baseline</span>
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                <Badge tone="up">{data.bullish_count} bull</Badge>
                <Badge tone="down">{data.bearish_count} bear</Badge>
                <Badge tone="neutral">{data.neutral_count} neutral</Badge>
              </div>
            </div>
          </div>
        ) : null}
      </Card>

      {data && (
        <Card>
          <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">
              Latest Scored Headlines ({data.headlines.length})
            </h3>
            <span className="text-[11px] text-faint">
              Used live by News Reactor guardrails &amp; news_* indicators
            </span>
          </div>
          {data.headlines.length === 0 ? (
            <p className="px-4 py-8 text-center text-xs text-faint">
              No recent headlines matched this filter. Try switching to All Crypto or refreshing.
            </p>
          ) : (
            <div className={cn("divide-y divide-line/60", compact && "max-h-80 overflow-y-auto")}>
              {data.headlines.map((item) => (
                <div key={item.id} className="flex flex-wrap items-start gap-x-3 gap-y-1.5 px-4 py-2.5 text-xs">
                  <div className="flex shrink-0 items-center gap-1.5 pt-0.5 tabular-nums">
                    <Badge tone={scoreTone(item.sentiment)}>{fmtSigned(item.sentiment)}</Badge>
                    <Badge tone={impactTone(item.impact)}>{item.impact}</Badge>
                  </div>
                  <div className="min-w-0 flex-1">
                    {item.url ? (
                      <a
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 font-medium text-fg hover:text-brand-soft"
                      >
                        <span>{item.title}</span>
                        <Icon name="external" size={11} className="shrink-0 text-faint" />
                      </a>
                    ) : (
                      <p className="font-medium text-fg">{item.title}</p>
                    )}
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-faint">
                      <span className="tabular-nums">{formatDateUTC(item.timestamp, true)}</span>
                      <span>·</span>
                      <span>{item.source}</span>
                      <span>·</span>
                      <span>{CATEGORY_LABELS[item.category] ?? item.category}</span>
                      {item.coins.length > 0 && (
                        <>
                          <span>·</span>
                          <span className="font-mono text-[10px] text-muted">{item.coins.join(", ")}</span>
                        </>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
