import type { StrategyConfig } from "./types";

export type BotMode = "paper" | "testnet" | "mainnet";
export type BotStatus = "stopped" | "running" | "paused" | "error";
export type HyperliquidNetwork = "testnet" | "mainnet";

export interface BotStatusProbe {
  auth_required: boolean;
  auth_configured: boolean;
  authenticated: boolean;
  insecure_local_allowed: boolean;
  runner_alive: boolean;
  active_bots_count: number;
  env_wallets: Record<HyperliquidNetwork, boolean>;
  storage_backend: string;
  poll_interval_sec: number;
}

export interface WalletStatus {
  network: HyperliquidNetwork;
  configured: boolean;
  source: "env" | "vault" | "none";
  account_address_masked: string | null;
  agent_address_masked: string | null;
}

export interface WalletsResponse {
  testnet: WalletStatus;
  mainnet: WalletStatus;
  vault_configured: boolean;
}

export interface LivePosition {
  side: "long" | "short";
  size_btc: number;
  entry_price: number;
  unrealized_pnl_usd: number;
  leverage: number;
  liquidation_price: number | null;
}

export interface AccountSnapshot {
  network: string;
  account_value_usd: number;
  withdrawable_usd: number;
  btc_mid_price: number;
  position: LivePosition | null;
}

export interface BotRecord {
  id: string;
  name: string;
  strategy_id: string | null;
  mode: BotMode;
  status: BotStatus;
  config: StrategyConfig;
  capital_usd: number;
  leverage: number;
  max_position_usd: number;
  max_daily_loss_pct: number | null;
  slippage_pct: number;
  sync_native_sl_tp: boolean;
  position_side: "long" | "short" | null;
  position_size_btc: number;
  entry_price: number | null;
  watermark: number | null;
  position_margin_usd: number;
  liquidation_price: number | null;
  last_candle_ms: number | null;
  realized_pnl_usd: number;
  daily_pnl_usd: number;
  paper_equity_usd: number;
  consecutive_errors: number;
  last_error: string | null;
  last_signal_summary: string | null;
  last_heartbeat_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface BotCreatePayload {
  name: string;
  strategy_id?: string | null;
  strategy_config?: StrategyConfig | null;
  mode: BotMode;
  capital_usd: number;
  leverage: number;
  max_position_usd: number;
  max_daily_loss_pct: number | null;
  slippage_pct: number;
  sync_native_sl_tp: boolean;
  confirm_mainnet: boolean;
  auto_start: boolean;
}

export interface BotOrder {
  id: string;
  bot_id: string;
  created_at: string | null;
  mode: string;
  action: "open" | "close";
  side: "long" | "short";
  size_btc: number;
  price: number;
  notional_usd: number;
  fee_usd: number;
  realized_pnl_usd: number;
  reason: string | null;
  order_ref: string | null;
  status: string;
  detail: string | null;
}

export interface BotEvent {
  id: string;
  bot_id: string | null;
  created_at: string | null;
  level: "info" | "warning" | "error";
  kind: string;
  message: string;
  data: Record<string, unknown> | null;
}

export interface SignalSummary {
  action: string;
  reason: string;
  closed_candle_ms: number;
  reference_price: number;
  stop_loss_price: number | null;
  take_profit_price: number | null;
  indicators_snapshot: Record<string, number>;
}

export interface BotTickResponse {
  bot: BotRecord;
  signal: SignalSummary | null;
  orders: BotOrder[];
  event: BotEvent | null;
}

export interface KillAllResponse {
  stopped: number;
  bots: BotRecord[];
}
