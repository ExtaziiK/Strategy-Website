"use client";
import { useState } from "react";
import { Icon } from "@/components/ui/icons";
import { Badge, Card } from "@/components/ui/misc";
import { cn, formatDateUTC } from "@/lib/format";
import type { NewsEventRecord } from "@/lib/types";

const CATEGORY_LABELS: Record<string, string> = {
  etf_institutional: "ETF / Institutional",
  hack_exploit: "Hack / Exploit",
  regulation_sec: "Regulation",
  macro_fed: "Macro / Fed",
  exchange_insolvency: "Insolvency",
  upgrade_launch: "Upgrade / Launch",
  whale_flow: "Whale / Flows",
  general: "Market",
};

function impactTone(impact: NewsEventRecord["impact"]): "down" | "warn" | "neutral" {
  if (impact === "critical") return "down";
  if (impact === "high") return "warn";
  return "neutral";
}

function sentimentTone(score: number): "up" | "down" | "neutral" {
  if (score >= 15) return "up";
  if (score <= -15) return "down";
  return "neutral";
}

function formatScore(score: number): string {
  const rounded = Math.round(score);
  return `${rounded > 0 ? "+" : rounded < 0 ? "−" : ""}${Math.abs(rounded)}`;
}

export function NewsEventsPanel({ events }: { events: NewsEventRecord[] }) {
  const [open, setOpen] = useState(true);
  const [showAll, setShowAll] = useState(false);

  if (!events.length) return null;

  const bullish = events.filter((e) => e.sentiment >= 15).length;
  const bearish = events.filter((e) => e.sentiment <= -15).length;
  const visible = showAll ? events : events.slice(0, 10);

  return (
    <Card>
      <div className="flex min-h-11 flex-wrap items-center gap-2 px-4 py-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="inline-flex cursor-pointer items-center gap-2 rounded text-sm font-semibold text-fg focus-visible:outline-2 focus-visible:outline-brand"
        >
          <Icon
            name="chevronRight"
            size={14}
            className={cn("text-muted transition-transform motion-reduce:transition-none", open && "rotate-90")}
          />
          <Icon name="news" size={14} className="text-brand-soft" />
          News events in window
          <span className="font-mono text-xs font-normal tabular-nums text-faint">{events.length}</span>
        </button>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          {bullish > 0 && <Badge tone="up">{bullish} bullish</Badge>}
          {bearish > 0 && <Badge tone="down">{bearish} bearish</Badge>}
        </div>
      </div>

      {open && (
        <div className="border-t border-line">
          <div className="divide-y divide-line">
            {visible.map((ev) => (
              <div key={ev.id} className="flex flex-wrap items-start gap-x-3 gap-y-1.5 px-4 py-2.5 text-xs">
                <div className="flex shrink-0 items-center gap-1.5 pt-0.5 tabular-nums">
                  <Badge tone={sentimentTone(ev.sentiment)}>{formatScore(ev.sentiment)}</Badge>
                  <Badge tone={impactTone(ev.impact)}>{ev.impact}</Badge>
                </div>
                <div className="min-w-0 flex-1">
                  {ev.url ? (
                    <a
                      href={ev.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-fg hover:text-brand-soft"
                    >
                      <span>{ev.title}</span>
                      <Icon name="external" size={11} className="shrink-0 text-faint" />
                    </a>
                  ) : (
                    <p className="font-medium text-fg">{ev.title}</p>
                  )}
                  <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-faint">
                    <span className="tabular-nums">{formatDateUTC(ev.timestamp, true)}</span>
                    <span>·</span>
                    <span>{ev.source}</span>
                    <span>·</span>
                    <span>{CATEGORY_LABELS[ev.category] ?? ev.category}</span>
                    {ev.coins.length > 0 && (
                      <>
                        <span>·</span>
                        <span className="font-mono text-[10px] text-muted">{ev.coins.join(", ")}</span>
                      </>
                    )}
                  </div>
                </div>
              </div>
            ))}
          </div>
          {events.length > 10 && (
            <div className="border-t border-line px-4 py-2 text-center">
              <button
                type="button"
                onClick={() => setShowAll((v) => !v)}
                className="cursor-pointer rounded text-xs font-medium text-brand-soft underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-brand"
              >
                {showAll ? "Show fewer events" : `Show all ${events.length} news events`}
              </button>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
