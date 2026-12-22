import type { ReactNode } from "react";
import { coinMeta } from "@/lib/coins";
import { cn } from "@/lib/format";
import { Icon } from "./icons";

export function Spinner({ size = 16, className }: { size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      className={cn("animate-spin", className)}
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeOpacity=".25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-md bg-raised", className)} />;
}

type Tone = "neutral" | "brand" | "up" | "down" | "warn" | "buy" | "sell" | "short";

const BADGE_TONES: Record<Tone, string> = {
  neutral: "border-line bg-raised/85 text-muted",
  brand: "border-brand/30 bg-brand/[0.09] text-brand-soft",
  up: "border-up/25 bg-up/[0.09] text-up",
  down: "border-down/30 bg-down/[0.09] text-down",
  warn: "border-warn/30 bg-warn/[0.09] text-warn",
  buy: "border-buy/30 bg-buy/[0.09] text-buy",
  sell: "border-sell/30 bg-sell/[0.09] text-sell",
  short: "border-short/30 bg-short/[0.09] text-short",
};

export function Badge({ tone = "neutral", children, className, title }: { tone?: Tone; children: ReactNode; className?: string; title?: string }) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-md border px-1.5 text-[11px] font-medium",
        BADGE_TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/** Crisp asset ticker badge with a subtle colour dot, shared across cards, headers and forms. */
export function CoinBadge({ coin, showPair = false, className }: { coin?: string | null; showPair?: boolean; className?: string }) {
  const meta = coinMeta(coin);
  return (
    <span
      title={`${meta.name} (${meta.pair} · ${meta.sourceLabel})`}
      className={cn(
        "inline-flex h-5 items-center gap-1.5 whitespace-nowrap rounded-md border border-line-strong/80 bg-raised px-1.5 font-mono text-[11px] font-semibold tracking-tight text-fg",
        className,
      )}
    >
      <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full" style={{ backgroundColor: meta.color }} />
      {showPair ? meta.pair : meta.symbol}
    </span>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cn("panel-highlight rounded-xl border border-line bg-panel", className)}>{children}</section>;
}

export function CardHeader({ title, meta, actions }: { title: ReactNode; meta?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex min-h-12 flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-4 py-2.5">
      <h2 className="text-sm font-semibold tracking-tight text-fg">{title}</h2>
      {meta && <div className="text-xs text-faint">{meta}</div>}
      {actions && <div className="ml-auto flex items-center gap-1.5">{actions}</div>}
    </div>
  );
}

export function Alert({
  tone = "error",
  title,
  children,
  action,
  className,
}: {
  tone?: "error" | "warn" | "info";
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  const styles = {
    error: "border-down/30 bg-down/[0.07] text-down",
    warn: "border-warn/30 bg-warn/[0.07] text-warn",
    info: "border-brand/30 bg-brand/[0.07] text-brand-soft",
  }[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cn("flex items-start gap-3 rounded-xl border px-4 py-3 text-sm", styles, className)}>
      <Icon name={tone === "info" ? "info" : "alert"} size={16} className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1">
        {title && <p className="font-medium">{title}</p>}
        {children && <div className={cn("text-fg/80", Boolean(title) && "mt-0.5")}>{children}</div>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return (
    <kbd className="rounded border border-brand-ink/20 bg-brand-ink/10 px-1 font-mono text-[10px] font-semibold leading-4 text-brand-ink/80">
      {children}
    </kbd>
  );
}
