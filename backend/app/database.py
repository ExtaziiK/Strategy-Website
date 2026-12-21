import threading

from supabase import Client, ClientOptions, create_client

from app.config import settings

_client: Client | None = None
_lock = threading.Lock()


class DatabaseNotConfigured(RuntimeError):
    """Raised when SUPABASE_URL / SUPABASE_KEY are missing."""


def get_supabase() -> Client:
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                if not settings.supabase_configured:
                    raise DatabaseNotConfigured(
                        "Database is not configured: set SUPABASE_URL and SUPABASE_KEY."
                    )
                _client = create_client(
                    settings.supabase_url,
                    settings.supabase_key,
                    options=ClientOptions(schema=settings.supabase_schema, postgrest_client_timeout=20),
                )
    return _client
