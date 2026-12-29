import type { BotOrder } from "./bot-types";
import { toCsv } from "./csv";

/** Columns of the bot execution-log export, in order. */
export const BOT_ORDER_CSV_HEADER = [
  "time_utc",
  "mode",
  "action",
  "side",
  "coin",
  "size",
  "fill_price",
  "notional_usd",
  "fee_usd",
  "realized_pnl_usd",
  "reason",
  "status",
  "order_ref",
  "detail",
  "order_id",
] as const;

/**
 * A bot's order history as CSV, one row per order in the order given (the API serves newest
 * first, as the Orders tab shows them). `size` is in `coin` units: the API names the field
 * `size_btc` whatever the coin. Values are raw, not display-formatted, so a spreadsheet can sum
 * them; free text goes through {@link toCsv}'s formula-injection guard.
 */
export function botOrdersCsv(orders: readonly BotOrder[], coin: string): string {
  return toCsv(
    BOT_ORDER_CSV_HEADER,
    orders.map((o) => [
      o.created_at ?? "",
      o.mode,
      o.action,
      o.side,
      coin,
      o.size_btc,
      o.price,
      o.notional_usd,
      o.fee_usd,
      o.realized_pnl_usd,
      o.reason ?? "",
      o.status,
      o.order_ref ?? "",
      o.detail ?? "",
      o.id,
    ]),
  );
}

/** `<bot-slug>-orders-<YYYY-MM-DD>.csv`, dated in UTC like every timestamp in the export. */
export function botOrdersCsvFilename(botName: string, now: Date = new Date()): string {
  const slug = botName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60)
    .replace(/-+$/, "");
  const day = Number.isNaN(now.getTime()) ? "" : `-${now.toISOString().slice(0, 10)}`;
  return `${slug || "bot"}-orders${day}.csv`;
}
