# BTC Backtester

Build rule-based trading strategies for BTC/USDT (RSI, EMA, MACD, ATR, price), backtest them on Binance
history, and compare variants side by side.

- **backend/**: FastAPI + pandas. Fetches candles from Binance, computes indicators, runs the simulation,
  and stores strategies and their latest results in Supabase. Deployed on Railway (`backend/Dockerfile`).
- **frontend/**: Next.js 16 + React 19 + Tailwind 4, charts with lightweight-charts. Deployed on Vercel
  (root directory `frontend`).

## Running locally

Backend (Python 3.11):

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Frontend (Node 20+):

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3000
```

> **Windows note:** if `npm run build` fails with an old Node version, a `node` package in your home folder
> (`C:\Users\<you>\node_modules`) is shadowing the installed one. Remove it, or run
> `"C:\Program Files\nodejs\node.exe" node_modules/next/dist/bin/next build`.

Or both at once with Docker: `docker compose up --build`.

## Configuration

Backend (environment or a `.env` file in the repo root or `backend/`):

| Variable | Default | Purpose |
|---|---|---|
| `SUPABASE_URL`, `SUPABASE_KEY` | none | Database. Without them, saving strategies returns 503; inline backtests still work. |
| `ALLOWED_ORIGINS` | `http://localhost:3000,https://strategy-website.vercel.app` | CORS origins, comma separated. |
| `ALLOWED_ORIGIN_REGEX` | `https://.*\.vercel\.app` | Extra CORS origins by pattern (Vercel previews). |
| `BINANCE_BASE_URL` | `https://api.binance.com` | Falls back to `data-api.binance.vision` automatically when Binance blocks the region (403/451). |

Frontend: `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`). It is read at **build** time.

Supabase tables used: `strategies` (`id`, `name`, `config`, `created_at`) and `backtest_results`
(one row per run of a saved strategy; the newest is shown). The old `candles` table is no longer used: candles are cached in memory.

## Tests

```bash
cd backend && .venv/bin/pytest -q
```

The tests never touch the network or a real database: Supabase and Binance are replaced by fakes in
`app/tests/conftest.py`. Frontend checks: `npx tsc --noEmit` and `npm run lint` in `frontend/`.

## How a backtest works

- Signals are evaluated on candle closes. Conditions in a list are combined with AND; filters only gate entries.
- Price crossing an EMA fills at the crossing level (or at the open if the candle gaps through it);
  crossings of other indicators fill at the close.
- Fees are charged on both sides at the selected exchange's taker rate. Equity is marked to market at
  every candle, and max drawdown is measured from the starting balance.
- The optional trailing stop trails the highest high by N × ATR and exits at the stop level.
- Periods are in UTC; the end date is inclusive. The last candle may still be forming.
