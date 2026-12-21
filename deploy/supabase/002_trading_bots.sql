-- ============================================================================
-- Migration 002 — trading bots (Milestone 3A)
--
-- Creates the four tables the one-click Hyperliquid trading bot persists its state in. Until this
-- migration has been applied, app/services/bot_store.py transparently falls back to a local
-- SQLite file (backend/data/bots.db), so running it is an upgrade, not a prerequisite.
--
-- HOW TO APPLY
--   Supabase Studio -> SQL Editor -> paste -> Run.
--   Or:  psql "$SUPABASE_DB_URL" -f deploy/supabase/002_trading_bots.sql
--
-- SCHEMA
--   These tables must live in the same schema as `strategies` / `backtest_results`, i.e. the one
--   SUPABASE_SCHEMA points at and PostgREST exposes. Uncomment the line matching your deployment:
--
--   SET search_path TO backtester;   -- self-hosted stack using a dedicated schema
--   SET search_path TO public;       -- default Supabase projects
--
-- After running this, restart the API (or wait for the next probe) and GET /bots/status should
-- report  "storage_backend": "supabase".
--
-- SECURITY
--   bot_wallets.encrypted_key holds a Fernet-encrypted Hyperliquid API *agent* key (trade-only,
--   cannot withdraw). It is useless without BOT_ENCRYPTION_KEY / BOT_API_SECRET, which live in the
--   API's environment and never in the database. RLS is enabled with no permissive policy, so the
--   anon/authenticated roles cannot read these tables at all: only the API's service role, which
--   bypasses RLS, may touch them.
-- ============================================================================

-- ── Bots ────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS trading_bots (
    id                     uuid PRIMARY KEY,
    name                   text        NOT NULL,
    -- No FK to strategies: a bot keeps running on its own frozen config even if the saved
    -- strategy it was created from is later edited or deleted.
    strategy_id            uuid,
    mode                   text        NOT NULL DEFAULT 'paper'
                               CHECK (mode IN ('paper', 'testnet', 'mainnet')),
    status                 text        NOT NULL DEFAULT 'stopped'
                               CHECK (status IN ('stopped', 'running', 'paused', 'error')),
    config                 jsonb       NOT NULL,

    -- Risk envelope
    capital_usd            double precision NOT NULL DEFAULT 1000,
    leverage               double precision NOT NULL DEFAULT 1
                               CHECK (leverage >= 1 AND leverage <= 20),
    max_position_usd       double precision NOT NULL DEFAULT 1000,
    max_daily_loss_pct     double precision,
    slippage_pct           double precision NOT NULL DEFAULT 0.5,
    sync_native_sl_tp      boolean     NOT NULL DEFAULT true,

    -- Live position state
    position_side          text        CHECK (position_side IN ('long', 'short')),
    position_size_btc      double precision NOT NULL DEFAULT 0,
    entry_price            double precision,
    watermark              double precision,
    position_margin_usd    double precision NOT NULL DEFAULT 0,
    position_entry_fee_usd double precision NOT NULL DEFAULT 0,
    liquidation_price      double precision,

    -- Candle idempotency: the open timestamp (ms) of the last closed candle whose entry/exit
    -- rules were evaluated. A candle can never fire twice, even across a restart.
    last_candle_ms         bigint,

    -- Accounting
    realized_pnl_usd       double precision NOT NULL DEFAULT 0,
    daily_pnl_usd          double precision NOT NULL DEFAULT 0,
    daily_pnl_date         text,          -- UTC date the daily figure belongs to (YYYY-MM-DD)
    paper_equity_usd       double precision NOT NULL DEFAULT 0,  -- paper free cash balance

    -- Health
    consecutive_errors     integer     NOT NULL DEFAULT 0,
    last_error             text,
    last_signal_summary    text,
    last_heartbeat_at      timestamptz,

    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_trading_bots_status  ON trading_bots (status);
CREATE INDEX IF NOT EXISTS idx_trading_bots_created ON trading_bots (created_at DESC);

-- ── Orders ──────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS bot_orders (
    id               uuid PRIMARY KEY,
    bot_id           uuid        NOT NULL REFERENCES trading_bots (id) ON DELETE CASCADE,
    created_at       timestamptz NOT NULL DEFAULT now(),
    mode             text        NOT NULL,
    action           text        NOT NULL CHECK (action IN ('open', 'close')),
    side             text        NOT NULL CHECK (side IN ('long', 'short')),
    size_btc         double precision NOT NULL DEFAULT 0,
    price            double precision NOT NULL DEFAULT 0,
    notional_usd     double precision NOT NULL DEFAULT 0,
    fee_usd          double precision NOT NULL DEFAULT 0,
    realized_pnl_usd double precision NOT NULL DEFAULT 0,
    reason           text,            -- buy_rule, stop_loss, circuit_breaker, emergency_flatten, ...
    order_ref        text,            -- Hyperliquid oid; null for paper fills
    status           text        NOT NULL DEFAULT 'filled',
    detail           text             -- non-fatal warnings (a rejected native SL/TP, ...)
);

CREATE INDEX IF NOT EXISTS idx_bot_orders_bot ON bot_orders (bot_id, created_at DESC);

-- ── Events (audit trail) ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS bot_events (
    id         uuid PRIMARY KEY,
    -- Nullable: wallet_saved / wallet_deleted are account-level, not bot-level.
    bot_id     uuid        REFERENCES trading_bots (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    level      text        NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'warning', 'error')),
    kind       text        NOT NULL,   -- tick, position_opened, circuit_breaker, error, ...
    message    text        NOT NULL,
    data       jsonb
);

CREATE INDEX IF NOT EXISTS idx_bot_events_bot ON bot_events (bot_id, created_at DESC);

-- ── Encrypted wallet vault ──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS bot_wallets (
    network         text PRIMARY KEY CHECK (network IN ('testnet', 'mainnet')),
    account_address text        NOT NULL,   -- main account the agent trades for
    agent_address   text        NOT NULL,   -- derived from the key, for display only
    -- Fernet ciphertext. Plaintext never touches this database.
    encrypted_key   text        NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- ── Row level security ──────────────────────────────────────────────────────
-- Enabled with no policies: anon/authenticated get nothing. The API connects with a key whose
-- role bypasses RLS. If your deployment uses the anon key for the API, add narrow policies here
-- rather than disabling RLS — bot_wallets must never be publicly readable.
ALTER TABLE trading_bots ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_orders   ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_events   ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_wallets  ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE  trading_bots IS 'One-click Hyperliquid BTC perpetual trading bots and their live state.';
COMMENT ON COLUMN trading_bots.last_candle_ms IS 'Open time (ms) of the last closed candle evaluated; enforces candle idempotency across restarts.';
COMMENT ON COLUMN trading_bots.paper_equity_usd IS 'Paper bots only: free cash balance, mirroring backtester._Position accounting.';
COMMENT ON TABLE  bot_wallets IS 'Fernet-encrypted Hyperliquid API agent keys (trade-only). Useless without BOT_ENCRYPTION_KEY.';
