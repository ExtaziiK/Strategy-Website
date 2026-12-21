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

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_key)

    @property
    def bot_database_path(self) -> Path:
        """File backing the SQLite fallback store."""
        return Path(self.bot_db_path) if self.bot_db_path.strip() else _BACKEND_DIR / "data" / "bots.db"


settings = Settings()
