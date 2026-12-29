-- ============================================================================
-- Migration 004 — Engine v7 live bot state (Milestone 5A)
--
-- Adds ONE nullable JSON column to `trading_bots`: the per-bot Engine v7 runtime state of a live
-- or paper bot (partial take profit scale-out, consecutive-loss streak and pause). It is written in
-- the same row update as the position it describes, so a crash can never leave the two disagreeing.
--
-- OPTIONAL — NO DOWNTIME EITHER WAY
--   Until this runs, app/services/bot_store.py notices the missing column on the first write, keeps
--   writing every other column as before and checkpoints the state into `bot_events`
--   (kind = 'engine_state') instead. After it runs, the column takes over; a bot whose column is
--   still NULL keeps reading its last checkpoint, so no state is lost across the upgrade. The local
--   SQLite fallback (backend/data/bots.db) adds this column to itself automatically.
--
-- HOW TO APPLY
--   Supabase Studio -> SQL Editor -> paste -> Run.
--   Or:  psql "$SUPABASE_DB_URL" -f deploy/supabase/004_engine_v7_bot_state.sql
--
-- SCHEMA
--   Same schema as 002_trading_bots.sql. Uncomment the line matching your deployment:
--
--   SET search_path TO backtester;   -- self-hosted stack using a dedicated schema
--   SET search_path TO public;       -- default Supabase projects
--
-- Additive and idempotent: safe to run more than once, and safe while bots are running. Restart the
-- API afterwards (it keeps using the event checkpoint for the rest of the current process).
-- ============================================================================

ALTER TABLE trading_bots ADD COLUMN IF NOT EXISTS engine_state jsonb;

COMMENT ON COLUMN trading_bots.engine_state IS
    'Engine v7 runtime state: partial_tp_taken, position_realized_pnl_usd, entry_size_pct, '
    'consecutive_losses, loss_pause_until_candle_ms, ... NULL = read the latest bot_events '
    'engine_state checkpoint (written before this column existed).';

-- PostgREST caches the schema: without this it keeps rejecting the new column until it restarts.
NOTIFY pgrst, 'reload schema';
