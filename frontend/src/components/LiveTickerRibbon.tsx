"use client";
/**
 * Live Hyperliquid mark prices for the navbar.
 *
 * It owns its own `useLiveMids` subscription, so the ~1.5 s price ticks re-render only this ribbon,
 * never the Navbar or the UserMenu beside it. `memo` also keeps navbar re-renders (route changes)
 * from re-rendering the ribbon. The ribbon is only shown from the `xl` breakpoint, and it only
 * subscribes there too, so phones and tablets never open the socket for prices they cannot see.
 */
import { memo } from "react";
import { COINS } from "@/lib/coins";
import { cn, formatPrice } from "@/lib/format";
import { useLiveMids, type WsStatus } from "@/lib/hyperliquid-ws";
import { useMediaQuery } from "@/lib/use-media-query";

const XL_QUERY = "(min-width: 80rem)";

const STATUS: Record<WsStatus, { label: string; dot: string }> = {
  live: { label: "Live", dot: "bg-up" },
  connecting: { label: "Connecting", dot: "bg-warn" },
  reconnecting: { label: "Reconnecting", dot: "bg-warn" },
  offline: { label: "Offline", dot: "bg-faint" },
  idle: { label: "Paused", dot: "bg-faint" },
};

export const LiveTickerRibbon = memo(function LiveTickerRibbon() {
  const visible = useMediaQuery(XL_QUERY);
  const { mids, status } = useLiveMids(visible, 1_500);
  const state = STATUS[status];

  return (
    <div
      role="group"
      aria-label="Hyperliquid mark prices"
      className="hidden items-center gap-4 border-r border-line pr-4 text-xs leading-5 xl:flex"
    >
      <span className="flex items-center gap-1.5 text-faint" title={`Hyperliquid mark prices: ${state.label.toLowerCase()}`}>
        <span aria-hidden="true" className={cn("h-1.5 w-1.5 rounded-full", state.dot)} />
        Hyperliquid
        <span className="sr-only">, {state.label}</span>
      </span>
      {COINS.map((c) => {
        const px = mids[c.symbol];
        return (
          <span key={c.symbol} className="inline-flex items-baseline gap-1.5 font-mono tabular-nums">
            <span className="text-faint">{c.symbol}</span>
            <span className="text-fg">{px ? formatPrice(px) : "—"}</span>
          </span>
        );
      })}
    </div>
  );
});
