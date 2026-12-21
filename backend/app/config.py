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

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_key)


settings = Settings()
