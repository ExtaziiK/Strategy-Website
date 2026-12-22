"use client";
/**
 * Shared singleton Hyperliquid public WebSocket client (`wss://api.hyperliquid.xyz/ws`).
 *
 * One connection serves the whole app:
 * - `allMids` feeds real-time mark prices for all 6 supported coins (BTC, ETH, SOL, DOGE, HYPE, XMR)
 *   into the Navbar ticker, BotsPage portfolio header, and every BotCard — with 0% extra VPS load.
 * - `candle` feeds live forming candlesticks into any expanded BotLiveChart.
 *
 * Reference-counted subscriptions automatically unsubscribe and close the socket when idle,
 * reconnect with exponential backoff on drops, and keep the connection alive with periodic pings.
 */
import { useEffect, useState } from "react";
import { COINS, type CoinSymbol } from "./coins";

const HL_WS_URL = "wss://api.hyperliquid.xyz/ws";
const PING_INTERVAL_MS = 45_000;
const BASE_RECONNECT_MS = 1_000;
const MAX_RECONNECT_MS = 15_000;

/** Intervals Hyperliquid's `candle` WS channel serves natively. */
export const HL_WS_NATIVE_INTERVALS = new Set(["1m", "5m", "15m", "30m", "1h", "2h", "4h", "8h", "12h", "1d", "1w"]);

export type WsStatus = "idle" | "connecting" | "live" | "reconnecting" | "offline";

export interface LiveCandleTick {
  coin: CoinSymbol;
  interval: string;
  /** Bar open timestamp in unix seconds (matches lightweight-charts UTCTimestamp). */
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export type LiveMidsMap = Partial<Record<CoinSymbol, number>>;

type MidsListener = (mids: LiveMidsMap) => void;
type CandleListener = (tick: LiveCandleTick) => void;
type StatusListener = (status: WsStatus) => void;

const WATCHED_SET = new Set<string>(COINS.map((c) => c.symbol));

class HyperliquidWsHub {
  private ws: WebSocket | null = null;
  private status: WsStatus = "idle";
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private reconnectAttempt = 0;

  private mids: LiveMidsMap = {};
  private midsListeners = new Set<MidsListener>();
  private statusListeners = new Set<StatusListener>();
  /** Keyed by `${coin}:${interval}` */
  private candleListeners = new Map<string, Set<CandleListener>>();

  private get hasSubscribers(): boolean {
    return this.midsListeners.size > 0 || this.candleListeners.size > 0;
  }

  getStatus(): WsStatus {
    return this.status;
  }

  getMidsSnapshot(): LiveMidsMap {
    return this.mids;
  }

  private setStatus(next: WsStatus) {
    if (this.status === next) return;
    this.status = next;
    this.statusListeners.forEach((fn) => fn(next));
  }

