import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import ORJSONResponse

from app.coins import all_coin_metadata
from app.config import settings
from app.routers import auth, backtest, bots, news, strategies
from app.services import (
    auth_service,
    data_fetcher,
    funding_fetcher,
    hyperliquid_client,
    news_fetcher,
    sentiment_fetcher,
)
from app.services.bot_runner import get_runner

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Own the trading bot runner for the lifetime of the process.

    The background poll loop starts here and is cancelled *and awaited* on shutdown, so a SIGTERM
    during a redeploy can never leave a half-executed order behind.
    """
    runner = get_runner()
    if settings.bot_runner_enabled:
        await runner.start()
    try:
        yield
    finally:
        await runner.stop()
        data_fetcher.close()
        funding_fetcher.close()
        news_fetcher.close()
        sentiment_fetcher.close()
        hyperliquid_client.close()
        auth_service.close()


app = FastAPI(title="HyperBacktest API", default_response_class=ORJSONResponse, lifespan=lifespan)

# Backtest payloads are large, numeric JSON: gzip shrinks them roughly 4-5x.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",") if o.strip()],
    allow_origin_regex=settings.allowed_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    max_age=86400,  # let browsers cache preflight responses
)

app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(strategies.router, prefix="/strategies", tags=["strategies"])
app.include_router(backtest.router, prefix="/backtest", tags=["backtest"])
app.include_router(bots.router, prefix="/bots", tags=["bots"])
app.include_router(news.router, prefix="/news", tags=["news"])


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/coins")
def list_coins():
    """Supported trading/backtesting coins and their venue metadata."""
    return all_coin_metadata()


# FastAPI's default 422 body echoes the offending input back to the caller, which for
# PUT /bots/wallet would mean replaying a Hyperliquid private key into an HTTP response (and into
# whatever logs it) — and for POST /auth/google a Google ID token. Validation errors keep their
# location and message; secret-looking values in the echoed input are replaced.
SENSITIVE_FIELD_MARKERS = ("private_key", "secret", "password", "token", "credential", "signature")


def _redact_secrets(value):
    if isinstance(value, dict):
        return {
            key: "<redacted>" if any(m in str(key).lower() for m in SENSITIVE_FIELD_MARKERS)
            else _redact_secrets(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    errors = []
    for error in exc.errors():
        error = dict(error)
        if "input" in error:
            error["input"] = _redact_secrets(error["input"])
        errors.append(error)
    return ORJSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})
