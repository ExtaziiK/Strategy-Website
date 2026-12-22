"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { COINS } from "@/lib/coins";
import { cn, formatPrice } from "@/lib/format";
import { useLiveMids } from "@/lib/hyperliquid-ws";
import { Icon, LogoMark } from "./ui/icons";

export default function Navbar() {
  const pathname = usePathname();
  const { mids, status } = useLiveMids(true, 1_500);
  const links = [
    { href: "/", label: "Strategies", active: pathname === "/" || /^\/strategy\/[^/]+\/(results|edit)/.test(pathname) },
    { href: "/strategy/new", label: "New strategy", active: pathname.startsWith("/strategy/new"), icon: "plus" as const },
    { href: "/bots", label: "Bots", active: pathname.startsWith("/bots"), icon: "bot" as const },
  ];

  return (
    <header className="sticky top-0 z-40 border-b border-line/90 bg-canvas/80 backdrop-blur-md">
      <div className="mx-auto flex h-14 max-w-[1680px] items-center gap-3 px-4 sm:gap-5 sm:px-6">
        <Link
          href="/"
          className="flex shrink-0 items-center gap-2.5 rounded-lg focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand"
        >
          <LogoMark />
          <div className="hidden items-baseline gap-1.5 min-[420px]:flex">
            <span className="text-[15px] font-semibold tracking-tight text-fg">HyperBacktest</span>
            <span className="hidden rounded border border-brand/25 bg-brand/[0.08] px-1.5 py-px font-mono text-[9px] font-semibold uppercase tracking-widest text-brand-soft sm:inline">
              Lab
            </span>
          </div>
        </Link>

        <nav aria-label="Main" className="flex items-center gap-1 text-sm">
          {links.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              aria-current={link.active ? "page" : undefined}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[13px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand sm:px-3",
                link.active
                  ? "border-brand/25 bg-brand/[0.09] text-brand-soft"
                  : "border-transparent text-muted hover:bg-raised/70 hover:text-fg",
              )}
            >
              {link.icon && <Icon name={link.icon} size={13} />}
              {link.label}
            </Link>
          ))}
        </nav>

        {/* Live Hyperliquid multi-coin ribbon (1 shared WS, 0 VPS load) */}
        <div className="ml-auto hidden items-center gap-3 xl:flex">
          <div className="flex items-center gap-3 rounded-lg border border-line bg-panel/80 px-3 py-1 font-mono text-[11px] tabular-nums">
            <span
              className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted"
              title="Live Hyperliquid mark prices"
            >
              <span
                aria-hidden="true"
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  status === "live" ? "animate-pulse bg-brand motion-reduce:animate-none" : "bg-faint",
                )}
              />
              HL
            </span>
            {COINS.map((c) => {
              const px = mids[c.symbol];
              return (
                <span key={c.symbol} className="inline-flex items-center gap-1 text-muted">
                  <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
                  <span className="text-faint">{c.symbol}</span>
                  <span className="font-medium text-fg">{px ? `$${formatPrice(px)}` : "—"}</span>
                </span>
              );
            })}
          </div>
        </div>

        <p className="ml-auto hidden items-center gap-2 font-mono text-[11px] text-faint md:flex xl:hidden">
          <span
            className={cn(
              "h-1.5 w-1.5 rounded-full",
              status === "live" ? "animate-pulse bg-brand motion-reduce:animate-none" : "bg-up",
            )}
          />
          6 Markets · Hyperliquid
        </p>
      </div>
    </header>
  );
}
