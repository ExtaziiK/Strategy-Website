import assert from "node:assert/strict";
import test from "node:test";
import { BOT_ORDER_CSV_HEADER, botOrdersCsv, botOrdersCsvFilename } from "./bot-orders-csv";
import type { BotOrder } from "./bot-types";

function order(overrides: Partial<BotOrder> = {}): BotOrder {
  return {
    id: "ord-1",
    bot_id: "bot-1",
    created_at: "2026-12-28T14:00:00+00:00",
    mode: "testnet",
    action: "open",
    side: "long",
    size_btc: 0.015,
    price: 94210.5,
    notional_usd: 1413.16,
    fee_usd: 0.63,
    realized_pnl_usd: 0,
    reason: "entry",
    order_ref: "0xabc",
    status: "filled",
    detail: null,
    ...overrides,
  };
}

const lines = (csv: string) => csv.split("\n");

test("botOrdersCsv writes the header, then one row per order in the order given", () => {
  const csv = botOrdersCsv(
    [order({ id: "b", action: "close", realized_pnl_usd: 12.4 }), order({ id: "a" })],
    "ETH",
  );
  const [header, first, second, ...rest] = lines(csv);
  assert.equal(header, BOT_ORDER_CSV_HEADER.join(","));
  assert.deepEqual(rest, []);
  assert.equal(
    first,
    "2026-12-28T14:00:00+00:00,testnet,close,long,ETH,0.015,94210.5,1413.16,0.63,12.4,entry,filled,0xabc,,b",
  );
  assert.ok(second.endsWith(",a"));
});

test("botOrdersCsv keeps raw numbers, including a negative P&L", () => {
  const [, row] = lines(botOrdersCsv([order({ action: "close", reason: "stop_loss", realized_pnl_usd: -37.25 })], "BTC"));
  const cells = row.split(",");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("realized_pnl_usd")], "-37.25");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("reason")], "stop_loss");
});

test("botOrdersCsv writes a partial take profit as a close with its reason", () => {
  const [, row] = lines(botOrdersCsv([order({ action: "close", reason: "partial_tp", realized_pnl_usd: 8 })], "BTC"));
  const cells = row.split(",");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("action")], "close");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("reason")], "partial_tp");
});

test("botOrdersCsv neutralises formula text coming from the venue", () => {
  const csv = botOrdersCsv(
    [order({ detail: "=cmd|' /C calc'!A0", order_ref: "@ref", reason: "-1+1" })],
    "BTC",
  );
  const [, row] = lines(csv);
  assert.ok(row.includes(",'@ref,"), row);
  assert.ok(row.includes(",'-1+1,"), row);
  assert.ok(row.includes(",'=cmd|' /C calc'!A0,"), row);
});

test("botOrdersCsv quotes commas and flattens newlines in a warning detail", () => {
  const [, row, ...rest] = lines(
    botOrdersCsv([order({ detail: "Margin clamped, 2 retries\nnative SL resized" })], "BTC"),
  );
  assert.deepEqual(rest, []);
  assert.ok(row.includes(`,"Margin clamped, 2 retries | native SL resized",`), row);
});

test("botOrdersCsv writes missing optional fields as empty cells", () => {
  const [, row] = lines(botOrdersCsv([order({ created_at: null, reason: null, order_ref: null, detail: null })], "SOL"));
  const cells = row.split(",");
  assert.equal(cells.length, BOT_ORDER_CSV_HEADER.length);
  assert.equal(cells[0], "");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("reason")], "");
  assert.equal(cells[BOT_ORDER_CSV_HEADER.indexOf("order_ref")], "");
});

test("botOrdersCsv of no orders is the header alone", () => {
  assert.equal(botOrdersCsv([], "BTC"), BOT_ORDER_CSV_HEADER.join(","));
});

test("botOrdersCsvFilename slugs the bot name and dates the file in UTC", () => {
  const at = new Date("2026-12-29T23:30:00Z");
  assert.equal(botOrdersCsvFilename("BTC Trend · 4H (v2)", at), "btc-trend-4h-v2-orders-2026-12-29.csv");
  assert.equal(botOrdersCsvFilename("   ", at), "bot-orders-2026-12-29.csv");
  assert.equal(botOrdersCsvFilename("ÉTH ☆☆", at), "th-orders-2026-12-29.csv");
  assert.equal(botOrdersCsvFilename("x", new Date(Number.NaN)), "x-orders.csv");
  assert.ok(botOrdersCsvFilename("a".repeat(200), at).startsWith(`${"a".repeat(60)}-orders-`));
});