  private sendJson(payload: unknown) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify(payload));
      } catch {
        // Reconnect handles broken sockets.
      }
    }
  }

  private ensureConnected() {
    if (typeof window === "undefined" || !this.hasSubscribers) return;
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.setStatus(this.reconnectAttempt > 0 ? "reconnecting" : "connecting");
    try {
      const ws = new WebSocket(HL_WS_URL);
      this.ws = ws;

      ws.onopen = () => {
        if (this.ws !== ws) return;
        this.reconnectAttempt = 0;
        this.setStatus("live");
        this.resubscribeAll();
        this.startPing();
      };

      ws.onmessage = (event) => {
        if (this.ws !== ws) return;
        this.handleMessage(event.data);
      };

      ws.onerror = () => {
        // onclose always follows and schedules backoff reconnect.
      };

      ws.onclose = () => {
        if (this.ws !== ws) return;
        this.ws = null;
        this.stopPing();
        if (!this.hasSubscribers) {
          this.setStatus("idle");
          return;
        }
        this.scheduleReconnect();
      };
    } catch {
      this.scheduleReconnect();
    }
  }

  private startPing() {
    this.stopPing();
    this.pingTimer = setInterval(() => {
      this.sendJson({ method: "ping" });
    }, PING_INTERVAL_MS);
  }

  private stopPing() {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect() {
    if (this.reconnectTimer || !this.hasSubscribers) return;
    const delay = Math.min(MAX_RECONNECT_MS, BASE_RECONNECT_MS * 2 ** Math.min(this.reconnectAttempt, 4));
    this.reconnectAttempt += 1;
    this.setStatus("reconnecting");
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.ensureConnected();
    }, delay);
  }

  private closeIfIdle() {
    if (this.hasSubscribers) return;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.stopPing();
    if (this.ws) {
      const socket = this.ws;
      this.ws = null;
      try {
        socket.close();
      } catch {
        // ignore
      }
    }
    this.reconnectAttempt = 0;
    this.setStatus("idle");
  }

  private resubscribeAll() {
    if (this.midsListeners.size > 0) {
      this.sendJson({ method: "subscribe", subscription: { type: "allMids" } });
    }
    for (const key of this.candleListeners.keys()) {
      const [coin, interval] = key.split(":");
      this.sendJson({ method: "subscribe", subscription: { type: "candle", coin, interval } });
    }
  }

  private handleMessage(raw: unknown) {
    if (typeof raw !== "string") return;
    let msg: { channel?: string; data?: unknown };
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    if (msg.channel === "allMids" && msg.data && typeof msg.data === "object") {
      const midsObj = (msg.data as { mids?: Record<string, string> }).mids;
      if (!midsObj) return;
      let changed = false;
      const next: LiveMidsMap = { ...this.mids };
      for (const symbol of WATCHED_SET) {
        const rawVal = midsObj[symbol];
        if (rawVal === undefined) continue;
        const num = Number(rawVal);
        if (Number.isFinite(num) && num > 0 && next[symbol as CoinSymbol] !== num) {
          next[symbol as CoinSymbol] = num;
          changed = true;
        }
      }
      if (changed) {
        this.mids = next;
        this.midsListeners.forEach((fn) => fn(this.mids));
      }
      return;
    }
    if (msg.channel === "candle" && msg.data && typeof msg.data === "object") {
      const d = msg.data as { s?: string; i?: string; t?: number; o?: string; h?: string; l?: string; c?: string; v?: string };
      if (!d.s || !d.i || typeof d.t !== "number") return;
      const key = `${d.s}:${d.i}`;
      const listeners = this.candleListeners.get(key);
      if (!listeners || listeners.size === 0) return;
      const tick: LiveCandleTick = {
        coin: d.s as CoinSymbol,
        interval: d.i,
        time: Math.floor(d.t / 1000),
        open: Number(d.o),
        high: Number(d.h),
        low: Number(d.l),
        close: Number(d.c),
        volume: Number(d.v ?? 0),
      };
      if (!Number.isFinite(tick.close) || tick.close <= 0) return;
      listeners.forEach((fn) => fn(tick));
    }
  }

  subscribeStatus(listener: StatusListener): () => void {
    this.statusListeners.add(listener);
    listener(this.status);
    return () => {
      this.statusListeners.delete(listener);
    };
  }

  subscribeMids(listener: MidsListener): () => void {
    const first = this.midsListeners.size === 0;
    this.midsListeners.add(listener);
    if (Object.keys(this.mids).length > 0) listener(this.mids);
    if (first) {
      this.ensureConnected();
      this.sendJson({ method: "subscribe", subscription: { type: "allMids" } });
    }
    return () => {
      this.midsListeners.delete(listener);
      if (this.midsListeners.size === 0) {
        this.sendJson({ method: "unsubscribe", subscription: { type: "allMids" } });
        this.closeIfIdle();
      }
    };
  }

  subscribeCandle(coin: CoinSymbol, interval: string, listener: CandleListener): () => void {
    const normInterval = interval.trim().toLowerCase();
    const key = `${coin}:${normInterval}`;
    let set = this.candleListeners.get(key);
    const first = !set;
    if (!set) {
      set = new Set();
      this.candleListeners.set(key, set);
    }
    set.add(listener);
    if (first) {
      this.ensureConnected();
      this.sendJson({ method: "subscribe", subscription: { type: "candle", coin, interval: normInterval } });
    }
    return () => {
      const current = this.candleListeners.get(key);
      if (!current) return;
      current.delete(listener);
      if (current.size === 0) {
        this.candleListeners.delete(key);
        this.sendJson({ method: "unsubscribe", subscription: { type: "candle", coin, interval: normInterval } });
        this.closeIfIdle();
      }
    };
  }
}

export const hlWs = new HyperliquidWsHub();

/**
 * Throttled React hook for live Hyperliquid mark prices across all 6 coins.
 * Updates at most once per `throttleMs` (default 1000ms) and pauses while the tab is hidden.
 */
export function useLiveMids(enabled = true, throttleMs = 1_000): { mids: LiveMidsMap; status: WsStatus } {
  const [mids, setMids] = useState<LiveMidsMap>(() => (enabled ? hlWs.getMidsSnapshot() : {}));
  const [status, setStatus] = useState<WsStatus>(() => (enabled ? hlWs.getStatus() : "idle"));

  useEffect(() => {
    if (!enabled) return;
    let pending: LiveMidsMap | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastEmit = 0;

    const flush = () => {
      timer = null;
      if (!pending || document.hidden) return;
      lastEmit = Date.now();
      const snapshot = pending;
      pending = null;
      setMids(snapshot);
    };

    const unsubMids = hlWs.subscribeMids((next) => {
      pending = next;
      if (document.hidden) return;
      const elapsed = Date.now() - lastEmit;
      if (elapsed >= throttleMs) {
        flush();
      } else if (!timer) {
        timer = setTimeout(flush, throttleMs - elapsed);
      }
    });
    const unsubStatus = hlWs.subscribeStatus(setStatus);
    const onVisibility = () => {
      if (!document.hidden && pending) flush();
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      unsubMids();
      unsubStatus();
      document.removeEventListener("visibilitychange", onVisibility);
      if (timer) clearTimeout(timer);
    };
  }, [enabled, throttleMs]);

  return { mids, status };
}

/** Open timestamp (unix seconds) of the timeframe bucket containing `tsSec`. */
export function candleOpenSec(tsSec: number, timeframe: string): number {
  const m = /^(\d+)([mhdw])$/i.exec(timeframe.trim());
  if (!m) return tsSec;
  const amount = Number(m[1]);
  const unit = m[2].toLowerCase();
  const unitSec = unit === "m" ? 60 : unit === "h" ? 3600 : unit === "d" ? 86400 : 604800;
  const step = amount * unitSec;
  const origin = unit === "w" ? 4 * 86400 : 0; // Monday UTC, matching Binance & Hyperliquid
  return origin + Math.floor((tsSec - origin) / step) * step;
}
