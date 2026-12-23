-- ============================================================================
-- Migration 003 — authentication, user profiles & per-user strategies (Milestone 1)
--
-- Creates the four tables sign-in needs (users, their linked Google/wallet identities, the
-- single-use SIWE challenges and the revocable session records) and adds the additive
-- `strategies.user_id` ownership column.
--
-- Until this migration has been applied, app/services/auth_store.py transparently falls back to a
-- local SQLite file (backend/data/auth.db), so running it is an upgrade, not a prerequisite.
-- `strategies.user_id` is the one exception: without this migration every saved strategy stays
-- unowned (legacy, visible to everyone), exactly as it was before sign-in existed.
--
-- HOW TO APPLY
--   Supabase Studio -> SQL Editor -> paste -> Run.
--   Or:  psql "$SUPABASE_DB_URL" -f deploy/supabase/003_auth_profiles.sql
--
-- SCHEMA
--   These tables must live in the same schema as `strategies` / `backtest_results`, i.e. the one
--   SUPABASE_SCHEMA points at and PostgREST exposes. Uncomment the line matching your deployment:
--
--   SET search_path TO backtester;   -- self-hosted stack using a dedicated schema
--   SET search_path TO public;       -- default Supabase projects
--
-- After running this, reload PostgREST's schema cache (NOTIFY pgrst, 'reload schema';) and restart
-- the API (or wait for the next probe).
--
-- SECURITY
--   No secret of any kind is stored here: Google is verified against Google's JWKS and a wallet
--   against its own EIP-191 signature, so there is no password column to leak. Session tokens are
--   stateless HS256 JWTs signed with AUTH_SECRET (which lives in the API's environment, never in
--   the database); `auth_sessions` only records the session id so a token can be *revoked*.
--   RLS is enabled with no permissive policy, so the anon/authenticated roles cannot read these
--   tables at all: only the API's service role, which bypasses RLS, may touch them.
-- ============================================================================

-- ── Users (one profile per person, whatever they signed in with) ────────────
CREATE TABLE IF NOT EXISTS users (
    id                uuid PRIMARY KEY,
    display_name      text        NOT NULL,
    -- Nullable and normalised lowercase. Cleared when the last Google identity is unlinked, so a
    -- revoked AUTH_ADMIN_EMAILS address cannot keep its admin status.
    email             text,
    avatar_url        text,
    bio               text        NOT NULL DEFAULT '',

    -- Defaults the strategy builder pre-fills for this user.
    default_coin      text        NOT NULL DEFAULT 'BTC'
                          CHECK (default_coin IN ('BTC', 'ETH', 'SOL', 'DOGE', 'HYPE', 'XMR')),
    default_exchange  text        NOT NULL DEFAULT 'binance'
                          CHECK (default_exchange IN ('binance', 'kraken', 'hyperliquid')),
    default_timeframe text        NOT NULL DEFAULT '1h',

    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    last_login_at     timestamptz
);

-- ── Linked sign-in methods ──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS user_identities (
    id               uuid PRIMARY KEY,
    user_id          uuid        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    provider         text        NOT NULL CHECK (provider IN ('google', 'wallet')),
    -- Google's immutable `sub`, or the lowercase 0x… address for a wallet.
    provider_subject text        NOT NULL,
    email            text,
    wallet_address   text,       -- checksummed EIP-55 0x…, for display
    wallet_label     text,       -- 'rabby', 'metamask', 'injected', …
    created_at       timestamptz NOT NULL DEFAULT now(),
    -- One account per provider identity: linking a wallet already claimed by someone else is a 409.
    UNIQUE (provider, provider_subject)
);

CREATE INDEX IF NOT EXISTS idx_user_identities_user ON user_identities (user_id);

-- ── SIWE challenges (single use, short lived) ───────────────────────────────
CREATE TABLE IF NOT EXISTS auth_nonces (
    nonce      text PRIMARY KEY,
    address    text        NOT NULL,   -- lowercase 0x… the challenge was issued to
    message    text        NOT NULL,   -- the exact EIP-4361 text that must be signed
    expires_at timestamptz NOT NULL,
    -- Set by a conditional UPDATE, so a replayed nonce can never authenticate twice.
    used_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_auth_nonces_expires ON auth_nonces (expires_at);

-- ── Sessions (so a JWT can be revoked before it expires) ────────────────────
CREATE TABLE IF NOT EXISTS auth_sessions (
    id         uuid PRIMARY KEY,
    user_id    uuid        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    provider   text        NOT NULL CHECK (provider IN ('google', 'wallet')),
    user_agent text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions (user_id);

-- ── Strategy ownership (additive, backward compatible) ──────────────────────
-- NULL = a legacy/unowned strategy: still readable by everyone, exactly as before sign-in existed.
-- ON DELETE SET NULL, so deleting an account releases its strategies rather than destroying them.
ALTER TABLE strategies ADD COLUMN IF NOT EXISTS user_id uuid REFERENCES users (id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_strategies_user_id ON strategies (user_id);

-- ── Row level security ──────────────────────────────────────────────────────
-- Enabled with no policies: anon/authenticated get nothing. The API connects with a key whose role
-- bypasses RLS. If your deployment uses the anon key for the API, add narrow policies here rather
-- than disabling RLS — auth_nonces and auth_sessions must never be publicly readable or writable.
ALTER TABLE users          ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_nonces    ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_sessions  ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE  users IS 'One profile per person; Google and wallet identities both resolve to a row here.';
COMMENT ON COLUMN users.email IS 'Lowercase. Cleared when the last Google identity is unlinked, so AUTH_ADMIN_EMAILS cannot be retained after revocation.';
COMMENT ON TABLE  user_identities IS 'Linked sign-in methods. UNIQUE (provider, provider_subject) stops two accounts claiming one wallet or Google account.';
COMMENT ON COLUMN auth_nonces.used_at IS 'Set by a conditional UPDATE (used_at IS NULL AND expires_at > now) — strict single-use replay protection.';
COMMENT ON TABLE  auth_sessions IS 'Revocation records for stateless HS256 session JWTs. No token or secret is stored.';
COMMENT ON COLUMN strategies.user_id IS 'Owner, or NULL for a legacy/unowned strategy that stays visible to everyone.';
