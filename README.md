# BTC Backtester

Build rule-based trading strategies for BTC/USDT (RSI, EMA, MACD, ATR, price), backtest them on Binance
history, and compare variants side by side.

- **backend/**: FastAPI + pandas. Fetches candles from Binance, computes indicators, runs the simulation,
  and stores strategies and their results in Supabase. Runs in Docker on the VPS (see Deployment).
- **frontend/**: Next.js 16 + React 19 + Tailwind 4, charts with lightweight-charts. Published as a static
  site on GitHub Pages: https://extaziik.github.io/Strategy-Website/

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
| `SUPABASE_SCHEMA` | `public` | Postgres schema holding the tables (it must be exposed by PostgREST). |
| `ALLOWED_ORIGINS` | `http://localhost:3000,https://extaziik.github.io,https://strategy-website.vercel.app` | CORS origins, comma separated. |
| `ALLOWED_ORIGIN_REGEX` | `https://.*\.vercel\.app` | Extra CORS origins by pattern (Vercel previews). |
| `BINANCE_BASE_URL` | `https://api.binance.com` | Falls back to `data-api.binance.vision` automatically when Binance blocks the region (403/451). |

Frontend: `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`). It is read at **build** time.
For the static build also set `STATIC_EXPORT=1` and `NEXT_PUBLIC_BASE_PATH` (e.g. `/Strategy-Website`),
then run `npm run build:pages`; the site is written to `frontend/out/`.

Supabase tables used: `strategies` (`id`, `name`, `config`, `created_at`) and `backtest_results`
(one row per run of a saved strategy; the newest is shown). Candles are not stored: they are cached in memory.

## Deployment

**Frontend: GitHub Pages.** `.github/workflows/pages.yml` builds the static site and publishes it on every
push to `master` that touches `frontend/` (or by hand from the Actions tab). The backend address comes from the
repository variable `API_URL` (Settings > Secrets and variables > Actions > Variables). Strategy pages take the
id as a query parameter (`/strategy/results?id=…`), since a static host cannot serve a page per id; old
`/strategy/<id>/results` links are redirected.

**Backend: the VPS**, next to the self-hosted Supabase in `/opt/supabase`:

- Tables live in their own schema, `backtester`, exposed through PostgREST (`PGRST_DB_SCHEMAS` in
  `/opt/supabase/.env`). Only `service_role` has access; row level security is on.
- The API runs from a clone of this repo in `/opt/backtester`, with its settings in
  `/opt/backtester/deploy/vps/api.env` (not in git). To update it:

  ```bash
  cd /opt/backtester && git pull && docker compose -f deploy/vps/docker-compose.yml up -d --build
  ```

- It listens on `127.0.0.1:8010` only. The firewall stays closed: Tailscale Funnel publishes it at
  `https://srv2249692.tail76469c.ts.net` (`tailscale funnel status` shows the setup).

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
