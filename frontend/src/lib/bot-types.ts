import type { Candles, CoinSymbol, StrategyConfig } from "./types";

export type BotMode = "paper" | "testnet" | "mainnet";
export type BotStatus = "stopped" | "running" | "paused" | "error";
export type HyperliquidNetwork = "testnet" | "mainnet";

export interface BotStatusProbe {
  auth_required: boolean;
  auth_configured: boolean;
  authenticated: boolean;
  insecure_local_allowed: boolean;
  /** Unlocked by an allowlisted account (AUTH_ADMIN_*), not by presenting BOT_API_SECRET. */
  admin_unlocked?: boolean;
  auth_method?: "secret" | "admin_user" | "local_insecure" | null;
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
  coin?: CoinSymbol;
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
  breakeven_stop_price?: number | null;
  breakeven_armed?: boolean;
  effective_stop_price?: number | null;
  indicators_snapshot: Record<string, number>;
  // Engine v7, as the tick judged it (absent from a pre-v7 backend).
  /** % of `capital_usd` an entry on this tick commits as margin. */
  effective_size_pct?: number | null;
  /** Pending partial take profit of the open position; `null` once taken, when off, or past the full TP. */
  partial_tp_price?: number | null;
  partial_tp_taken?: boolean;
  consecutive_losses?: number;
  loss_pause_active?: boolean;
  loss_pause_remaining_candles?: number;
}

export interface BotSwitchModePayload {
  target_mode: BotMode;
  confirm_mainnet: boolean;
  close_position: boolean;
  auto_start: boolean;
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

// ── Execution monitor (GET /bots/{id}/monitor) ───────────────────────────────
// Mirrors backend `BotMonitorResponse` field for field.

export type MonitorHealth = "healthy" | "warning" | "critical";
export type AlertSeverity = "info" | "warning" | "critical";
export type RuleSection = "buy" | "sell" | "filter" | "short" | "cover" | "short_filter";
export type RuleUnit = "price" | "pct" | "number";

export interface MonitorAlert {
  severity: AlertSeverity;
  code: string;
  title: string;
  detail: string;
  timestamp: string | null;
}

export interface ExecutionHealth {
  runner_alive: boolean;
  heartbeat_age_sec: number | null;
  poll_interval_sec: number;
  last_candle_ms: number | null;
  latest_closed_candle_ms: number | null;
  next_candle_close_ms: number | null;
  candle_lag_count: number;
  missed_candles_logged: number;
  error_events_24h: number;
  warning_events_24h: number;
  reconciliations_count: number;
  consecutive_errors: number;
  native_sl_synced_price: number | null;
}

export interface MissedTradeRecord {
  timestamp: string;
  action: "open" | "close";
  side: "long" | "short";
  expected_price: number;
  reason: string | null;
}

export interface StrategyParity {
  window_start_ms: number | null;
  window_candles: number;
  expected_side: "long" | "short" | null;
  expected_entry_price: number | null;
  actual_side: "long" | "short" | null;
  actual_entry_price: number | null;
  expected_trades: number;
  executed_orders: number;
  matched_orders: number;
  missed_trades: MissedTradeRecord[];
  avg_slippage_bps: number | null;
  in_sync: boolean;
  detail: string | null;
}

export interface RuleProgressItem {
  section: RuleSection;
  label: string;
  lhs_value: number | null;
  rhs_value: number | null;
  distance_pct: number | null;
  unit: RuleUnit;
  met: boolean;
}

export interface ProtectionLevels {
  entry_price: number | null;
  current_price: number | null;
  watermark: number | null;
  stop_loss_price: number | null;
  take_profit_price: number | null;
  trailing_stop_price: number | null;
  liquidation_price: number | null;
  breakeven_trigger_price: number | null;
  breakeven_lock_price: number | null;
  breakeven_armed: boolean;
  breakeven_progress_pct: number | null;
  effective_stop_price: number | null;
  native_sl_synced_price: number | null;
  /** Engine v7: the pending scale-out level; `null` once taken, when off, or at/beyond the full TP. */
  partial_tp_price?: number | null;
}

/**
 * Engine v7 live state of one bot (backend `EngineV7State`): sizing, partial take profit and the
 * loss-streak pause. `effective_size_pct` is the allocation the open position was entered with,
 * or — while flat — the one the next entry would commit on the latest closed candle.
 */
export interface EngineV7State {
  /** "fixed_pct" | "volatility_target" | "risk_per_trade" (backend types it as a plain string). */
  sizing_mode: string;
  effective_size_pct: number | null;
  partial_tp_enabled: boolean;
  partial_tp_pct: number | null;
  partial_tp_size_pct: number | null;
  partial_tp_move_sl_to_be: boolean;
  partial_tp_price: number | null;
  partial_tp_taken: boolean;
  /** Net, fee-inclusive P&L the partial exits of the open position banked (0 while flat). */
  position_realized_pnl_usd: number;
  consecutive_losses: number;
  max_consecutive_losses_pause: number;
  loss_pause_candles: number;
  loss_pause_active: boolean;
  loss_pause_remaining_candles: number;
  loss_pause_until_candle_ms: number | null;
  /** Pauses this bot has served so far. */
  loss_pauses: number;
}

export interface StrategyProgress {
  coin?: CoinSymbol;
  btc_price: number | null;
  position_side: "long" | "short" | null;
  entry_price: number | null;
  watermark: number | null;
  unrealized_pnl_usd: number;
  unrealized_pnl_pct: number;
  cooldown_remaining_candles: number;
  cooldown_total_candles: number;
  rules: RuleProgressItem[];
  protection: ProtectionLevels;
}

export interface MonitorEquityPoint {
  timestamp: string;
  equity: number;
}

export interface BotPerformance {
  capital_usd: number;
  current_equity_usd: number;
  realized_pnl_usd: number;
  unrealized_pnl_usd: number;
  total_pnl_usd: number;
  roi_pct: number;
  total_orders: number;
  closed_trades: number;
  winning_trades: number;
  losing_trades: number;
  win_rate: number;
  profit_factor: number | null;
  total_fees_usd: number;
  max_drawdown_pct: number;
  avg_slippage_bps: number | null;
  equity_curve: MonitorEquityPoint[];
}

export interface BotMonitorResponse {
  bot_id: string;
  coin?: CoinSymbol;
  mode: string;
  status: string;
  checked_at: string;
  health: MonitorHealth;
  alerts: MonitorAlert[];
  execution: ExecutionHealth;
  parity: StrategyParity;
  progress: StrategyProgress;
  performance: BotPerformance;
  /** Absent from a pre-v7 backend. */
  engine?: EngineV7State;
}

export interface BotChartOrderMarker {
  time: number;
  action: "open" | "close" | string;
  side: "long" | "short" | string;
  price: number;
  size: number;
  reason: string | null;
  realized_pnl_usd: number;
}

export interface BotChartResponse {
  bot_id: string;
  coin: CoinSymbol;
  timeframe: string;
  strategy_timeframe: string;
  price_precision: number;
  position_side: "long" | "short" | null;
  candles: Candles;
  overlays: Record<string, (number | null)[]>;
  levels: ProtectionLevels;
  orders: BotChartOrderMarker[];
}
