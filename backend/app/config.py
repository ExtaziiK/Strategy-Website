from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ROOT_DIR = _BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Works whether uvicorn is started from the repo root or from backend/.
        # Later files win; real environment variables always win over all of them.
        env_file=(_ROOT_DIR / ".env", _BACKEND_DIR / ".env", ".env"),
        # The shared .env may hold variables meant for other tools.
        extra="ignore",
    )

    supabase_url: str = ""
    supabase_key: str = ""
    # Postgres schema holding this app's tables (it must be exposed by PostgREST).
    supabase_schema: str = "public"
    allowed_origins: str = "http://localhost:3000,https://extaziik.github.io,https://strategy-website.vercel.app"
    allowed_origin_regex: str = r"https://.*\.vercel\.app"
    # Public market data; data-api.binance.vision is tried automatically if this is geo-blocked.
    binance_base_url: str = "https://api.binance.com"
    # Optional CryptoPanic Developer API token; empty uses free RSS + Google News feeds only.
    cryptopanic_api_key: str = ""

    # ── Trading bot (real money; see app/services/bot_auth.py) ───────────────
    # The API is published publicly over Tailscale Funnel with no user login, so every bot
    # control is fail-closed: without BOT_API_SECRET nothing mutating is reachable at all.
    bot_api_secret: str = ""
    # Fernet key for the credential vault. Falls back to a SHA-256 key derived from
    # BOT_API_SECRET, so a single secret is enough to run the bot.
    bot_encryption_key: str = ""
    # Local development escape hatch: unlocks *paper* bots without a secret, and nothing else.
    # It never permits testnet/mainnet bots or storing live keys.
    bot_allow_local_insecure: bool = False
    # Bot state store. Empty = backend/data/bots.db (the SQLite fallback used until the
    # Supabase migration in deploy/supabase/002_trading_bots.sql has been applied).
    bot_db_path: str = ""
    bot_poll_interval_sec: int = 15
    bot_runner_enabled: bool = True

    # Optional env-configured Hyperliquid API agent wallets. The safest option: the private key
    # stays in the process environment and never enters the database at all.
    hyperliquid_account_address: str = ""
    hyperliquid_api_private_key: str = ""
    hyperliquid_testnet_account_address: str = ""
    hyperliquid_testnet_api_private_key: str = ""

    # ── Sign-in (see app/services/auth_service.py) ───────────────────────────
    # Signs the stateless session JWTs. Empty falls back to BOT_API_SECRET, then to a
    # process-ephemeral key (local dev works immediately; sessions just do not survive a restart).
    auth_secret: str = ""
    auth_session_ttl_days: int = 30
    # Google Identity Services client id. Empty = Google Sign-In is off and POST /auth/google 503s.
    # GET /auth/config publishes this, so configuring it on the server activates the button in an
    # already-deployed frontend with no rebuild.
    google_client_id: str = ""
    # Comma-separated allowlists that unlock every live trading bot control without BOT_API_SECRET.
    auth_admin_emails: str = ""
    auth_admin_wallets: str = ""
    # Auth state store. Empty = backend/data/auth.db (the SQLite fallback used until the Supabase
    # migration in deploy/supabase/003_auth_profiles.sql has been applied).
    auth_db_path: str = ""

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_key)

    @property
    def bot_database_path(self) -> Path:
        """File backing the SQLite fallback store."""
        return Path(self.bot_db_path) if self.bot_db_path.strip() else _BACKEND_DIR / "data" / "bots.db"

    @staticmethod
    def _csv_set(raw: str) -> frozenset[str]:
        return frozenset(item.strip().lower() for item in raw.split(",") if item.strip())

    @property
    def admin_emails_set(self) -> frozenset[str]:
        """Lowercased AUTH_ADMIN_EMAILS entries."""
        return self._csv_set(self.auth_admin_emails)

    @property
    def admin_wallets_set(self) -> frozenset[str]:
        """Lowercased AUTH_ADMIN_WALLETS entries (0x… EVM addresses)."""
        return self._csv_set(self.auth_admin_wallets)

    @property
    def has_auth_admins(self) -> bool:
        """Is at least one account allowlisted to unlock the trading bots?"""
        return bool(self.admin_emails_set or self.admin_wallets_set)

    @property
    def auth_database_path(self) -> Path:
        """File backing the SQLite fallback auth store."""
        return Path(self.auth_db_path) if self.auth_db_path.strip() else _BACKEND_DIR / "data" / "auth.db"


settings = Settings()
