"""Trading bot tests.

Nothing here touches a real venue: the Hyperliquid SDK (``Info`` / ``Exchange``), the public price
feed and ``get_btc_data`` are all replaced with deterministic fakes, and ``conftest`` additionally
blocks the HTTP clients outright.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.models import StrategyConfigInput
from app.services import (
    bot_crypto,
    bot_monitor,
    bot_runner,
    bot_store,
    hyperliquid_client,
    live_signals,
)
from app.services.backtester import run_backtest
from app.services.bot_store import BotStore
from app.services.data_fetcher import MarketDataError
from app.services.hyperliquid_client import (
    BrokerOrderError,
    HyperliquidBroker,
    PaperBroker,
    PositionSnapshot,
)
from app.services.indicators import compute_indicators
from app.services.live_signals import WARMUP_BUFFER, WARMUP_MULTIPLIER, evaluate_live_signal
from app.tests.conftest import FakeSupabase, _patch_db

SECRET = "super-secret-bot-token"
AUTH = {"X-Bot-Token": SECRET}
# Deterministic throwaway key (never used anywhere real) and the address it derives.
TEST_KEY = "0x" + "11" * 32
TEST_ACCOUNT = "0x" + "ab" * 20

HOUR_MS = 3_600_000


# ── Fixtures & helpers ───────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def secret(monkeypatch):
    """A configured BOT_API_SECRET, which also seeds the credential vault."""
    monkeypatch.setattr(settings, "bot_api_secret", SECRET)
    return SECRET


@pytest.fixture
def store():
    return bot_store.get_store()


def candles(closes, start="2024-01-01", freq="1h"):
    """OHLCV frame from an explicit close series (tight, deterministic bars)."""
    opens = [closes[0]] + list(closes[:-1])
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=len(closes), freq=freq, tz="UTC"),
        "open": opens,
        "high": [max(o, c) * 1.0005 for o, c in zip(opens, closes)],
        "low": [min(o, c) * 0.9995 for o, c in zip(opens, closes)],
        "close": list(closes),
        "volume": [100.0] * len(closes),
    })


def config(**overrides) -> StrategyConfigInput:
    base = {"timeframe": "1h", "exchange": "hyperliquid", "initial_balance": 1000.0}
    base.update(overrides)
    return StrategyConfigInput.model_validate(base)


def rule(indicator="price", comparator="<", value=100.0, delta_pct=0.0, **params):
    return {"indicator": indicator, "comparator": comparator, "value": value,
            "params": params, "delta_pct": delta_pct}


def recent_candles(closes, freq="8h"):
    """Candle series whose last bar is the one that *just* closed in real wall-clock time.

    The execution monitor compares stored timestamps (``created_at``, order rows) against candle
    opens, so its tests need candles that live on the same clock the store writes with.
    """
    step = pd.Timedelta(freq)
    last_open = pd.Timestamp.now(tz="UTC").floor(step) - step
    return candles(closes, start=(last_open - step * (len(closes) - 1)).isoformat(), freq=freq)


def iso_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def last_ms(df) -> int:
    return int(df["timestamp"].iloc[-1].value // 1_000_000)


def candle_ms(df, i: int) -> int:
    """Open of candle ``i`` in epoch ms."""
    return int(df["timestamp"].iloc[i].value // 1_000_000)


# Only the final candle dips below 100, so exactly one buy signal exists.
LONG_CLOSES = [200.0] * 299 + [90.0]
# Only the final candle rises above 150.
SHORT_CLOSES = [100.0] * 299 + [200.0]
# Candles 299..304 all sit below 100, so the buy rule can fire again after a cooldown.
COOLDOWN_CLOSES = [200.0] * 299 + [90.0] * 6


@pytest.fixture
def fake_price(monkeypatch):
    """Pin the paper broker's live price; return a setter so tests can move the market."""
    state = {"price": 200.0}
    monkeypatch.setattr(hyperliquid_client, "get_btc_mid_price", lambda network="mainnet": state["price"])
    return state


@pytest.fixture
def fake_candles(monkeypatch):
    """Serve a controllable candle series to the bot runner."""
    state = {"df": candles(LONG_CLOSES)}

    def fake_get_btc_data(timeframe="1h", lookback_days=365, start_date=None, end_date=None):
        return state["df"]

    monkeypatch.setattr(bot_runner, "get_btc_data", fake_get_btc_data)
    return state


# ── Fail-closed authentication ───────────────────────────────────────────────

def test_status_is_public_and_leaks_nothing(client):
    resp = client.get("/bots/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["auth_required"] is True
    assert body["auth_configured"] is False
    assert body["authenticated"] is False
    assert body["runner_alive"] is False
    assert body["active_bots_count"] == 0
    assert body["env_wallets"] == {"testnet": False, "mainnet": False}
    assert body["storage_backend"] == "sqlite"
    assert body["admin_unlocked"] is False and body["auth_method"] is None
    # Only booleans, counts and names — never a secret or an address.
    assert set(body) == {
        "auth_required", "auth_configured", "authenticated", "insecure_local_allowed",
        "admin_unlocked", "auth_method",
        "runner_alive", "active_bots_count", "env_wallets", "storage_backend", "poll_interval_sec",
    }


def test_status_reports_authentication(client, secret):
    assert client.get("/bots/status").json()["authenticated"] is False
    body = client.get("/bots/status", headers=AUTH).json()
    assert body["authenticated"] is True and body["auth_configured"] is True


def test_mutations_fail_closed_without_a_secret(client):
    payload = {"name": "x", "strategy_config": config().model_dump()}
    for method, url, kwargs in (
        ("post", "/bots/", {"json": payload}),
        ("get", "/bots/", {}),
        ("get", "/bots/wallet", {}),
        ("post", "/bots/kill-all", {}),
    ):
        resp = getattr(client, method)(url, **kwargs)
        assert resp.status_code == 503, (url, resp.text)
        assert "BOT_API_SECRET" in resp.json()["detail"]


def test_wrong_token_is_rejected(client, secret):
    resp = client.post("/bots/", headers={"X-Bot-Token": "nope"},
                       json={"name": "x", "strategy_config": config().model_dump()})
    assert resp.status_code == 401
    assert client.get("/bots/", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_bearer_token_is_accepted(client, secret):
    assert client.get("/bots/", headers={"Authorization": f"Bearer {SECRET}"}).status_code == 200


def test_insecure_local_unlocks_paper_only(client, monkeypatch):
    monkeypatch.setattr(settings, "bot_allow_local_insecure", True)

    paper = client.post("/bots/", json={"name": "paper", "strategy_config": config().model_dump()})
    assert paper.status_code == 200 and paper.json()["mode"] == "paper"

    for mode, extra in (("testnet", {}), ("mainnet", {"confirm_mainnet": True})):
        resp = client.post("/bots/", json={
            "name": mode, "mode": mode, "strategy_config": config().model_dump(), **extra,
        })
        assert resp.status_code == 503, resp.text
        assert "BOT_API_SECRET" in resp.json()["detail"]

    # Nor may it store a live private key.
    wallet = client.put("/bots/wallet", json={
        "network": "testnet", "account_address": TEST_ACCOUNT, "api_private_key": TEST_KEY,
    })
    assert wallet.status_code == 503


def test_insecure_local_cannot_start_a_live_bot(client, monkeypatch, store):
    """A paper bot switched to a live mode out-of-band still cannot be started or ticked."""
    monkeypatch.setattr(settings, "bot_allow_local_insecure", True)
    bot = client.post("/bots/", json={"name": "p", "strategy_config": config().model_dump()}).json()
    store.update_bot(bot["id"], {"mode": "mainnet"})

    assert client.post(f"/bots/{bot['id']}/start", json={"confirm_mainnet": True}).status_code == 503
    assert client.post(f"/bots/{bot['id']}/tick").status_code == 503


# ── Credential vault ─────────────────────────────────────────────────────────

def test_fernet_key_uses_a_valid_key_and_derives_otherwise():
    from cryptography.fernet import Fernet

    generated = Fernet.generate_key()
    assert bot_crypto.fernet_key(generated.decode()) == generated

    derived = bot_crypto.fernet_key("a passphrase")
    assert derived != b"a passphrase" and len(derived) == 44   # 32 bytes, urlsafe-b64
    assert Fernet(derived).decrypt(Fernet(derived).encrypt(b"ok")) == b"ok"
    assert bot_crypto.fernet_key("a passphrase") == derived  # deterministic


def test_vault_round_trip(secret):
    blob = bot_crypto.encrypt_private_key(TEST_KEY)
    assert TEST_KEY not in blob
    assert bot_crypto.decrypt_private_key(blob) == TEST_KEY


def test_vault_rejects_a_rotated_key(secret, monkeypatch):
    blob = bot_crypto.encrypt_private_key(TEST_KEY)
    monkeypatch.setattr(settings, "bot_encryption_key", "a completely different key")
    with pytest.raises(bot_crypto.CredentialError) as exc:
        bot_crypto.decrypt_private_key(blob)
    assert "BOT_ENCRYPTION_KEY" in str(exc.value)


def test_vault_is_unavailable_without_a_seed():
    with pytest.raises(bot_crypto.VaultNotConfigured):
        bot_crypto.encrypt_private_key(TEST_KEY)


@pytest.mark.parametrize("address", ["", "0x123", "zz" * 20, "ab" * 20])
def test_invalid_addresses_are_rejected(address):
    with pytest.raises(bot_crypto.CredentialError):
        bot_crypto.normalize_address(address)


@pytest.mark.parametrize("key", ["", "0x1234", "zz" * 32, "0x" + "00" * 32])
def test_invalid_private_keys_are_rejected(key):
    with pytest.raises(bot_crypto.CredentialError) as exc:
        bot_crypto.validate_private_key(key)
    assert not key or key not in str(exc.value)  # the rejected material never echoes back


def test_valid_private_key_derives_its_agent_address():
    normalized, agent = bot_crypto.validate_private_key(TEST_KEY.removeprefix("0x"))
    assert normalized == TEST_KEY
    assert agent.startswith("0x") and len(agent) == 42


def test_mask_address():
    assert bot_crypto.mask_address("0x" + "ab" * 20) == "0xabab…abab"
    assert bot_crypto.mask_address(None) is None


def test_wallet_endpoints_never_return_the_private_key(client, secret, caplog):
    caplog.set_level(logging.DEBUG)
    saved = client.put("/bots/wallet", headers=AUTH, json={
        "network": "testnet", "account_address": TEST_ACCOUNT, "api_private_key": TEST_KEY,
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["testnet"]["configured"] is True
    assert body["testnet"]["source"] == "vault"
    assert body["testnet"]["account_address_masked"] == "0xabab…abab"
    assert body["testnet"]["agent_address_masked"].startswith("0x")
    assert body["mainnet"]["configured"] is False and body["mainnet"]["source"] == "none"

    bodies = [saved.text, client.get("/bots/wallet", headers=AUTH).text,
              client.get("/bots/status").text]
    for text in bodies:
        assert TEST_KEY not in text and TEST_KEY.removeprefix("0x") not in text
        assert TEST_ACCOUNT not in text  # even the account address is only ever masked
    assert TEST_KEY not in caplog.text and TEST_KEY.removeprefix("0x") not in caplog.text

    # ...and the stored blob really is encrypted.
    record = bot_store.get_store().get_wallet("testnet")
    assert TEST_KEY not in record["encrypted_key"]
    assert bot_crypto.decrypt_private_key(record["encrypted_key"]) == TEST_KEY

    assert client.delete("/bots/wallet/testnet", headers=AUTH).json()["testnet"]["configured"] is False


def test_wallet_save_rejects_bad_credentials(client, secret):
    resp = client.put("/bots/wallet", headers=AUTH, json={
        "network": "testnet", "account_address": "0x" + "zz" * 20, "api_private_key": TEST_KEY,
    })
    assert resp.status_code in (400, 422)
    assert TEST_KEY not in resp.text


def test_mainnet_wallet_needs_confirmation(client, secret):
    resp = client.put("/bots/wallet", headers=AUTH, json={
        "network": "mainnet", "account_address": TEST_ACCOUNT, "api_private_key": TEST_KEY,
    })
    assert resp.status_code == 422
    assert TEST_KEY not in resp.text


def test_env_wallet_wins_over_the_vault(client, secret, monkeypatch):
    client.put("/bots/wallet", headers=AUTH, json={
        "network": "testnet", "account_address": TEST_ACCOUNT, "api_private_key": TEST_KEY,
    })
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", "0x" + "cd" * 20)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", "0x" + "22" * 32)

    body = client.get("/bots/wallet", headers=AUTH).json()
    assert body["testnet"]["source"] == "env"
    assert body["testnet"]["account_address_masked"] == "0xcdcd…cdcd"
    assert client.get("/bots/status").json()["env_wallets"] == {"testnet": True, "mainnet": False}

    creds = bot_runner.credentials_for("testnet")
    assert creds.source == "env" and creds.private_key == "0x" + "22" * 32


# ── Live signals ─────────────────────────────────────────────────────────────

def test_only_closed_candles_are_evaluated():
    """The forming candle would fire a buy; it must be ignored until it closes."""
    df = candles([200.0] * 300 + [90.0])
    cfg = config(buy_rules=[rule(value=100.0)])
    forming_ms = last_ms(df)

    mid_candle = forming_ms + HOUR_MS // 2
    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=mid_candle)
    assert decision.action == "hold" and decision.reason == "no_signal"
    assert decision.closed_candle_ms == forming_ms - HOUR_MS

    closed = forming_ms + HOUR_MS
    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=closed)
    assert decision.action == "open_long" and decision.reason == "buy_rule"
    assert decision.closed_candle_ms == forming_ms


def test_long_entry_matches_the_backtester():
    df = candles(LONG_CLOSES)
    cfg = config(buy_rules=[rule(value=100.0)], sell_rules=[rule(comparator=">", value=1000.0)])

    decision = evaluate_live_signal(df, cfg, None, None, None, None,
                                    now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "open_long" and decision.reason == "buy_rule"
    assert decision.reference_price == pytest.approx(90.0)

    # The backtester, given the same closed candles, opens the same long on the same candle.
    output = run_backtest(df, cfg)
    assert len(output.result.trades) == 1
    trade = output.result.trades[0]
    assert trade.side == "long" and trade.entry_price == pytest.approx(90.0)
    assert trade.entry_date == df["timestamp"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ")


def test_short_entry_matches_the_backtester():
    df = candles(SHORT_CLOSES)
    cfg = config(direction="short", short_rules=[rule(comparator=">", value=150.0)],
                 cover_rules=[rule(comparator="<", value=10.0)])

    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "open_short" and decision.reason == "short_rule"

    output = run_backtest(df, cfg)
    assert len(output.result.trades) == 1 and output.result.trades[0].side == "short"
    assert output.result.trades[0].entry_price == pytest.approx(200.0)


def test_flip_long_to_short_without_exit_rules():
    """With no sell rules of its own, the opposite entry *is* the long's exit."""
    df = candles(SHORT_CLOSES)
    cfg = config(direction="both", buy_rules=[rule(value=1.0)],
                 short_rules=[rule(comparator=">", value=150.0)])

    decision = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, None,
                                    now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "flip_long_to_short" and decision.reason == "short_rule"


def test_flip_after_a_rule_exit_keeps_the_exit_reason():
    df = candles(SHORT_CLOSES)
    cfg = config(direction="both", buy_rules=[rule(value=1.0)],
                 sell_rules=[rule(comparator=">", value=150.0)],
                 short_rules=[rule(comparator=">", value=150.0)])
    decision = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, None,
                                    now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "flip_long_to_short" and decision.reason == "sell_rule"


def test_exit_rule_without_a_flip_just_closes():
    df = candles(SHORT_CLOSES)
    cfg = config(buy_rules=[rule(value=1.0)], sell_rules=[rule(comparator=">", value=150.0)])
    decision = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, None,
                                    now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "close_long" and decision.reason == "sell_rule"


def test_flip_short_to_long():
    df = candles(LONG_CLOSES)
    cfg = config(direction="both", buy_rules=[rule(value=100.0)],
                 short_rules=[rule(comparator=">", value=10_000.0)])
    decision = evaluate_live_signal(df, cfg, "short", 200.0, 200.0, None,
                                    now_ms=last_ms(df) + HOUR_MS)
    assert decision.action == "flip_short_to_long" and decision.reason == "buy_rule"


def test_last_candle_ms_enforces_idempotency():
    df = candles(LONG_CLOSES)
    cfg = config(buy_rules=[rule(value=100.0)])
    now_ms = last_ms(df) + HOUR_MS

    first = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now_ms)
    assert first.action == "open_long"

    second = evaluate_live_signal(df, cfg, None, None, None, first.closed_candle_ms, now_ms=now_ms)
    assert second.action == "hold" and second.reason == "already_evaluated"
    # An older recorded candle does not block a newer one.
    third = evaluate_live_signal(df, cfg, None, None, None,
                                 first.closed_candle_ms - HOUR_MS, now_ms=now_ms)
    assert third.action == "open_long"


def test_protective_stops_run_even_on_an_already_evaluated_candle():
    df = candles(LONG_CLOSES)
    cfg = config(buy_rules=[rule(value=1.0)], stop_loss_pct=5.0)
    now_ms = last_ms(df) + HOUR_MS
    closed = last_ms(df)

    safe = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, closed, live_price=96.0, now_ms=now_ms)
    assert safe.action == "hold" and safe.reason == "already_evaluated"

    stopped = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, closed, live_price=94.0,
                                   now_ms=now_ms)
    assert stopped.action == "close_long" and stopped.reason == "stop_loss"
    assert stopped.stop_loss_price == pytest.approx(95.0)


@pytest.mark.parametrize(
    "overrides, side, entry, watermark, price, expected",
    [
        ({"stop_loss_pct": 5.0}, "long", 100.0, 100.0, 94.0, "stop_loss"),
        ({"stop_loss_pct": 5.0}, "short", 100.0, 100.0, 106.0, "stop_loss"),
        ({"take_profit_pct": 10.0}, "long", 100.0, 100.0, 111.0, "take_profit"),
        ({"take_profit_pct": 10.0}, "short", 100.0, 100.0, 89.0, "take_profit"),
        ({"trailing_stop_pct": 5.0}, "long", 100.0, 120.0, 113.0, "trailing_stop"),
        ({"trailing_stop_pct": 5.0}, "short", 100.0, 80.0, 85.0, "trailing_stop"),
        ({"leverage": 20.0}, "long", 100.0, 100.0, 95.0, "liquidation"),
        ({"leverage": 20.0}, "short", 100.0, 100.0, 105.0, "liquidation"),
        ({"max_drawdown_pct": 20.0}, "long", 100.0, 100.0, 79.0, "max_drawdown"),
    ],
)
def test_every_protective_exit(overrides, side, entry, watermark, price, expected):
    cfg = config(**overrides)
    assert live_signals.protective_exit_reason(cfg, side, entry, watermark, price) == expected


def test_protective_exits_stay_quiet_inside_their_levels():
    cfg = config(stop_loss_pct=5.0, take_profit_pct=10.0, trailing_stop_pct=50.0)
    assert live_signals.protective_exit_reason(cfg, "long", 100.0, 100.0, 100.0) is None


def test_watermark_only_advances_with_observed_prices():
    df = candles(LONG_CLOSES)
    cfg = config(buy_rules=[rule(value=1.0)], trailing_stop_pct=5.0)
    decision = evaluate_live_signal(df, cfg, "long", 100.0, 110.0, last_ms(df),
                                    live_price=130.0, now_ms=last_ms(df) + HOUR_MS)
    assert decision.updated_watermark == pytest.approx(130.0)

    decision = evaluate_live_signal(df, cfg, "long", 100.0, 140.0, last_ms(df),
                                    live_price=130.0, now_ms=last_ms(df) + HOUR_MS)
    assert decision.updated_watermark == pytest.approx(140.0)  # never walks backwards


def test_watermark_catches_up_on_post_entry_closed_candles():
    """A spike the 15 s price poll never saw still arms the profit lock, once it is a closed bar."""
    df = candles([100.0] * 302)
    df.loc[299, "high"] = 150.0   # the entry candle's own wick: half of it printed pre-fill
    df.loc[300, "high"] = 112.0   # a +12% spike while this process was offline
    cfg = config(buy_rules=[rule(value=1.0)], breakeven_trigger_pct=5.0, breakeven_offset_pct=2.0)
    now_ms = candle_ms(df, 301) + HOUR_MS          # candles 0..301 are all closed
    last_closed = candle_ms(df, 301)

    caught_up = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, last_closed, live_price=103.0,
                                     now_ms=now_ms, entry_time_ms=candle_ms(df, 299))
    assert caught_up.action == "hold"
    assert caught_up.updated_watermark == pytest.approx(112.0)   # never 150: that is the entry bar
    assert caught_up.breakeven_armed is True
    assert caught_up.breakeven_stop_price == pytest.approx(102.0)
    assert caught_up.effective_stop_price == pytest.approx(102.0)

    # Without an entry time the bot only knows the prices it actually polled, and stays unarmed.
    blind = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, last_closed, live_price=103.0,
                                 now_ms=now_ms)
    assert blind.updated_watermark == pytest.approx(103.0)
    assert blind.breakeven_armed is False and blind.breakeven_stop_price is None

    # An entry on the *latest* closed candle has no post-entry candle at all, so the 150 wick of
    # candle 299 — and every other historical wick — is still never used.
    fresh = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, last_closed, live_price=103.0,
                                 now_ms=now_ms, entry_time_ms=last_closed)
    assert fresh.updated_watermark == pytest.approx(103.0)
    assert fresh.breakeven_armed is False


def test_a_filtered_out_crossing_is_spent_not_left_armed():
    """``backtester.try_entry`` *syncs* a gated-out side; the live state machine must match.

    SMA(10) crosses above 150 on candle 301, but the entry's own ``price < 300`` rule and the
    filter both reject that candle. One candle later the price has come back down and everything
    except the crossing itself agrees — a crossing left armed would fire a trade the backtest
    never took.
    """
    df = candles([100.0] * 300 + [400.0, 400.0, 100.0])
    cfg = config(
        buy_rules=[rule("sma", "crosses_above", 150.0, period=10), rule(value=300.0)],
        filters=[rule(value=120.0)],
    )
    snapshot = evaluate_live_signal(df, cfg, None, None, None, None,
                                    now_ms=candle_ms(df, 301) + HOUR_MS)
    assert snapshot.action == "hold" and snapshot.reason == "no_signal"
    assert snapshot.indicators_snapshot["sma_10"] == pytest.approx(160.0)

    later = evaluate_live_signal(df, cfg, None, None, None, None,
                                 now_ms=candle_ms(df, 302) + HOUR_MS)
    assert later.action == "hold" and later.reason == "no_signal"

    # The backtester, over exactly the same candles, also takes nothing.
    warmed = compute_indicators(df.copy(), list(cfg.buy_rules) + list(cfg.filters))
    assert run_backtest(warmed, cfg).result.total_trades == 0


def test_indicator_snapshot_and_warmup():
    df = candles([100.0 + i for i in range(400)])
    cfg = config(buy_rules=[rule("rsi", "<", 30.0, period=14)],
                 filters=[rule("ema", ">", 10.0, period=200)])
    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=last_ms(df) + HOUR_MS)
    assert decision.indicators_snapshot["rsi_14"] > 50
    assert "ema_200" in decision.indicators_snapshot
    assert decision.indicators_snapshot["price"] == pytest.approx(499.0)
    # An EMA only converges on its true value, so warm-up is 3x the slowest period plus a buffer.
    assert live_signals.required_warmup_candles(cfg) == 650
    assert live_signals.required_warmup_candles(
        config(filters=[rule("ema", ">", 10.0, period=400)])) == 1250


# ── Live signals: multi-timeframe parity (engine v5) ─────────────────────────

def daily_filter(value=150.0, comparator=">"):
    """``[1D] Price > 150`` — a filter that reads only the last *closed* daily close."""
    return {"indicator": "price", "comparator": comparator, "value": value,
            "params": {}, "delta_pct": 0.0, "timeframe": "1d"}


def mtf_config(daily_closes, monkeypatch, **overrides):
    """A 1h strategy gated by a daily filter, with the daily candles served from memory."""
    from app.services import indicators as ind

    daily = candles(daily_closes, freq="1D")
    monkeypatch.setattr(ind, "get_market_data", lambda *_a, **_k: daily.copy())
    return config(
        buy_rules=[rule(value=100.0)],
        sell_rules=[rule(comparator=">", value=1000.0)],
        filters=[daily_filter()],
        **overrides,
    )


def test_live_signal_evaluates_mtf_rules_in_parity_with_the_backtester(monkeypatch):
    """A 1h bot gated by a daily filter must decide exactly what a backtest decides.

    The 300 hourly candles end at 2024-01-13 12:00, so the daily candle for Jan 13 is still
    forming. The gate therefore reads Jan 12's close (200 > 150) and the long is allowed.
    """
    from app.services import indicators as ind
    from app.services.live_signals import closed_candles

    cfg = mtf_config([200.0] * 12 + [100.0], monkeypatch)
    df = candles(LONG_CLOSES)
    now_ms = last_ms(df) + HOUR_MS

    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now_ms)
    assert decision.action == "open_long" and decision.reason == "buy_rule"
    # The daily series the gate read is exposed for the UI, suffixed with its timeframe.
    assert decision.indicators_snapshot["close@1d"] == pytest.approx(200.0)

    # The backtester, over exactly the same closed candles and the same alignment, agrees.
    rules = list(cfg.buy_rules) + list(cfg.sell_rules) + list(cfg.filters)
    closed_df, _times = closed_candles(df, cfg.timeframe, now_ms)
    warmed = ind.compute_mtf_indicators(closed_df.copy(), rules, "BTC", cfg.timeframe,
                                        now_ms=now_ms)
    (trade,) = run_backtest(warmed, cfg).result.trades
    assert trade.side == "long" and trade.entry_price == pytest.approx(90.0)
    assert trade.entry_date == df["timestamp"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_daily_filter_blocks_a_live_entry(monkeypatch):
    """The same hourly signal, with the daily gate shut, must not trade."""
    from app.services import indicators as ind
    from app.services.live_signals import closed_candles

    cfg = mtf_config([100.0] * 13, monkeypatch)
    df = candles(LONG_CLOSES)
    now_ms = last_ms(df) + HOUR_MS

    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now_ms)
    assert decision.action == "hold" and decision.reason == "no_signal"

    rules = list(cfg.buy_rules) + list(cfg.sell_rules) + list(cfg.filters)
    closed_df, _times = closed_candles(df, cfg.timeframe, now_ms)
    warmed = ind.compute_mtf_indicators(closed_df.copy(), rules, "BTC", cfg.timeframe,
                                        now_ms=now_ms)
    assert run_backtest(warmed, cfg).result.total_trades == 0


def test_a_live_mtf_filter_never_reads_the_forming_daily_candle(monkeypatch):
    """Jan 13 closes at 500 — far above the gate — but that day has not closed yet.

    The bot may only read Jan 12's close of 100, which keeps the gate shut. Reading the forming
    day instead would open a position the backtest could never have taken.
    """
    cfg = mtf_config([200.0] * 11 + [100.0, 500.0], monkeypatch)
    df = candles(LONG_CLOSES)
    now_ms = last_ms(df) + HOUR_MS

    decision = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now_ms)
    assert decision.action == "hold" and decision.reason == "no_signal"
    assert decision.indicators_snapshot["close@1d"] == pytest.approx(100.0)


def test_evaluation_requires_a_closed_candle():
    df = candles([100.0, 101.0])
    with pytest.raises(ValueError):
        evaluate_live_signal(df, config(), None, None, None, None, now_ms=0)


# The two flagship 2x bot presets, mirrored from ``frontend/src/lib/templates.ts``. Both beat BTC
# Buy & Hold 9/9 years (2018-2026); they differ in timeframe, band width and profit-lock distance.
PROFIT_LOCK_FLAGSHIPS = {
    "8h": dict(timeframe="8h", trend_period=105, regime_period=60, buy_delta=1.0, sell_delta=1.0,
               drawdown_period=120, stop_loss_pct=22.0, breakeven_trigger_pct=5.0,
               breakeven_offset_pct=2.0, cooldown_candles=6, warmup=410, min_lookback_days=137),
    "4h": dict(timeframe="4h", trend_period=220, regime_period=100, buy_delta=4.0, sell_delta=2.0,
               drawdown_period=240, stop_loss_pct=18.0, breakeven_trigger_pct=7.0,
               breakeven_offset_pct=2.0, cooldown_candles=3, warmup=770, min_lookback_days=129),
}


def flagship_config(preset: dict) -> StrategyConfigInput:
    return config(
        timeframe=preset["timeframe"],
        direction="both",
        leverage=2.0,
        buy_rules=[rule("price", ">", f"ema_{preset['trend_period']}", delta_pct=preset["buy_delta"])],
        sell_rules=[rule("price", "<", f"ema_{preset['trend_period']}", delta_pct=preset["sell_delta"])],
        short_rules=[rule("price", "<", f"ema_{preset['regime_period']}", delta_pct=1.0)],
        cover_rules=[rule("price", ">", f"ema_{preset['regime_period']}", delta_pct=1.0)],
        short_filters=[rule("drawdown", ">", 30.0, period=preset["drawdown_period"])],
        stop_loss_pct=preset["stop_loss_pct"],
        breakeven_trigger_pct=preset["breakeven_trigger_pct"],
        breakeven_offset_pct=preset["breakeven_offset_pct"],
        cooldown_candles=preset["cooldown_candles"],
    )


@pytest.mark.parametrize("key", list(PROFIT_LOCK_FLAGSHIPS))
def test_profit_lock_flagship_warmup_and_live_signals(key):
    """Both flagship Profit-Lock presets, end to end on synthetic candles.

    The drawdown gate is what makes these long-biased strategies rather than trend flippers: a
    long exits on any break of the trend EMA, but a short only opens once price is also more than
    30% below the 40-day high, so ordinary pullbacks sit in cash. The profit-lock stop then turns
    a long that already ran into a trade that can no longer give the gain back.
    """
    preset = PROFIT_LOCK_FLAGSHIPS[key]
    cfg = flagship_config(preset)
    # The 40-day drawdown window is the slowest indicator, so warm-up is driven by it.
    assert preset["drawdown_period"] * WARMUP_MULTIPLIER + WARMUP_BUFFER == preset["warmup"]
    assert live_signals.required_warmup_candles(cfg) == preset["warmup"]
    assert bot_runner.lookback_days(cfg) >= preset["min_lookback_days"]

    def ramp(start, end, n):
        return [start + (end - start) * (i + 1) / n for i in range(n)]

    # 300 flat candles seed the trend EMA at ~100, then a rally, a mild dip, and a deep bear leg.
    df = candles(
        [100.0] * 300 + ramp(100.0, 112.0, 20) + ramp(112.0, 95.2, 20) + ramp(95.2, 69.4, 60),
        freq=preset["timeframe"],
    )
    tf_ms = int(preset["timeframe"].removesuffix("h")) * HOUR_MS
    drawdown_col = f"drawdown_{preset['drawdown_period']}"
    sl_frac = preset["stop_loss_pct"] / 100.0

    def at(index: int, side=None, entry=None):
        """Evaluate as of the close of candle ``index`` (everything after it is still unseen)."""
        return evaluate_live_signal(df, cfg, side, entry, entry, None,
                                    now_ms=candle_ms(df, index) + tf_ms)

    # 1. Rally: price clears the trend EMA by more than the entry buffer, so the long opens.
    opened = at(319)
    assert opened.action == "open_long" and opened.reason == "buy_rule"
    assert opened.reference_price == pytest.approx(112.0)
    assert opened.stop_loss_price == pytest.approx(112.0 * (1 - sl_frac))

    # 2. Mild dip: the long exits on the trend-EMA break but does *not* flip, because the 40-day
    #    drawdown is only ~15% and the short's gate needs more than 30%.
    dipped = at(339, side="long", entry=112.0)
    assert dipped.action == "close_long" and dipped.reason == "sell_rule"
    assert dipped.indicators_snapshot[drawdown_col] < 30.0

    # 3. The profit-lock stop is armed off the watermark, not the close: once the long has run
    #    past the trigger it can only exit at or above the locked level.
    entry = 112.0
    armed_watermark = entry * (1 + preset["breakeven_trigger_pct"] / 100.0)
    locked = entry * (1 + preset["breakeven_offset_pct"] / 100.0)
    assert live_signals.protective_exit_reason(
        cfg, "long", entry, armed_watermark, locked - 0.01) == "breakeven_stop"
    assert live_signals.protective_exit_reason(
        cfg, "long", entry, armed_watermark, locked + 0.01) is None
    # Below the trigger the stop does not exist yet, so the same price is simply held.
    assert live_signals.protective_exit_reason(
        cfg, "long", entry, armed_watermark - 0.01, locked - 0.01) is None

    # 4. Bear leg: more than 35% off the 40-day high opens the short at an inverted stop.
    shorted = at(399)
    assert shorted.action == "open_short" and shorted.reason == "short_rule"
    assert shorted.reference_price == pytest.approx(69.4)
    assert shorted.stop_loss_price == pytest.approx(69.4 * (1 + sl_frac))
    snapshot = shorted.indicators_snapshot
    assert snapshot[drawdown_col] > 35.0
    assert snapshot[f"ema_{preset['regime_period']}"] > 69.4
    assert snapshot[f"ema_{preset['trend_period']}"] > 69.4


# ── Cooldown parity with the backtester ──────────────────────────────────────

def test_live_cooldown_blocks_reentry_and_unlocks_on_exact_candle():
    """``backtester.can_open``: ``i - last_exit_index > cooldown``, not ``>=``."""
    df = candles(LONG_CLOSES)
    cfg = config(buy_rules=[rule(value=100.0)], cooldown_candles=3)
    now_ms = last_ms(df) + HOUR_MS
    exit_candle = last_ms(df)

    # Nothing has ever exited, so there is nothing to wait for.
    assert evaluate_live_signal(df, cfg, None, None, None, None,
                                now_ms=now_ms).action == "open_long"

    for elapsed in range(4):                     # elapsed <= cooldown stays blocked
        remaining = 3 - elapsed + 1
        decision = evaluate_live_signal(
            df, cfg, None, None, None, None, now_ms=now_ms,
            last_exit_candle_ms=exit_candle - elapsed * HOUR_MS,
        )
        assert decision.action == "hold", elapsed
        assert decision.reason == (
            f"cooldown ({remaining} candle{'s' if remaining != 1 else ''} left)"
        ), elapsed

    unlocked = evaluate_live_signal(
        df, cfg, None, None, None, None, now_ms=now_ms,
        last_exit_candle_ms=exit_candle - 4 * HOUR_MS,
    )
    assert unlocked.action == "open_long" and unlocked.reason == "buy_rule"

    # A cooldown of 0 never blocks, whatever the recorded exit candle is.
    free = config(buy_rules=[rule(value=100.0)], cooldown_candles=0)
    assert evaluate_live_signal(df, free, None, None, None, None, now_ms=now_ms,
                                last_exit_candle_ms=exit_candle).action == "open_long"


def test_live_cooldown_prevents_same_candle_flip():
    """``close_position`` sets ``last_exit_index = i``, so a cooldown kills the same-candle flip."""
    df = candles(SHORT_CLOSES)
    now_ms = last_ms(df) + HOUR_MS
    with_exit = dict(direction="both", buy_rules=[rule(value=1.0)],
                     sell_rules=[rule(comparator=">", value=150.0)],
                     short_rules=[rule(comparator=">", value=150.0)])

    flipped = evaluate_live_signal(df, config(**with_exit), "long", 100.0, 100.0, None,
                                   now_ms=now_ms)
    assert flipped.action == "flip_long_to_short" and flipped.reason == "sell_rule"

    cooled = evaluate_live_signal(df, config(**with_exit, cooldown_candles=1), "long", 100.0,
                                  100.0, None, now_ms=now_ms)
    assert cooled.action == "close_long" and cooled.reason == "sell_rule"

    # Same for the reversal that *is* the exit, with no sell rules of its own.
    no_exit = dict(direction="both", buy_rules=[rule(value=1.0)],
                   short_rules=[rule(comparator=">", value=150.0)])
    assert evaluate_live_signal(df, config(**no_exit), "long", 100.0, 100.0, None,
                                now_ms=now_ms).action == "flip_long_to_short"
    gated = evaluate_live_signal(df, config(**no_exit, cooldown_candles=1), "long", 100.0, 100.0,
                                 None, now_ms=now_ms)
    assert gated.action == "close_long" and gated.reason == "short_rule"


# ── Paper broker ─────────────────────────────────────────────────────────────

def test_paper_broker_accounting():
    broker = PaperBroker(cash_usd=1000.0, price_fn=lambda: 50_000.0)
    result = broker.open_position("long", margin_usd=1000.0, leverage=2.0,
                                  max_position_usd=10_000.0, slippage_pct=0.5)
    assert result.size_btc == pytest.approx(0.04)          # 2000 / 50000
    assert result.notional_usd == pytest.approx(2000.0)
    assert result.fee_usd == pytest.approx(2000.0 * 0.00035)
    assert broker.cash_usd == pytest.approx(0.0)
    assert broker.position.liquidation_price == pytest.approx(50_000 * (1 - 0.995 / 2))

    broker._price_fn = lambda: 55_000.0                     # +10% on a 2x long = +20% on margin
    snapshot = broker.get_account_snapshot()
    assert snapshot.position.unrealized_pnl_usd == pytest.approx(200.0)

    closed = broker.close_position(0.5)
    assert closed.realized_pnl_usd == pytest.approx(
        200.0 - 2000 * 0.00035 - 0.04 * 55_000 * 0.00035, abs=0.01)
    assert broker.position is None and broker.cash_usd > 1000.0


def test_paper_broker_enforces_the_position_cap_and_minimum():
    broker = PaperBroker(cash_usd=10_000.0, price_fn=lambda: 50_000.0)
    result = broker.open_position("short", margin_usd=10_000.0, leverage=10.0,
                                  max_position_usd=3_000.0, slippage_pct=0.5)
    assert result.notional_usd == pytest.approx(3_000.0)
    assert broker.cash_usd == pytest.approx(9_700.0)        # only 300 of margin was needed at 10x

    tiny = PaperBroker(cash_usd=5.0, price_fn=lambda: 50_000.0)
    with pytest.raises(BrokerOrderError, match="minimum"):
        tiny.open_position("long", 5.0, 1.0, 1_000.0, 0.5)


def test_paper_broker_liquidation_floors_at_zero():
    broker = PaperBroker(cash_usd=1000.0, price_fn=lambda: 100.0)
    broker.open_position("long", 1000.0, 20.0, 1e9, 0.5)
    broker._price_fn = lambda: 50.0                         # a 50% crash at 20x
    result = broker.close_position(0.5)
    assert result.realized_pnl_usd == pytest.approx(-1000.0, abs=1.0)
    assert broker.cash_usd == pytest.approx(0.0, abs=1.0)   # isolated margin, nothing more


# ── Hyperliquid broker (mocked SDK) ──────────────────────────────────────────

def fill(size, price, oid=1):
    return {"status": "ok", "response": {"data": {"statuses": [
        {"filled": {"oid": oid, "totalSz": str(size), "avgPx": str(price)}}]}}}


class FakeInfo:
    def __init__(self, base_url=None, skip_ws=True, *args, **kwargs):
        self.base_url = base_url
        self.orders = [{"coin": "BTC", "oid": 77}, {"coin": "ETH", "oid": 88}]
        self.position = None

    def meta(self):
        return {"universe": [{"name": "ETH", "szDecimals": 4}, {"name": "BTC", "szDecimals": 5}]}

    def all_mids(self):
        return {"BTC": "50000.0"}

    def user_state(self, address, dex=""):
        positions = []
        if self.position:
            positions = [{"position": {
                "coin": "BTC", "szi": self.position["szi"], "entryPx": "50000.0",
                "unrealizedPnl": self.position.get("pnl", "0"), "leverage": {"value": 5},
                "liquidationPx": "40000.0", "marginUsed": "200.0",
            }}]
        return {"marginSummary": {"accountValue": "1234.5"}, "withdrawable": "1000.0",
                "assetPositions": positions}

    def open_orders(self, address):
        return self.orders


class FakeExchange:
    def __init__(self, wallet=None, base_url=None, account_address=None, **kwargs):
        self.calls = []
        self.open_response = fill(0.02469, 50_000.0)
        self.close_response = fill(0.02469, 55_000.0, oid=2)
        self.order_response = {"status": "ok", "response": {"data": {"statuses": [{"resting": {"oid": 9}}]}}}

    def update_leverage(self, leverage, name, is_cross=True):
        self.calls.append(("update_leverage", leverage, name, is_cross))

    def market_open(self, name, is_buy, sz, px=None, slippage=0.05, **kwargs):
        self.calls.append(("market_open", name, is_buy, sz, slippage))
        if isinstance(self.open_response, Exception):
            raise self.open_response
        return self.open_response

    def market_close(self, coin, sz=None, px=None, slippage=0.05, **kwargs):
        self.calls.append(("market_close", coin, sz, slippage))
        return self.close_response

    def order(self, name, is_buy, sz, limit_px, order_type, reduce_only=False, **kwargs):
        self.calls.append(("order", name, is_buy, sz, limit_px, order_type, reduce_only))
        return self.order_response

    def cancel(self, name, oid):
        self.calls.append(("cancel", name, oid))
        return {"status": "ok"}


@pytest.fixture
def hl(monkeypatch):
    """A HyperliquidBroker wired to fake SDK clients."""
    info, exchange = FakeInfo(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    broker = HyperliquidBroker("testnet", TEST_ACCOUNT, TEST_KEY)
    return broker, info, exchange


def test_hyperliquid_uses_the_right_base_url():
    assert HyperliquidBroker("testnet", TEST_ACCOUNT, TEST_KEY).base_url.endswith("hyperliquid-testnet.xyz")
    assert HyperliquidBroker("mainnet", TEST_ACCOUNT, TEST_KEY).base_url == "https://api.hyperliquid.xyz"


def test_hyperliquid_sz_decimals_and_rounding(hl):
    broker, _, exchange = hl
    assert broker.get_btc_sz_decimals() == 5

    broker.open_position("long", margin_usd=1000.0, leverage=1.2345,
                         max_position_usd=1e9, slippage_pct=0.5)
    sent = next(c for c in exchange.calls if c[0] == "market_open")
    # 1000 * 1.2345 = 1234.5 notional / 50000, rounded to BTC's 5 lot decimals.
    assert sent[3] == pytest.approx(round(1234.5 / 50_000, 5))
    assert sent[3] == 0.02469


def test_hyperliquid_uses_isolated_leverage_capped_at_20(hl):
    broker, _, exchange = hl
    broker.open_position("long", 1000.0, 50.0, 1e9, 0.5)
    assert ("update_leverage", 20, "BTC", False) in exchange.calls


def test_hyperliquid_caps_the_notional(hl):
    broker, _, exchange = hl
    broker.open_position("long", margin_usd=10_000.0, leverage=10.0,
                         max_position_usd=3_000.0, slippage_pct=0.5)
    sent = next(c for c in exchange.calls if c[0] == "market_open")
    assert sent[3] == pytest.approx(0.06)  # 3000 / 50000, not 100000 / 50000


def test_hyperliquid_rejects_sub_minimum_notional(hl):
    broker, _, exchange = hl
    with pytest.raises(BrokerOrderError, match="minimum"):
        broker.open_position("long", margin_usd=5.0, leverage=1.0,
                             max_position_usd=1e9, slippage_pct=0.5)
    assert not any(c[0] == "market_open" for c in exchange.calls)  # never even submitted


def test_hyperliquid_places_native_sl_and_tp(hl):
    broker, _, exchange = hl
    broker.open_position("long", 1000.0, 1.0, 1e9, 0.5, sl_price=48_000.0, tp_price=55_000.0)
    triggers = [c for c in exchange.calls if c[0] == "order"]
    assert len(triggers) == 2
    for call, kind, price in zip(triggers, ("sl", "tp"), (48_000.0, 55_000.0)):
        _, name, is_buy, _sz, limit_px, order_type, reduce_only = call
        assert name == "BTC" and is_buy is False and reduce_only is True
        assert limit_px == pytest.approx(price)
        assert order_type == {"trigger": {"triggerPx": price, "isMarket": True, "tpsl": kind}}


def test_hyperliquid_native_sl_tp_anchors_to_actual_fill_price(hl):
    """The trigger hangs off the real average fill, never the stale mid the decision used."""
    broker, _, exchange = hl
    exchange.open_response = fill(0.02469, 49_000.0)    # filled $1,000 below the 50,000 mid
    broker.open_position("long", 1000.0, 1.0, 1e9, 0.5,
                         sl_price=48_500.0, tp_price=53_000.0, sl_pct=3.0, tp_pct=6.0)
    sl, tp = (c for c in exchange.calls if c[0] == "order")
    assert sl[4] == pytest.approx(49_000.0 * 0.97)      # not 50_000 * 0.97 == the sl_price given
    assert sl[4] != pytest.approx(48_500.0)
    assert tp[4] == pytest.approx(49_000.0 * 1.06)

    # A short's stop sits above its fill, and the explicit prices stay the fallback.
    exchange.calls.clear()
    broker.open_position("short", 1000.0, 1.0, 1e9, 0.5, sl_price=48_500.0, sl_pct=3.0)
    assert next(c for c in exchange.calls if c[0] == "order")[4] == pytest.approx(49_000.0 * 1.03)

    exchange.calls.clear()
    broker.open_position("long", 1000.0, 1.0, 1e9, 0.5, sl_price=48_500.0)
    assert next(c for c in exchange.calls if c[0] == "order")[4] == pytest.approx(48_500.0)


def test_hyperliquid_short_triggers_buy_back(hl):
    broker, _, exchange = hl
    broker.open_position("short", 1000.0, 1.0, 1e9, 0.5, sl_price=52_000.0)
    trigger = next(c for c in exchange.calls if c[0] == "order")
    assert trigger[2] is True  # closing a short buys


def test_native_sl_failure_is_a_warning_not_a_lost_entry(hl):
    broker, _, exchange = hl
    exchange.order_response = {"status": "err", "response": "Insufficient margin"}
    result = broker.open_position("long", 1000.0, 1.0, 1e9, 0.5, sl_price=48_000.0)
    assert result.size_btc == pytest.approx(0.02469)   # the entry is still recorded
    assert result.warnings and "SL" in result.warnings[0]


def test_sl_tp_sync_can_be_turned_off(monkeypatch):
    info, exchange = FakeInfo(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    broker = HyperliquidBroker("testnet", TEST_ACCOUNT, TEST_KEY, sync_native_sl_tp=False)
    broker.open_position("long", 1000.0, 1.0, 1e9, 0.5, sl_price=48_000.0, tp_price=55_000.0)
    assert not any(c[0] == "order" for c in exchange.calls)


def test_hyperliquid_close_cancels_triggers_and_books_pnl(hl):
    broker, _, exchange = hl
    position = PositionSnapshot(side="long", size_btc=0.02469, entry_price=50_000.0, leverage=1.0)
    result = broker.close_position(0.5, position)
    assert ("cancel", "BTC", 77) in exchange.calls
    assert not any(c[0] == "cancel" and c[2] == 88 for c in exchange.calls)  # ETH is left alone
    assert ("market_close", "BTC", None, 0.005) in exchange.calls
    gross = 0.02469 * 5_000.0
    assert result.realized_pnl_usd == pytest.approx(gross - 0.02469 * 55_000 * 0.00035, abs=0.01)


def test_hyperliquid_close_without_a_position(hl):
    broker, _, exchange = hl
    exchange.close_response = None
    result = broker.close_position(0.5)
    assert result.status == "no_position" and result.size_btc == 0.0


def test_hyperliquid_parses_rejections(hl):
    broker, _, exchange = hl
    exchange.open_response = {"status": "ok", "response": {"data": {"statuses": [
        {"error": "Order would immediately liquidate"}]}}}
    with pytest.raises(BrokerOrderError, match="immediately liquidate"):
        broker.open_position("long", 1000.0, 1.0, 1e9, 0.5)

    exchange.open_response = {"status": "err", "response": "bad nonce"}
    with pytest.raises(BrokerOrderError, match="bad nonce"):
        broker.open_position("long", 1000.0, 1.0, 1e9, 0.5)


def test_hyperliquid_errors_never_leak_the_private_key(hl):
    broker, _, exchange = hl
    exchange.open_response = RuntimeError(f"signing failed for {TEST_KEY} (key={TEST_KEY[2:]})")
    with pytest.raises(BrokerOrderError) as exc:
        broker.open_position("long", 1000.0, 1.0, 1e9, 0.5)
    message = str(exc.value)
    assert TEST_KEY not in message and TEST_KEY.removeprefix("0x") not in message
    assert "<redacted>" in message


def test_hyperliquid_account_snapshot(hl):
    broker, info, _ = hl
    info.position = {"szi": "-0.5", "pnl": "-25.5"}
    snapshot = broker.get_account_snapshot()
    assert snapshot.network == "testnet"
    assert snapshot.account_value_usd == pytest.approx(1234.5)
    assert snapshot.withdrawable_usd == pytest.approx(1000.0)
    assert snapshot.btc_mid_price == pytest.approx(50_000.0)
    assert snapshot.position.side == "short" and snapshot.position.size_btc == pytest.approx(0.5)
    assert snapshot.position.unrealized_pnl_usd == pytest.approx(-25.5)
    assert snapshot.position.liquidation_price == pytest.approx(40_000.0)


class UnifiedInfo(FakeInfo):
    """A FakeInfo that answers ``userAbstraction`` and ``spotClearinghouseState``.

    ``mode`` is the ``userAbstraction`` answer, or an exception to raise from ``post``.
    """

    def __init__(self, mode="unifiedAccount", account_value="0.0", withdrawable="0.0",
                 spot_balances=None):
        super().__init__()
        self.mode = mode
        self.account_value = account_value
        self.withdrawable = withdrawable
        self.spot_balances = spot_balances if spot_balances is not None else []
        self.posts = []
        self.spot_reads = 0

    def user_state(self, address, dex=""):
        state = super().user_state(address, dex)
        state["marginSummary"] = {"accountValue": self.account_value}
        state["withdrawable"] = self.withdrawable
        return state

    def post(self, url_path, payload=None):
        self.posts.append((url_path, payload))
        if isinstance(self.mode, BaseException):
            raise self.mode
        return self.mode

    def spot_user_state(self, address):
        self.spot_reads += 1
        return {"balances": self.spot_balances}


def unified_broker(monkeypatch, info):
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: FakeExchange())
    return HyperliquidBroker("mainnet", TEST_ACCOUNT, TEST_KEY)


def test_unified_account_flat_reads_free_spot_usdc(monkeypatch):
    """A flat Unified Account reports 0 on the perp side; its equity is the spot USDC."""
    info = UnifiedInfo(spot_balances=[
        {"coin": "HYPE", "total": "3.5", "hold": "0.0"},
        {"coin": "USDC", "total": "999.603306", "hold": "0.0"},
    ])
    snapshot = unified_broker(monkeypatch, info).get_account_snapshot()
    assert info.posts == [("/info", {"type": "userAbstraction", "user": TEST_ACCOUNT})]
    assert snapshot.account_value_usd == pytest.approx(999.603306)
    assert snapshot.withdrawable_usd == pytest.approx(999.603306)
    assert round(snapshot.account_value_usd, 2) == 999.60
    assert snapshot.position is None


def test_unified_account_counts_only_the_unheld_spot_usdc(monkeypatch):
    """Held USDC backs the open position and is already inside the perp accountValue."""
    info = UnifiedInfo(account_value="210.0", spot_balances=[
        {"coin": "USDC", "total": "1000.0", "hold": "200.0"}])
    info.position = {"szi": "0.01", "pnl": "10.0"}
    snapshot = unified_broker(monkeypatch, info).get_account_snapshot()
    assert snapshot.withdrawable_usd == pytest.approx(800.0)
    assert snapshot.account_value_usd == pytest.approx(1010.0)
    assert snapshot.position.side == "long"


@pytest.mark.parametrize("mode", ["unifiedAccount", "UNIFIEDACCOUNT", "portfolioMargin",
                                  "PortfolioMargin"])
def test_unified_account_modes_are_case_insensitive(monkeypatch, mode):
    info = UnifiedInfo(mode=mode, spot_balances=[{"coin": "USDC", "total": "50", "hold": "0"}])
    assert unified_broker(monkeypatch, info).get_account_snapshot().withdrawable_usd == \
        pytest.approx(50.0)


def test_unified_account_spot_hold_above_total_floors_at_zero(monkeypatch):
    info = UnifiedInfo(account_value="5.0", withdrawable="1.0", spot_balances=[
        {"coin": "USDC", "total": "100.0", "hold": "150.0"}])
    snapshot = unified_broker(monkeypatch, info).get_account_snapshot()
    assert snapshot.account_value_usd == pytest.approx(5.0)
    assert snapshot.withdrawable_usd == pytest.approx(1.0)

    # No USDC entry at all also adds nothing.
    info.spot_balances = [{"coin": "HYPE", "total": "10", "hold": "0"}]
    assert unified_broker(monkeypatch, info).get_account_snapshot().withdrawable_usd == \
        pytest.approx(1.0)


@pytest.mark.parametrize("mode", ["default", "disabled", "dexAbstraction"])
def test_standard_account_never_counts_spot_usdc_as_perp_margin(monkeypatch, mode):
    """Spot USDC that was never moved to perps cannot margin a perp order."""
    info = UnifiedInfo(mode=mode, account_value="1234.5", withdrawable="1000.0",
                       spot_balances=[{"coin": "USDC", "total": "999.603306", "hold": "0.0"}])
    snapshot = unified_broker(monkeypatch, info).get_account_snapshot()
    assert snapshot.account_value_usd == pytest.approx(1234.5)
    assert snapshot.withdrawable_usd == pytest.approx(1000.0)
    assert info.spot_reads == 0


def test_account_mode_check_falls_back_to_standard_when_it_fails(monkeypatch):
    info = UnifiedInfo(mode=RuntimeError("Failed to deserialize the JSON body"),
                       account_value="1234.5", withdrawable="1000.0",
                       spot_balances=[{"coin": "USDC", "total": "500", "hold": "0"}])
    broker = unified_broker(monkeypatch, info)
    snapshot = broker.get_account_snapshot()
    assert snapshot.account_value_usd == pytest.approx(1234.5)
    assert snapshot.withdrawable_usd == pytest.approx(1000.0)
    assert info.spot_reads == 0

    # A failure is not cached: once the venue answers, the next snapshot picks it up.
    info.mode = "unifiedAccount"
    assert broker.get_account_snapshot().withdrawable_usd == pytest.approx(1500.0)

    # A non-string answer is not a mode either.
    info = UnifiedInfo(mode={"error": "Could not parse JSON"}, account_value="7.0",
                       spot_balances=[{"coin": "USDC", "total": "500", "hold": "0"}])
    assert unified_broker(monkeypatch, info).get_account_snapshot().account_value_usd == \
        pytest.approx(7.0)


def test_account_mode_check_without_post_is_a_standard_account(hl):
    """Mocks and SDKs without ``Info.post`` keep the perp-only numbers."""
    broker, info, _ = hl
    assert not hasattr(info, "post")
    assert broker._is_unified_account() is False
    snapshot = broker.get_account_snapshot()
    assert snapshot.account_value_usd == pytest.approx(1234.5)
    assert snapshot.withdrawable_usd == pytest.approx(1000.0)


def test_account_mode_is_cached_per_broker(monkeypatch):
    info = UnifiedInfo(spot_balances=[{"coin": "USDC", "total": "100", "hold": "0"}])
    broker = unified_broker(monkeypatch, info)
    broker.get_account_snapshot()
    broker.get_account_snapshot()
    assert len(info.posts) == 1       # one mode check per broker (rebuilt every tick)
    assert info.spot_reads == 2       # the balance itself is always fresh


# ── Bot lifecycle over the API (paper) ───────────────────────────────────────

@pytest.fixture
def api(client, secret, fake_db, fake_price, fake_candles):
    return client


def create_strategy(api, cfg: dict) -> str:
    resp = api.post("/strategies/", json={"name": "Bot strategy", "config": cfg})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_paper_bot_full_lifecycle(api, fake_price, fake_candles):
    strategy_id = create_strategy(api, config(
        direction="both",
        buy_rules=[rule(value=100.0)],
        short_rules=[rule(comparator=">", value=150.0)],
    ).model_dump())

    created = api.post("/bots/", headers=AUTH, json={
        "name": "One-click", "strategy_id": strategy_id,
        "capital_usd": 1000.0, "leverage": 2.0, "max_position_usd": 5000.0, "auto_start": True,
    })
    assert created.status_code == 200, created.text
    bot = created.json()
    bot_id = bot["id"]
    assert bot["mode"] == "paper" and bot["status"] == "running"
    assert bot["paper_equity_usd"] == 1000.0
    assert api.get("/bots/status").json()["active_bots_count"] == 1

    # First tick after launch arms on the pre-launch candle without immediately opening mid-trend.
    fake_price["price"] = 90.0
    armed = api.post(f"/bots/{bot_id}/tick", headers=AUTH)
    assert armed.status_code == 200, armed.text
    assert armed.json()["signal"]["action"] == "hold"
    assert armed.json()["signal"]["reason"] == "waiting_for_next_signal"
    assert armed.json()["bot"]["position_side"] is None
    assert armed.json()["orders"] == []

    # Once the pre-launch long condition resets on a newer candle, the next fresh signal opens.
    fake_candles["df"] = candles([120.0] * 300, start="2024-01-01T01:00:00Z")
    reset_tick = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert reset_tick["signal"]["action"] == "hold" and reset_tick["signal"]["reason"] == "no_signal"

    fake_candles["df"] = candles(LONG_CLOSES, start="2024-01-01T02:00:00Z")
    first = api.post(f"/bots/{bot_id}/tick", headers=AUTH)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["signal"]["action"] == "open_long" and body["signal"]["reason"] == "buy_rule"
    assert body["bot"]["position_side"] == "long"
    assert body["bot"]["entry_price"] == pytest.approx(90.0)
    assert body["orders"][0]["action"] == "open"
    opened_candle = body["bot"]["last_candle_ms"]

    # Same candle again: idempotency keeps it from re-firing.
    again = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert again["signal"]["reason"] == "already_evaluated"
    assert again["orders"] == []
    assert again["bot"]["last_candle_ms"] == opened_candle

    # A *newer* candle that triggers the short rule reverses the position.
    fake_candles["df"] = candles(SHORT_CLOSES, start="2024-01-02")
    fake_price["price"] = 200.0
    flipped = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert flipped["signal"]["action"] == "flip_long_to_short"
    assert flipped["bot"]["position_side"] == "short"
    assert flipped["bot"]["realized_pnl_usd"] > 0            # the long rode 90 -> 200
    assert flipped["bot"]["daily_pnl_usd"] == flipped["bot"]["realized_pnl_usd"]

    orders = api.get(f"/bots/{bot_id}/orders", headers=AUTH).json()
    assert [o["action"] for o in orders] == ["open", "close", "open"]   # newest first
    assert {o["side"] for o in orders} == {"long", "short"}

    events = api.get(f"/bots/{bot_id}/events", headers=AUTH).json()
    kinds = [e["kind"] for e in events]
    assert "position_opened" in kinds and "position_closed" in kinds and "created" in kinds

    # Emergency flatten closes the short and stops the bot.
    flat = api.post(f"/bots/{bot_id}/flatten", headers=AUTH).json()
    assert flat["bot"]["status"] == "stopped" and flat["bot"]["position_side"] is None
    assert flat["event"]["kind"] == "emergency_flatten"
    assert api.get(f"/bots/{bot_id}", headers=AUTH).json()["position_side"] is None

    assert api.delete(f"/bots/{bot_id}", headers=AUTH).status_code == 200
    assert api.get(f"/bots/{bot_id}", headers=AUTH).status_code == 404


def test_create_from_inline_config_and_update(api):
    created = api.post("/bots/", headers=AUTH, json={
        "name": "Inline", "strategy_config": config(buy_rules=[rule(value=100.0)]).model_dump(),
    })
    assert created.status_code == 200, created.text
    bot_id = created.json()["id"]
    assert created.json()["status"] == "stopped"

    updated = api.patch(f"/bots/{bot_id}", headers=AUTH,
                        json={"capital_usd": 250.0, "max_position_usd": 500.0})
    assert updated.status_code == 200
    assert updated.json()["capital_usd"] == 250.0 and updated.json()["max_position_usd"] == 500.0

    api.post(f"/bots/{bot_id}/start", headers=AUTH)
    blocked = api.patch(f"/bots/{bot_id}", headers=AUTH, json={"capital_usd": 10.0})
    assert blocked.status_code == 409


def test_create_requires_exactly_one_strategy_source(api):
    assert api.post("/bots/", headers=AUTH, json={"name": "none"}).status_code == 422
    both = api.post("/bots/", headers=AUTH, json={
        "name": "both", "strategy_id": "00000000-0000-0000-0000-000000000001",
        "strategy_config": config().model_dump(),
    })
    assert both.status_code == 422


def test_create_from_an_unknown_strategy_is_404(api):
    resp = api.post("/bots/", headers=AUTH, json={
        "name": "ghost", "strategy_id": "00000000-0000-0000-0000-000000000001"})
    assert resp.status_code == 404


def test_delete_refuses_a_running_bot_unless_forced(api):
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "busy", "strategy_config": config().model_dump()}).json()["id"]
    api.post(f"/bots/{bot_id}/start", headers=AUTH)
    assert api.delete(f"/bots/{bot_id}", headers=AUTH).status_code == 409
    assert api.delete(f"/bots/{bot_id}?force=true", headers=AUTH).status_code == 200


def test_stop_can_close_the_position(api, fake_price, store):
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "stopper", "strategy_config": config(buy_rules=[rule(value=100.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": 1})
    api.post(f"/bots/{bot_id}/tick", headers=AUTH)
    assert api.get(f"/bots/{bot_id}", headers=AUTH).json()["position_side"] == "long"

    stopped = api.post(f"/bots/{bot_id}/stop", headers=AUTH, json={"close_position": True}).json()
    assert stopped["status"] == "stopped" and stopped["position_side"] is None


def test_kill_all_flattens_everything(api, fake_price):
    fake_price["price"] = 90.0
    cfg = config(buy_rules=[rule(value=100.0)]).model_dump()
    ids = []
    for name in ("a", "b"):
        bot_id = api.post("/bots/", headers=AUTH, json={
            "name": name, "strategy_config": cfg, "auto_start": True}).json()["id"]
        api.post(f"/bots/{bot_id}/tick", headers=AUTH)
        ids.append(bot_id)

    killed = api.post("/bots/kill-all", headers=AUTH).json()
    assert killed["stopped"] == 2
    for bot_id in ids:
        bot = api.get(f"/bots/{bot_id}", headers=AUTH).json()
        assert bot["status"] == "stopped" and bot["position_side"] is None


def test_daily_loss_circuit_breaker_flattens_and_pauses(api, fake_price, store):
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "risky", "strategy_config": config(buy_rules=[rule(value=100.0)]).model_dump(),
        "capital_usd": 1000.0, "max_daily_loss_pct": 5.0, "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": 1})
    api.post(f"/bots/{bot_id}/tick", headers=AUTH)
    assert store.get_bot(bot_id)["position_side"] == "long"

    # Book a 6% losing day, then tick again.
    store.update_bot(bot_id, {"daily_pnl_usd": -60.0})
    tripped = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert tripped["bot"]["status"] == "paused"
    assert tripped["bot"]["position_side"] is None
    assert tripped["event"]["kind"] == "circuit_breaker"
    assert any(o["reason"] == "circuit_breaker" for o in tripped["orders"])

    # A paused bot is no longer polled.
    assert bot_runner._running_bots() == []


def test_daily_pnl_resets_at_the_utc_day_boundary(api, fake_price, store):
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "fresh", "strategy_config": config().model_dump(),
        "capital_usd": 1000.0, "max_daily_loss_pct": 5.0, "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"daily_pnl_usd": -900.0, "daily_pnl_date": "2020-01-01"})

    body = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert body["bot"]["status"] == "running"          # yesterday's loss does not trip today
    assert body["bot"]["daily_pnl_usd"] == 0.0


def test_repeated_failures_park_the_bot(api, monkeypatch, store):
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "broken", "strategy_config": config().model_dump(), "auto_start": True,
    }).json()["id"]

    def boom(*args, **kwargs):
        raise MarketDataError("Binance is down")

    monkeypatch.setattr(bot_runner, "get_btc_data", boom)
    for expected in range(1, bot_runner.MAX_CONSECUTIVE_ERRORS + 1):
        assert api.post(f"/bots/{bot_id}/tick", headers=AUTH).status_code == 502
        bot = store.get_bot(bot_id)
        assert bot["consecutive_errors"] == expected
        assert bot["last_error"] == "Binance is down"
    assert store.get_bot(bot_id)["status"] == "error"
    assert bot_runner._running_bots() == []


# ── Mainnet guardrails ───────────────────────────────────────────────────────

def test_mainnet_creation_needs_confirmation(api):
    unconfirmed = api.post("/bots/", headers=AUTH, json={
        "name": "live", "mode": "mainnet", "strategy_config": config().model_dump()})
    assert unconfirmed.status_code == 422
    assert "confirm_mainnet" in unconfirmed.text

    # Confirmed, but there is no wallet yet, so it can be created and not started.
    confirmed = api.post("/bots/", headers=AUTH, json={
        "name": "live", "mode": "mainnet", "strategy_config": config().model_dump(),
        "confirm_mainnet": True})
    assert confirmed.status_code == 200 and confirmed.json()["mode"] == "mainnet"


def test_mainnet_start_needs_confirmation_and_a_wallet(api, monkeypatch):
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "live", "mode": "mainnet", "strategy_config": config().model_dump(),
        "confirm_mainnet": True}).json()["id"]

    assert api.post(f"/bots/{bot_id}/start", headers=AUTH).status_code == 422
    no_wallet = api.post(f"/bots/{bot_id}/start", headers=AUTH, json={"confirm_mainnet": True})
    assert no_wallet.status_code == 400 and "wallet" in no_wallet.text

    monkeypatch.setattr(settings, "hyperliquid_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_api_private_key", TEST_KEY)
    started = api.post(f"/bots/{bot_id}/start", headers=AUTH, json={"confirm_mainnet": True})
    assert started.status_code == 200 and started.json()["status"] == "running"


def test_switching_a_bot_to_mainnet_needs_confirmation(api):
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "p", "strategy_config": config().model_dump()}).json()["id"]
    assert api.patch(f"/bots/{bot_id}", headers=AUTH, json={"mode": "mainnet"}).status_code == 422
    ok = api.patch(f"/bots/{bot_id}", headers=AUTH,
                   json={"mode": "mainnet", "confirm_mainnet": True})
    assert ok.status_code == 200 and ok.json()["mode"] == "mainnet"


def test_auto_start_on_a_live_bot_requires_a_wallet(api):
    resp = api.post("/bots/", headers=AUTH, json={
        "name": "live", "mode": "testnet", "strategy_config": config().model_dump(),
        "auto_start": True})
    assert resp.status_code == 400 and "wallet" in resp.text


# ── Live-mode bot driven through the mocked SDK ──────────────────────────────

def test_testnet_bot_reconciles_an_externally_closed_position(
        api, monkeypatch, store, fake_candles):
    info, exchange = FakeInfo(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "testnet", "mode": "testnet", "capital_usd": 1000.0,
        # A buy rule that never fires, so only reconciliation can change the position.
        "strategy_config": config(buy_rules=[rule(value=1.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]

    # The venue says flat while local state thinks a long is open.
    store.update_bot(bot_id, {"position_side": "long", "position_size_btc": 0.01,
                              "entry_price": 49_000.0})
    body = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert body["bot"]["position_side"] is None
    kinds = [e["kind"] for e in api.get(f"/bots/{bot_id}/events", headers=AUTH).json()]
    assert "position_reconciled" in kinds


def test_testnet_bot_adopts_a_venue_position(api, monkeypatch, store, fake_candles):
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02", "pnl": "5.0"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "testnet", "mode": "testnet", "capital_usd": 1000.0,
        "strategy_config": config(buy_rules=[rule(value=1.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]
    body = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    assert body["bot"]["position_side"] == "long"
    assert body["bot"]["position_size_btc"] == pytest.approx(0.02)
    assert body["bot"]["liquidation_price"] == pytest.approx(40_000.0)


def test_wallet_test_endpoint_reports_live_state(api, monkeypatch):
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    api.put("/bots/wallet", headers=AUTH, json={
        "network": "testnet", "account_address": TEST_ACCOUNT, "api_private_key": TEST_KEY})

    resp = api.post("/bots/wallet/test", headers=AUTH, json={"network": "testnet"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["account_value_usd"] == pytest.approx(1234.5)
    assert body["btc_mid_price"] == pytest.approx(50_000.0)
    assert body["position"]["side"] == "long"
    assert TEST_KEY not in resp.text


def test_wallet_test_without_credentials(api):
    resp = api.post("/bots/wallet/test", headers=AUTH, json={"network": "mainnet"})
    assert resp.status_code == 400


# ── Store ────────────────────────────────────────────────────────────────────

def test_sqlite_store_persists_across_instances(tmp_path, secret):
    path = tmp_path / "nested" / "bots.db"
    first = BotStore(path)
    assert first.backend == "sqlite"
    bot = first.create_bot({"name": "persisted", "mode": "paper", "status": "running",
                            "config": {"timeframe": "4h"}, "capital_usd": 500.0,
                            "sync_native_sl_tp": True})
    first.add_order(bot["id"], mode="paper", action="open", side="long", size_btc=0.01, price=100.0)
    first.add_event(bot["id"], "created", "hello", data={"a": 1})
    first.save_wallet("testnet", TEST_ACCOUNT, TEST_ACCOUNT,
                      bot_crypto.encrypt_private_key(TEST_KEY))

    second = BotStore(path)
    reloaded = second.get_bot(bot["id"])
    assert reloaded["name"] == "persisted" and reloaded["status"] == "running"
    assert reloaded["config"] == {"timeframe": "4h"}      # JSON survives the round trip
    assert reloaded["sync_native_sl_tp"] is True          # and so do booleans
    assert second.list_orders(bot["id"])[0]["action"] == "open"
    assert second.list_events(bot["id"])[0]["data"] == {"a": 1}
    assert bot_crypto.decrypt_private_key(second.get_wallet("testnet")["encrypted_key"]) == TEST_KEY

    second.update_bot(bot["id"], {"status": "paused", "last_candle_ms": 1234})
    assert BotStore(path).get_bot(bot["id"])["status"] == "paused"
    assert BotStore(path).get_bot(bot["id"])["last_candle_ms"] == 1234

    second.delete_bot(bot["id"])
    assert BotStore(path).get_bot(bot["id"]) is None
    assert BotStore(path).list_orders(bot["id"]) == []


def test_history_is_newest_first_and_capped(tmp_path):
    store = BotStore(tmp_path / "bots.db")
    bot = store.create_bot({"name": "chatty", "mode": "paper", "config": {}})
    for i in range(5):
        store.add_event(bot["id"], "tick", f"event {i}")
    messages = [e["message"] for e in store.list_events(bot["id"])]
    assert messages[0] == "event 4" and messages[-1] == "event 0"
    assert len(store.list_events(bot["id"], limit=2)) == 2


def test_store_uses_supabase_when_the_tables_exist(monkeypatch):
    """With the migration applied, the same API is served from Supabase."""
    fake = FakeSupabase()
    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", "anon-key")
    monkeypatch.setattr(bot_store, "get_supabase", lambda: fake)

    store = BotStore()
    assert store.backend == "supabase"
    bot = store.create_bot({"name": "cloud", "mode": "paper", "config": {"timeframe": "1d"},
                            "status": "running"})
    assert store.get_bot(bot["id"])["name"] == "cloud"
    assert [b["id"] for b in store.list_bots()] == [bot["id"]]
    store.update_bot(bot["id"], {"status": "stopped"})
    assert store.get_bot(bot["id"])["status"] == "stopped"
    store.add_order(bot["id"], mode="paper", action="open", side="long")
    store.add_event(bot["id"], "created", "in the cloud")
    assert store.list_orders(bot["id"])[0]["action"] == "open"
    assert store.list_events(bot["id"])[0]["message"] == "in the cloud"
    assert fake.tables["trading_bots"]
    store.delete_bot(bot["id"])
    assert store.get_bot(bot["id"]) is None


def test_store_falls_back_when_the_migration_is_missing(monkeypatch):
    class MissingTables:
        def table(self, name):
            raise RuntimeError("PGRST205: Could not find the table 'public.trading_bots'")

    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", "anon-key")
    monkeypatch.setattr(bot_store, "get_supabase", lambda: MissingTables())
    assert BotStore().backend == "sqlite"


# ── Runner plumbing ──────────────────────────────────────────────────────────

def test_runner_start_and_stop_are_clean():
    async def scenario():
        runner = bot_runner.BotRunner()
        assert runner.alive is False
        await runner.start()
        assert runner.alive is True
        await runner.start()           # idempotent
        await runner.stop()
        assert runner.alive is False
        await runner.stop()            # idempotent

    asyncio.run(scenario())


def test_runner_locks_are_per_bot():
    async def scenario():
        runner = bot_runner.BotRunner()
        assert runner.lock_for("a") is runner.lock_for("a")
        assert runner.lock_for("a") is not runner.lock_for("b")

    asyncio.run(scenario())


def test_one_failing_bot_does_not_stop_the_others(api, monkeypatch, store, fake_price):
    fake_price["price"] = 90.0
    cfg = config(buy_rules=[rule(value=100.0)]).model_dump()
    good = api.post("/bots/", headers=AUTH, json={
        "name": "good", "strategy_config": cfg, "auto_start": True}).json()["id"]
    bad = api.post("/bots/", headers=AUTH, json={
        "name": "bad", "strategy_config": cfg, "auto_start": True}).json()["id"]
    store.update_bot(good, {"last_candle_ms": 1})
    store.update_bot(bad, {"config": {"timeframe": "nonsense"}})

    async def one_cycle():
        runner = bot_runner.BotRunner()
        for bot in bot_runner._running_bots():
            try:
                await runner.tick_bot(bot["id"])
            except Exception:
                pass

    asyncio.run(one_cycle())
    assert store.get_bot(good)["position_side"] == "long"
    assert store.get_bot(bad)["consecutive_errors"] == 1


def test_lookback_covers_the_warmup_window():
    assert bot_runner.lookback_days(config(timeframe="1h")) >= 300 / 24
    assert bot_runner.lookback_days(config(timeframe="1d")) >= 300
    assert bot_runner.lookback_days(config(timeframe="1w")) <= 3650


def test_bot_config_syncs_bot_leverage():
    """The bot record owns the leverage a live position runs at, not the saved strategy."""
    base_cfg = config().model_dump()
    assert base_cfg["leverage"] == pytest.approx(1.0)

    assert bot_runner.bot_config({"config": base_cfg}).leverage == pytest.approx(1.0)
    assert bot_runner.bot_config({"config": base_cfg, "leverage": 2.0}).leverage == pytest.approx(2.0)
    # ...clamped to the same hard cap the broker enforces.
    assert bot_runner.bot_config({"config": base_cfg, "leverage": 99.0}).leverage == pytest.approx(20.0)
    assert bot_runner.bot_config(
        {"config": config(leverage=5.0).model_dump(), "leverage": 3.0},
    ).leverage == pytest.approx(3.0)


def test_runner_enforces_cooldown_after_stop_and_reconcile(
        api, monkeypatch, store, fake_price, fake_candles):
    """A cooldown counts candles from the real exit, whether this process or the venue closed it."""
    df = candles(COOLDOWN_CLOSES)
    fake_candles["df"] = df

    # -- 1. A local protective stop closed the position -----------------------
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "cooldown", "capital_usd": 1000.0, "leverage": 1.0, "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=100.0)], stop_loss_pct=5.0,
                                  cooldown_candles=2).model_dump(),
        "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})

    opened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert opened.decision.action == "open_long"

    fake_price["price"] = 80.0                              # through the 5% stop at 85.50
    stopped = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 60_000)
    assert stopped.decision.action == "close_long" and stopped.decision.reason == "stop_loss"
    closed_event = next(e for e in store.list_events(bot_id) if e["kind"] == "position_closed")
    assert closed_event["data"]["exit_candle_ms"] == candle_ms(df, 300)

    # The exit landed on candle 300, so candles 300, 301 and 302 are all still inside the cooldown.
    fake_price["price"] = 90.0
    for index, remaining in ((301, 3), (302, 2), (303, 1)):
        held = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, index))
        assert held.decision.action == "hold", index
        assert held.decision.reason == (
            f"cooldown ({remaining} candle{'s' if remaining != 1 else ''} left)"
        ), index
        assert store.get_bot(bot_id)["position_side"] is None

    reopened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 304))
    assert reopened.decision.action == "open_long" and reopened.decision.reason == "buy_rule"

    # -- 2. The exchange closed it (a native Hyperliquid stop) ----------------
    info, exchange = FakeInfo(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    live_id = api.post("/bots/", headers=AUTH, json={
        "name": "cooldown-live", "mode": "testnet", "capital_usd": 1000.0, "leverage": 1.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=100.0)], cooldown_candles=2).model_dump(),
    }).json()["id"]
    store.update_bot(live_id, {"position_side": "long", "position_size_btc": 0.02,
                               "entry_price": 49_000.0})

    adopted = bot_runner.tick_bot_sync(live_id, store, now_ms=candle_ms(df, 301))
    assert adopted.bot["position_side"] is None             # the venue reports flat
    reconciled = next(e for e in store.list_events(live_id) if e["kind"] == "position_reconciled")
    assert reconciled["data"]["exit_candle_ms"] == candle_ms(df, 301)
    assert adopted.decision.action == "hold" and adopted.decision.reason.startswith("cooldown")

    blocked = bot_runner.tick_bot_sync(live_id, store, now_ms=candle_ms(df, 304))
    assert blocked.decision.reason == "cooldown (1 candle left)"

    live_open = bot_runner.tick_bot_sync(live_id, store, now_ms=candle_ms(df, 304) + HOUR_MS)
    assert live_open.decision.action == "open_long"
    assert store.get_bot(live_id)["position_side"] == "long"


def test_a_network_switch_does_not_carry_the_cooldown_into_the_new_network(
        api, monkeypatch, store, fake_candles):
    """Flattening a testnet position must not hold mainnet in cooldown on its very first tick.

    Each network keeps its own trade history, so the close that a switch performs on the old one is
    not an exit mainnet should count from — on an 8H bot with a 6-candle cooldown it would otherwise
    block entries for the first two days.
    """
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    for field, value in (("hyperliquid_testnet_account_address", TEST_ACCOUNT),
                         ("hyperliquid_testnet_api_private_key", TEST_KEY),
                         ("hyperliquid_account_address", TEST_ACCOUNT),
                         ("hyperliquid_api_private_key", TEST_KEY)):
        monkeypatch.setattr(settings, field, value)

    # The fake venue keeps reporting the testnet position until it is actually closed.
    real_close = exchange.market_close

    def closing(*args, **kwargs):
        info.position = None
        return real_close(*args, **kwargs)

    exchange.market_close = closing

    df = candles(COOLDOWN_CLOSES, freq="8h")
    fake_candles["df"] = df
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "switch-cooldown", "mode": "testnet", "capital_usd": 1000.0, "leverage": 1.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(timeframe="8h", buy_rules=[rule(value=100.0)],
                                  cooldown_candles=6).model_dump(),
    }).json()["id"]
    store.update_bot(bot_id, {"status": "running", "position_side": "long",
                              "position_size_btc": 0.02, "entry_price": 49_000.0})

    switched = bot_runner.switch_bot_mode_sync(
        bot_id, target_mode="mainnet", close_position=True, auto_start=True, store=store,
        now_ms=candle_ms(df, 304) + 8 * HOUR_MS)

    # The testnet position was flattened, and that close *is* stamped with an exit candle...
    closed = next(e for e in store.list_events(bot_id) if e["kind"] == "position_closed")
    assert closed["data"]["reason"] == "mode_switch"
    assert closed["data"]["exit_candle_ms"] is not None
    # ...but the switch ends the scan, so mainnet sees no exit of its own to count from.
    assert bot_runner._last_exit_candle_ms(store, bot_id, "8h") is None

    # The switch arms on the pre-launch candle without immediately jumping mid-trend, and does not
    # carry the old network's cooldown into mainnet: once the next fresh signal fires, it opens.
    assert switched.bot["mode"] == "mainnet" and switched.bot["status"] == "running"
    assert switched.decision is not None, switched.events
    assert switched.decision.action == "hold"
    assert switched.decision.reason == "waiting_for_next_signal"

    # Advance one candle where the rule resets, then one where it fires fresh — no 6-candle cooldown.
    df2 = candles(COOLDOWN_CLOSES + [150.0, 90.0], freq="8h")
    fake_candles["df"] = df2
    reset = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df2, 305) + 8 * HOUR_MS)
    assert reset.decision.action == "hold" and reset.decision.reason == "no_signal"
    reopened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df2, 306) + 8 * HOUR_MS)
    assert reopened.decision.action == "open_long" and reopened.decision.reason == "buy_rule"
    assert store.get_bot(bot_id)["position_side"] == "long"


def test_runner_arms_the_profit_lock_then_closes_a_long_on_the_pullback(
        api, store, fake_price, fake_candles):
    """Tick 1 only advances the watermark; the tick that dips to the locked level closes."""
    df = candles(COOLDOWN_CLOSES)
    fake_candles["df"] = df

    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "profit-lock-long", "capital_usd": 1000.0, "leverage": 1.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=100.0)], breakeven_trigger_pct=5.0,
                                  breakeven_offset_pct=1.0, cooldown_candles=2).model_dump(),
        "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})

    opened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert opened.decision.action == "open_long"
    assert store.get_bot(bot_id)["entry_price"] == pytest.approx(90.0)

    # +5.6%: past the +5% trigger (94.50), so the stop arms at +1% (90.90) — but nothing closes,
    # because price is still well above it.
    fake_price["price"] = 95.0
    armed = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 60_000)
    assert armed.decision.action == "hold"
    assert store.get_bot(bot_id)["position_side"] == "long"
    assert store.get_bot(bot_id)["watermark"] == pytest.approx(95.0)

    # The pullback through the locked level closes the trade in profit.
    fake_price["price"] = 90.5
    locked = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 120_000)
    assert locked.decision.action == "close_long" and locked.decision.reason == "breakeven_stop"
    assert store.get_bot(bot_id)["position_side"] is None

    # The exit is stamped with the candle that was forming, so the cooldown counts from it.
    closed_event = next(e for e in store.list_events(bot_id) if e["kind"] == "position_closed")
    assert closed_event["data"]["reason"] == "breakeven_stop"
    assert closed_event["data"]["exit_candle_ms"] == candle_ms(df, 300)

    fake_price["price"] = 90.0
    held = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 301))
    assert held.decision.action == "hold" and held.decision.reason == "cooldown (3 candles left)"
    reopened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 304))
    assert reopened.decision.action == "open_long" and reopened.decision.reason == "buy_rule"


def test_runner_arms_the_profit_lock_then_closes_a_short_on_the_bounce(
        api, store, fake_price, fake_candles):
    """The short mirror: the lock sits *below* the entry and fires on a bounce back up to it."""
    df = candles([100.0] * 299 + [200.0] * 6)
    fake_candles["df"] = df

    fake_price["price"] = 200.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "profit-lock-short", "capital_usd": 1000.0, "leverage": 1.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(direction="short",
                                  short_rules=[rule(comparator=">", value=150.0)],
                                  cover_rules=[rule(comparator="<", value=10.0)],
                                  breakeven_trigger_pct=5.0, breakeven_offset_pct=1.0,
                                  cooldown_candles=2).model_dump(),
        "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})

    opened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert opened.decision.action == "open_short"
    assert store.get_bot(bot_id)["entry_price"] == pytest.approx(200.0)

    # -5.5%: past the -5% trigger (190.00), arming the stop 1% below the entry, at 198.00.
    fake_price["price"] = 189.0
    armed = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 60_000)
    assert armed.decision.action == "hold"
    assert store.get_bot(bot_id)["position_side"] == "short"
    assert store.get_bot(bot_id)["watermark"] == pytest.approx(189.0)

    fake_price["price"] = 198.5
    locked = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 120_000)
    assert locked.decision.action == "close_short" and locked.decision.reason == "breakeven_stop"
    assert store.get_bot(bot_id)["position_side"] is None

    closed_event = next(e for e in store.list_events(bot_id) if e["kind"] == "position_closed")
    assert closed_event["data"]["reason"] == "breakeven_stop"
    assert closed_event["data"]["exit_candle_ms"] == candle_ms(df, 300)
    assert closed_event["data"]["realized_pnl_usd"] > 0

    fake_price["price"] = 200.0
    held = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 301))
    assert held.decision.action == "hold" and held.decision.reason == "cooldown (3 candles left)"
    reopened = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 304))
    assert reopened.decision.action == "open_short" and reopened.decision.reason == "short_rule"


def test_runner_arms_the_profit_lock_from_a_candle_it_never_polled(
        api, store, fake_price, fake_candles):
    """A VPS reboot through the spike still arms the lock: the entry time comes from the events.

    Candles 301 and 302 both wick to 96 (+6.7% on a 90 entry) while this process is away. When it
    comes back, the closed candles that printed *after* the entry candle advance the watermark past
    the +5% trigger, so the +2% profit lock is armed exactly as the backtest would have it.
    """
    # Candle 300 is the one forming right now, so the stored entry event lands inside it and
    # candles 301 / 302 are genuinely post-entry.
    base = pd.Timestamp.now(tz="UTC").floor("1h")
    df = candles([200.0] * 299 + [90.0] * 4,
                 start=(base - pd.Timedelta(hours=300)).isoformat(), freq="1h")
    df.loc[301, "high"] = 96.0
    df.loc[302, "high"] = 96.0
    fake_candles["df"] = df
    base_ms = candle_ms(df, 300)

    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "offline-spike", "capital_usd": 1000.0, "leverage": 1.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=100.0)], breakeven_trigger_pct=5.0,
                                  breakeven_offset_pct=2.0).model_dump(),
        "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})

    opened = bot_runner.tick_bot_sync(bot_id, store, now_ms=base_ms + 30_000)
    assert opened.decision.action == "open_long"
    assert store.get_bot(bot_id)["entry_price"] == pytest.approx(90.0)
    assert store.get_bot(bot_id)["watermark"] == pytest.approx(90.0)

    # Three hours of downtime later, the price poll itself never saw anything above 92.
    fake_price["price"] = 92.0
    recovered = bot_runner.tick_bot_sync(bot_id, store, now_ms=base_ms + 3 * HOUR_MS)
    assert recovered.decision.action == "hold"
    assert recovered.decision.updated_watermark == pytest.approx(96.0)
    assert recovered.decision.breakeven_armed is True
    assert recovered.decision.breakeven_stop_price == pytest.approx(91.8)
    assert store.get_bot(bot_id)["watermark"] == pytest.approx(96.0)

    # ...and the armed level is honoured on the very next poll.
    fake_price["price"] = 91.5
    locked = bot_runner.tick_bot_sync(bot_id, store, now_ms=base_ms + 3 * HOUR_MS + 15_000)
    assert locked.decision.action == "close_long" and locked.decision.reason == "breakeven_stop"
    assert store.get_bot(bot_id)["position_side"] is None


def test_live_profit_lock_ratchets_the_native_stop_exactly_once(
        api, monkeypatch, store, fake_candles):
    """The armed +2% lock is mirrored onto Hyperliquid once, then left alone by every later poll."""
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}                  # the venue agrees: long 0.02 BTC @ 50,000
    info.all_mids = lambda: {"BTC": "51500.0"}       # above the locked level, so nothing exits yet
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    df = candles([100.0] * 320, freq="8h")           # flat: no rule can fire, only the lock acts
    fake_candles["df"] = df
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "profit-lock-live", "mode": "testnet", "capital_usd": 1000.0, "leverage": 2.0,
        "max_daily_loss_pct": None,
        "strategy_config": flagship_config(PROFIT_LOCK_FLAGSHIPS["8h"]).model_dump(),
    }).json()["id"]
    # +5% of watermark on a 50,000 entry arms the profit lock at +2% (51,000).
    store.update_bot(bot_id, {"status": "running", "position_side": "long",
                              "position_size_btc": 0.02, "entry_price": 50_000.0,
                              "watermark": 52_500.0})

    now_ms = candle_ms(df, 319) + 8 * HOUR_MS
    first = bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms)
    assert first.decision.action == "hold"
    assert first.decision.breakeven_armed is True
    assert first.decision.breakeven_stop_price == pytest.approx(51_000.0)
    assert first.decision.effective_stop_price == pytest.approx(51_000.0)

    # One native reduce-only SL trigger at the locked level, after clearing the stale ones.
    assert ("cancel", "BTC", 77) in exchange.calls
    triggers = [c for c in exchange.calls if c[0] == "order"]
    assert len(triggers) == 1
    _, name, is_buy, size, limit_px, order_type, reduce_only = triggers[0]
    assert (name, is_buy, reduce_only) == ("BTC", False, True)
    assert size == pytest.approx(0.02)
    assert limit_px == pytest.approx(51_000.0)
    assert order_type == {"trigger": {"triggerPx": 51_000.0, "isMarket": True, "tpsl": "sl"}}

    synced = [e for e in store.list_events(bot_id) if e["kind"] == "native_sl_synced"]
    assert len(synced) == 1 and synced[0]["level"] == "info"
    assert synced[0]["data"]["stop_loss_price"] == pytest.approx(51_000.0)
    assert synced[0]["data"]["warnings"] == []

    # 15 s later the stop is already resting where it belongs: no second API call, no second event.
    second = bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms + 15_000)
    assert second.decision.reason == "already_evaluated"
    assert second.decision.breakeven_stop_price == pytest.approx(51_000.0)
    assert len([c for c in exchange.calls if c[0] == "order"]) == 1
    assert len([e for e in store.list_events(bot_id) if e["kind"] == "native_sl_synced"]) == 1
    assert store.get_bot(bot_id)["position_side"] == "long"


def test_a_rejected_native_stop_is_retried_until_it_rests(
        api, monkeypatch, store, fake_candles):
    """A placement the venue refuses is never booked as synced, so the next poll tries again."""
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}
    info.all_mids = lambda: {"BTC": "51500.0"}       # above the locked level, so nothing exits yet
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    # The venue throws on the first trigger placement, then accepts the next one.
    real_order, attempts = exchange.order, {"n": 0}

    def flaky_order(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("trigger rejected")
        return real_order(*args, **kwargs)

    exchange.order = flaky_order

    df = candles([100.0] * 320, freq="8h")           # flat: no rule can fire, only the lock acts
    fake_candles["df"] = df
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "sl-retry", "mode": "testnet", "capital_usd": 1000.0, "leverage": 2.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(timeframe="8h", buy_rules=[rule(value=1.0)],
                                  breakeven_trigger_pct=5.0,
                                  breakeven_offset_pct=2.0).model_dump(),
    }).json()["id"]
    # +5% of watermark on a 50,000 entry arms the profit lock at +2% (51,000).
    store.update_bot(bot_id, {"status": "running", "position_side": "long",
                              "position_size_btc": 0.02, "entry_price": 50_000.0,
                              "watermark": 52_500.0})

    now_ms = candle_ms(df, 319) + 8 * HOUR_MS

    # -- Tick 1: the placement fails, so nothing claims the stop is resting ---
    first = bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms)
    assert first.decision.action == "hold"
    assert first.decision.breakeven_armed is True
    assert first.decision.breakeven_stop_price == pytest.approx(51_000.0)
    assert attempts["n"] == 1
    warned = [e for e in store.list_events(bot_id) if e["kind"] == "order_warning"]
    assert len(warned) == 1 and warned[0]["level"] == "warning"
    assert "Native SL order failed" in warned[0]["data"]["warnings"][0]
    assert [e for e in store.list_events(bot_id) if e["kind"] == "native_sl_synced"] == []

    # -- Tick 2: the stop still reads as loose, so the 15 s poll retries ------
    second = bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms + 15_000)
    assert second.decision.breakeven_stop_price == pytest.approx(51_000.0)
    assert attempts["n"] == 2
    synced = [e for e in store.list_events(bot_id) if e["kind"] == "native_sl_synced"]
    assert len(synced) == 1 and synced[0]["level"] == "info"
    assert synced[0]["data"]["stop_loss_price"] == pytest.approx(51_000.0)
    assert synced[0]["data"]["warnings"] == []
    trigger = [c for c in exchange.calls if c[0] == "order"][-1]
    assert trigger[5] == {"trigger": {"triggerPx": 51_000.0, "isMarket": True, "tpsl": "sl"}}

    # -- Tick 3: it is where it belongs now; no third attempt ----------------
    bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms + 30_000)
    assert attempts["n"] == 2
    assert len([e for e in store.list_events(bot_id) if e["kind"] == "native_sl_synced"]) == 1
    assert len([e for e in store.list_events(bot_id) if e["kind"] == "order_warning"]) == 1
    assert store.get_bot(bot_id)["position_side"] == "long"


def test_live_open_clamps_the_margin_to_the_withdrawable_balance(
        api, monkeypatch, store, fake_candles):
    """A few cents of fee shortfall must cost a warning, never the trade."""
    info, exchange = FakeInfo(), FakeExchange()      # withdrawable: $1,000.00
    exchange.open_response = fill(0.0199, 50_000.0)
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    df = candles(LONG_CLOSES)
    fake_candles["df"] = df
    cfg = config(buy_rules=[rule(value=100.0)]).model_dump()
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "all-in", "mode": "testnet", "capital_usd": 1000.0, "leverage": 1.0,
        "max_position_usd": 5000.0, "max_daily_loss_pct": None, "strategy_config": cfg,
    }).json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, len(df) - 2)})

    opened = bot_runner.tick_bot_sync(bot_id, store, now_ms=last_ms(df) + HOUR_MS)
    assert opened.decision.action == "open_long"
    sent = next(c for c in exchange.calls if c[0] == "market_open")
    assert sent[3] == pytest.approx(round(995.0 / 50_000, 5))   # 995, not the configured 1,000
    clamped = next(e for e in store.list_events(bot_id) if e["kind"] == "margin_clamped")
    assert clamped["level"] == "warning"
    assert clamped["message"] == ("Clamped margin from $1,000.00 to $995.00 to match "
                                  "withdrawable balance")
    assert clamped["data"]["clamped_margin_usd"] == pytest.approx(995.0)

    # A bot well inside the withdrawable balance is never touched.
    modest = api.post("/bots/", headers=AUTH, json={
        "name": "modest", "mode": "testnet", "capital_usd": 100.0, "leverage": 1.0,
        "max_position_usd": 5000.0, "max_daily_loss_pct": None, "strategy_config": cfg,
    }).json()["id"]
    bot_runner.tick_bot_sync(modest, store, now_ms=last_ms(df) + HOUR_MS)
    assert [e for e in store.list_events(modest) if e["kind"] == "margin_clamped"] == []

    # Nor is a reversal: the snapshot it would clamp from still counts the collateral the close
    # leg is about to release.
    flipper = api.post("/bots/", headers=AUTH, json={
        "name": "flipper", "mode": "testnet", "capital_usd": 1000.0, "leverage": 1.0,
        "max_position_usd": 5000.0, "max_daily_loss_pct": None,
        "strategy_config": config(direction="both", buy_rules=[rule(value=100.0)],
                                  short_rules=[rule(value=100.0)]).model_dump(),
    }).json()["id"]
    store.update_bot(flipper, {"position_side": "short", "position_size_btc": 0.02,
                               "entry_price": 50_000.0})
    info.position = {"szi": "-0.02"}
    flipped = bot_runner.tick_bot_sync(flipper, store, now_ms=last_ms(df) + HOUR_MS)
    assert flipped.decision.action == "flip_short_to_long"
    assert [e for e in store.list_events(flipper) if e["kind"] == "margin_clamped"] == []


def test_missed_closed_candles_are_logged(api, store, fake_price, fake_candles):
    """Candles that closed while nobody was watching are recorded, with an exact count."""
    df = candles(COOLDOWN_CLOSES)
    fake_candles["df"] = df
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "gappy", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        # A buy rule that never fires, so only the candle bookkeeping moves.
        "strategy_config": config(buy_rules=[rule(value=1.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]

    bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert store.get_bot(bot_id)["last_candle_ms"] == candle_ms(df, 299)
    assert [e for e in store.list_events(bot_id) if e["kind"] == "missed_candle"] == []

    # Back after a reboot: candles 300 and 301 closed without ever being evaluated.
    bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 303))
    missed = next(e for e in store.list_events(bot_id) if e["kind"] == "missed_candle")
    assert missed["level"] == "warning"
    assert missed["data"] == {
        "prev_candle_ms": candle_ms(df, 299),
        "closed_candle_ms": candle_ms(df, 302),
        "missed_candles": 2,
    }
    assert "2 closed 1h candles" in missed["message"]

    # Catching up candle by candle logs nothing more.
    bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 304))
    assert len([e for e in store.list_events(bot_id) if e["kind"] == "missed_candle"]) == 1


def test_reconcile_books_an_external_close_and_clears_strays(
        api, monkeypatch, store, fake_candles):
    """A native Hyperliquid stop that fired between ticks still lands in the ledger."""
    info, exchange = FakeInfo(), FakeExchange()      # the venue reports flat
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    df = candles(LONG_CLOSES)
    fake_candles["df"] = df
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "stopped-out", "mode": "testnet", "capital_usd": 1000.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=1.0)]).model_dump(),
    }).json()["id"]
    store.update_bot(bot_id, {"status": "running", "position_side": "long",
                              "position_size_btc": 0.02, "entry_price": 49_000.0})

    outcome = bot_runner.tick_bot_sync(bot_id, store, now_ms=last_ms(df) + HOUR_MS)
    assert outcome.bot["position_side"] is None
    # 0.02 BTC from 49,000 to the 50,000 mid, minus Hyperliquid's 0.035% taker fee on the exit.
    expected = round(0.02 * 1_000.0 - 0.02 * 50_000 * 0.00035, 2)
    assert outcome.bot["realized_pnl_usd"] == pytest.approx(expected)
    assert outcome.bot["daily_pnl_usd"] == pytest.approx(expected)

    booked = next(o for o in store.list_orders(bot_id) if o["status"] == "reconciled")
    assert booked["action"] == "close" and booked["side"] == "long"
    assert booked["mode"] == "testnet"
    assert booked["size_btc"] == pytest.approx(0.02)
    assert booked["price"] == pytest.approx(50_000.0)
    assert booked["reason"] == "exchange_stop_or_manual"
    assert booked["realized_pnl_usd"] == pytest.approx(expected)

    # Any trigger the stop left resting behind is cancelled (and the ETH one is left alone).
    assert ("cancel", "BTC", 77) in exchange.calls
    assert not any(c[0] == "cancel" and c[2] == 88 for c in exchange.calls)

    event = next(e for e in store.list_events(bot_id) if e["kind"] == "position_reconciled")
    assert event["level"] == "warning"
    assert event["data"]["was_side"] == "long"
    assert event["data"]["was_size_btc"] == pytest.approx(0.02)
    assert event["data"]["estimated_pnl_usd"] == pytest.approx(expected)
    assert event["data"]["exit_candle_ms"] is not None


def test_only_one_live_bot_may_run_per_network(api, monkeypatch):
    """Testnet and mainnet each expose exactly one BTC perpetual account."""
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)
    cfg = config().model_dump()

    first = api.post("/bots/", headers=AUTH, json={
        "name": "live-a", "mode": "testnet", "strategy_config": cfg, "auto_start": True})
    assert first.status_code == 200 and first.json()["status"] == "running"

    clash = api.post("/bots/", headers=AUTH, json={
        "name": "live-b", "mode": "testnet", "strategy_config": cfg, "auto_start": True})
    assert clash.status_code == 409, clash.text
    assert "live-a" in clash.json()["detail"]

    # Creating it stopped is fine; starting it is what conflicts.
    second = api.post("/bots/", headers=AUTH, json={
        "name": "live-b", "mode": "testnet", "strategy_config": cfg}).json()["id"]
    blocked = api.post(f"/bots/{second}/start", headers=AUTH)
    assert blocked.status_code == 409 and "live-a" in blocked.json()["detail"]

    # Stop the first one and the slot frees up.
    api.post(f"/bots/{first.json()['id']}/stop", headers=AUTH)
    assert api.post(f"/bots/{second}/start", headers=AUTH).status_code == 200

    # The other network has its own slot...
    monkeypatch.setattr(settings, "hyperliquid_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_api_private_key", TEST_KEY)
    mainnet = api.post("/bots/", headers=AUTH, json={
        "name": "live-main", "mode": "mainnet", "strategy_config": cfg,
        "confirm_mainnet": True, "auto_start": True})
    assert mainnet.status_code == 200 and mainnet.json()["status"] == "running"

    # ...and switching a third bot onto an occupied network is refused the same way.
    spare = api.post("/bots/", headers=AUTH, json={
        "name": "spare", "strategy_config": cfg}).json()["id"]
    switched = api.post(f"/bots/{spare}/switch-mode", headers=AUTH,
                        json={"target_mode": "testnet"})
    assert switched.status_code == 409 and "live-b" in switched.json()["detail"]
    # Switching it over *stopped* is fine: nothing is contended until it polls.
    parked = api.post(f"/bots/{spare}/switch-mode", headers=AUTH,
                      json={"target_mode": "testnet", "auto_start": False})
    assert parked.status_code == 200
    assert parked.json()["bot"]["mode"] == "testnet"
    assert parked.json()["bot"]["status"] == "stopped"

    # Paper bots share nothing, so any number of them may run.
    for name in ("paper-a", "paper-b"):
        paper = api.post("/bots/", headers=AUTH, json={
            "name": name, "strategy_config": cfg, "auto_start": True})
        assert paper.status_code == 200 and paper.json()["status"] == "running"


def test_one_click_switch_between_testnet_and_mainnet(api, monkeypatch, store, fake_candles):
    """Flatten on the old network, switch, start and evaluate on the new one — in one call."""
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    for field, value in (("hyperliquid_testnet_account_address", TEST_ACCOUNT),
                         ("hyperliquid_testnet_api_private_key", TEST_KEY),
                         ("hyperliquid_account_address", TEST_ACCOUNT),
                         ("hyperliquid_api_private_key", TEST_KEY)):
        monkeypatch.setattr(settings, field, value)

    # The fake venue keeps reporting the position until it is actually closed.
    real_close = exchange.market_close

    def closing(*args, **kwargs):
        info.position = None
        return real_close(*args, **kwargs)

    exchange.market_close = closing

    df = candles(LONG_CLOSES)
    fake_candles["df"] = df
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "switcher", "mode": "testnet", "capital_usd": 1000.0,
        "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(value=1.0)]).model_dump(),
    }).json()["id"]
    store.update_bot(bot_id, {"status": "running", "position_side": "long",
                              "position_size_btc": 0.02, "entry_price": 49_000.0,
                              "daily_pnl_usd": -12.0, "last_candle_ms": 1234})

    # Mainnet always needs an explicit acknowledgement.
    unconfirmed = api.post(f"/bots/{bot_id}/switch-mode", headers=AUTH,
                           json={"target_mode": "mainnet"})
    assert unconfirmed.status_code == 422 and "confirm_mainnet" in unconfirmed.text
    assert store.get_bot(bot_id)["mode"] == "testnet"

    switched = api.post(f"/bots/{bot_id}/switch-mode", headers=AUTH,
                        json={"target_mode": "mainnet", "confirm_mainnet": True})
    assert switched.status_code == 200, switched.text
    bot = switched.json()["bot"]
    assert bot["mode"] == "mainnet" and bot["status"] == "running"
    assert bot["position_side"] is None
    assert bot["daily_pnl_usd"] == 0.0
    # The old testnet position was flattened, on the old network and under the old mode.
    assert ("market_close", "BTC", None, 0.005) in exchange.calls
    flattened = next(o for o in store.list_orders(bot_id) if o["reason"] == "mode_switch")
    assert flattened["mode"] == "testnet" and flattened["action"] == "close"

    event = next(e for e in store.list_events(bot_id) if e["kind"] == "mode_switched")
    assert event["level"] == "warning"
    assert event["data"] == {"from_mode": "testnet", "to_mode": "mainnet",
                             "auto_started": True, "flattened_previous": True}
    # It evaluated a candle on mainnet straight away, from a clean candle slate.
    assert switched.json()["signal"] is not None
    assert store.get_bot(bot_id)["last_candle_ms"] == last_ms(df)

    # Coming back the other way needs no confirmation at all.
    back = api.post(f"/bots/{bot_id}/switch-mode", headers=AUTH, json={"target_mode": "testnet"})
    assert back.status_code == 200, back.text
    assert back.json()["bot"]["mode"] == "testnet"
    assert back.json()["bot"]["status"] == "running"
    assert [e["data"]["to_mode"] for e in store.list_events(bot_id)
            if e["kind"] == "mode_switched"] == ["testnet", "mainnet"]


def test_switch_mode_refuses_to_abandon_an_open_position(api, monkeypatch, store, fake_candles):
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "holder", "mode": "testnet", "capital_usd": 1000.0,
        "strategy_config": config().model_dump()}).json()["id"]
    store.update_bot(bot_id, {"position_side": "long", "position_size_btc": 0.02,
                              "entry_price": 49_000.0})

    refused = api.post(f"/bots/{bot_id}/switch-mode", headers=AUTH,
                       json={"target_mode": "paper", "close_position": False})
    assert refused.status_code == 409
    assert "close_position" in refused.json()["detail"]
    assert store.get_bot(bot_id)["mode"] == "testnet"


def test_switch_mode_to_paper_resets_the_simulated_balance(api, store, fake_price, fake_candles):
    fake_price["price"] = 200.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "to-paper", "capital_usd": 400.0, "max_daily_loss_pct": None,
        "strategy_config": config().model_dump()}).json()["id"]
    store.update_bot(bot_id, {"mode": "mainnet", "paper_equity_usd": 0.0})

    switched = api.post(f"/bots/{bot_id}/switch-mode", headers=AUTH,
                        json={"target_mode": "paper", "auto_start": False})
    assert switched.status_code == 200, switched.text
    bot = switched.json()["bot"]
    assert bot["mode"] == "paper" and bot["status"] == "stopped"
    assert bot["paper_equity_usd"] == pytest.approx(400.0)
    assert bot["last_candle_ms"] is None


def test_hyperliquid_trigger_price_respects_five_sig_figs(monkeypatch):
    info, exchange = FakeInfo(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    broker = hyperliquid_client.HyperliquidBroker("testnet", TEST_ACCOUNT, TEST_KEY)
    assert broker._format_trigger_price(45123.45) == 45123.0
    assert broker._format_trigger_price(102345.6) == 102350.0
    assert broker._format_trigger_price(9876.54) == 9876.5


def test_emergency_flatten_closes_desynced_venue_position(api, monkeypatch, store):
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02", "pnl": "10.0"}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "desync", "mode": "testnet", "capital_usd": 1000.0,
        "strategy_config": config().model_dump(), "auto_start": True,
    }).json()["id"]
    # Local DB thinks position_side is None, while Hyperliquid actually holds 0.02 BTC.
    resp = api.post(f"/bots/{bot_id}/flatten", headers=AUTH)
    assert resp.status_code == 200
    assert ("market_close", "BTC", None, 0.005) in exchange.calls
    assert resp.json()["bot"]["status"] == "stopped"
    assert len(resp.json()["orders"]) == 1


def test_flip_persists_close_even_if_open_leg_fails(api, monkeypatch, store, fake_candles):
    info, exchange = FakeInfo(), FakeExchange()
    info.position = {"szi": "0.02", "pnl": "5.0"}
    exchange.open_response = {"status": "ok", "response": {"data": {"statuses": [{"error": "Insufficient margin"}]}}}
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)

    cfg = config(
        direction="both",
        buy_rules=[rule(value=1.0)],
        sell_rules=[rule(comparator="<", value=200.0)],
        short_rules=[rule(comparator="<", value=200.0)],
        cover_rules=[rule(value=1.0)],
    ).model_dump()
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "flip-fail", "mode": "testnet", "capital_usd": 1000.0,
        "strategy_config": cfg, "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"position_side": "long", "position_size_btc": 0.02, "entry_price": 49_000.0})

    resp = api.post(f"/bots/{bot_id}/tick", headers=AUTH)
    assert resp.status_code == 502  # open leg rejected
    reloaded = store.get_bot(bot_id)
    assert reloaded["position_side"] is None
    assert reloaded["position_size_btc"] == 0.0
    assert reloaded["consecutive_errors"] == 1


# ── Execution monitor ────────────────────────────────────────────────────────

@pytest.fixture
def monitor_market(monkeypatch, fake_candles, fake_price):
    """Serve the same candles and live price to the monitor as to the runner."""
    monkeypatch.setattr(
        bot_monitor, "get_btc_data",
        lambda timeframe="1h", lookback_days=365, start_date=None, end_date=None:
            fake_candles["df"],
    )
    monkeypatch.setattr(bot_monitor, "get_intrabar_data", lambda *a, **k: None)
    monkeypatch.setattr(bot_monitor, "get_btc_mid_price",
                        lambda network="mainnet": fake_price["price"])
    return fake_candles


# Flat for 318 candles, then one bar that clears the trend EMA by more than the 1% entry buffer,
# so exactly one entry exists and it is on the most recently closed candle.
FLAGSHIP_BREAKOUT = [100.0] * 318 + [100.0, 112.0]


def flagship_bot(api, **overrides) -> str:
    """An 8H EMA 105/60 + Drawdown(120) + Profit-Lock bot, created through the API."""
    payload = {
        "name": "flagship", "capital_usd": 1000.0, "leverage": 2.0,
        "max_position_usd": 5000.0, "max_daily_loss_pct": None,
        "strategy_config": flagship_config(PROFIT_LOCK_FLAGSHIPS["8h"]).model_dump(),
    }
    payload.update(overrides)
    created = api.post("/bots/", headers=AUTH, json=payload)
    assert created.status_code == 200, created.text
    return created.json()["id"]


def test_monitor_reports_a_healthy_in_sync_flagship_bot(api, store, fake_price, monitor_market):
    """The 8H flagship, live and behaving: every section agrees with the strategy."""
    df = recent_candles(FLAGSHIP_BREAKOUT, freq="8h")
    monitor_market["df"] = df
    fake_price["price"] = 112.0

    bot_id = flagship_bot(api)
    # It has been live since two candles before the breakout, so the shadow window is meaningful.
    store.update_bot(bot_id, {
        "status": "running",
        "created_at": iso_ms(candle_ms(df, 317)),
        "last_candle_ms": candle_ms(df, 318),
    })

    opened = bot_runner.tick_bot_sync(bot_id, store)
    assert opened.decision.action == "open_long"
    assert store.get_bot(bot_id)["entry_price"] == pytest.approx(112.0)

    # +5.4%: past the +5% trigger, so the profit lock is armed at +2%.
    fake_price["price"] = 118.0
    armed = bot_runner.tick_bot_sync(bot_id, store)
    assert armed.decision.action == "hold" and armed.decision.breakeven_armed is True

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    assert body["health"] == "healthy", body["alerts"]
    assert body["alerts"] == []
    assert body["mode"] == "paper" and body["status"] == "running"

    execution = body["execution"]
    assert execution["poll_interval_sec"] == 15
    assert execution["candle_lag_count"] == 0
    assert execution["missed_candles_logged"] == 0
    assert execution["error_events_24h"] == 0
    assert execution["consecutive_errors"] == 0
    assert execution["last_candle_ms"] == execution["latest_closed_candle_ms"] == last_ms(df)
    # The next close is always at least one candle past the last one that closed.
    assert execution["next_candle_close_ms"] >= last_ms(df) + 2 * 8 * HOUR_MS
    assert execution["heartbeat_age_sec"] is not None and execution["heartbeat_age_sec"] < 60

    parity = body["parity"]
    assert parity["window_candles"] == 3           # candles 317, 318 and the breakout
    assert parity["expected_side"] == "long" and parity["actual_side"] == "long"
    assert parity["expected_entry_price"] == pytest.approx(112.0)
    assert parity["expected_trades"] == 1
    assert parity["matched_orders"] == 1
    assert parity["missed_trades"] == []
    assert parity["avg_slippage_bps"] == pytest.approx(0.0)
    assert parity["in_sync"] is True

    rules = {item["label"]: item for item in body["progress"]["rules"]}
    assert set(rules) == {
        "Price > EMA(105) (+1%)", "Price < EMA(105) (-1%)",
        "Price < EMA(60) (-1%)", "Price > EMA(60) (+1%)",
        "Drawdown(120) > 30%",
    }
    entry_rule = rules["Price > EMA(105) (+1%)"]
    assert entry_rule["section"] == "buy" and entry_rule["unit"] == "price"
    assert entry_rule["met"] is True                    # measured against the live 118, not 112
    assert entry_rule["lhs_value"] == pytest.approx(118.0)
    assert entry_rule["distance_pct"] > 0
    assert rules["Price < EMA(105) (-1%)"]["met"] is False
    drawdown = rules["Drawdown(120) > 30%"]
    assert drawdown["section"] == "short_filter" and drawdown["unit"] == "pct"
    assert drawdown["rhs_value"] == pytest.approx(30.0) and drawdown["met"] is False
    assert drawdown["distance_pct"] == pytest.approx(drawdown["lhs_value"] - 30.0)

    progress = body["progress"]
    assert progress["btc_price"] == pytest.approx(118.0)
    assert progress["position_side"] == "long"
    assert progress["cooldown_total_candles"] == 6 and progress["cooldown_remaining_candles"] == 0

    protection = progress["protection"]
    assert protection["entry_price"] == pytest.approx(112.0)
    assert protection["watermark"] == pytest.approx(118.0)
    assert protection["stop_loss_price"] == pytest.approx(round(112.0 * 0.78, 2))
    assert protection["breakeven_trigger_price"] == pytest.approx(round(112.0 * 1.05, 2))
    assert protection["breakeven_lock_price"] == pytest.approx(round(112.0 * 1.02, 2))
    assert protection["breakeven_armed"] is True
    assert protection["breakeven_progress_pct"] == pytest.approx(100.0)
    assert protection["effective_stop_price"] == pytest.approx(round(112.0 * 1.02, 2))
    assert protection["liquidation_price"] == pytest.approx(round(112.0 * (1 - 0.995 / 2), 2))
    assert protection["take_profit_price"] is None     # the flagship has no take profit

    performance = body["performance"]
    assert performance["capital_usd"] == pytest.approx(1000.0)
    assert performance["total_orders"] == 1 and performance["closed_trades"] == 0
    assert performance["realized_pnl_usd"] == pytest.approx(0.0)
    assert performance["unrealized_pnl_usd"] > 0
    assert performance["current_equity_usd"] == pytest.approx(
        1000.0 + performance["unrealized_pnl_usd"])
    assert performance["roi_pct"] > 0
    curve = performance["equity_curve"]
    assert len(curve) == 2
    assert curve[0]["equity"] == pytest.approx(1000.0)
    assert curve[-1]["equity"] == pytest.approx(performance["current_equity_usd"])
    assert curve[-1]["timestamp"] == body["checked_at"]


def test_monitor_flags_a_stale_heartbeat_and_candle_lag(api, store, fake_price, monitor_market):
    df = recent_candles([100.0] * 320, freq="8h")      # flat: the strategy stays in cash
    monitor_market["df"] = df
    fake_price["price"] = 100.0
    tf_ms = 8 * HOUR_MS

    bot_id = flagship_bot(api, name="stalled", auto_start=True)
    store.update_bot(bot_id, {
        "last_heartbeat_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
        "last_candle_ms": last_ms(df) - 3 * tf_ms,
    })
    store.add_event(bot_id, "missed_candle", "2 closed 8h candles elapsed without being evaluated",
                    level="warning", data={"missed_candles": 2})

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    codes = {alert["code"] for alert in body["alerts"]}
    assert {"stale_heartbeat", "candle_lag", "missed_candle"} <= codes
    assert body["health"] == "critical"
    assert body["execution"]["candle_lag_count"] == 3
    assert body["execution"]["missed_candles_logged"] == 1
    assert body["execution"]["heartbeat_age_sec"] >= 7_000
    assert body["execution"]["warning_events_24h"] >= 1
    # The strategy itself has nothing to do on a flat market, so parity is still clean.
    assert body["parity"]["expected_side"] is None and body["parity"]["in_sync"] is True


def test_monitor_warns_about_a_running_bot_with_a_recent_execution_error(
        api, store, fake_price, monitor_market):
    """A rejected order must never leave a green "Synced" badge above a red error box."""
    monitor_market["df"] = recent_candles([100.0] * 320, freq="8h")
    fake_price["price"] = 100.0

    bot_id = flagship_bot(api, name="rejected", auto_start=True)
    store.update_bot(bot_id, {
        "consecutive_errors": 1,
        "last_error": "Opening the position was rejected",
    })

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    assert body["status"] == "running"
    assert body["health"] == "warning", body["alerts"]
    alert = next(a for a in body["alerts"] if a["code"] == "execution_error")
    assert alert["severity"] == "warning"
    assert alert["title"] == "Recent execution error"
    assert alert["detail"] == "Opening the position was rejected"
    assert body["execution"]["consecutive_errors"] == 1


def test_monitor_detects_position_drift_and_missed_trades(api, store, fake_price, monitor_market):
    """A bot that slept through its entry reports the drift *and* the order it never placed."""
    df = recent_candles(FLAGSHIP_BREAKOUT, freq="8h")
    monitor_market["df"] = df
    fake_price["price"] = 112.0

    bot_id = flagship_bot(api, name="drifted")
    store.update_bot(bot_id, {"status": "running", "created_at": iso_ms(candle_ms(df, 317))})
    # ...and it never ticked, so it sits flat while the strategy is long.

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    parity = body["parity"]
    assert parity["window_candles"] == 3
    assert parity["expected_side"] == "long"
    assert parity["expected_entry_price"] == pytest.approx(112.0)
    assert parity["actual_side"] is None
    assert parity["in_sync"] is False
    assert parity["matched_orders"] == 0
    assert len(parity["missed_trades"]) == 1
    missed = parity["missed_trades"][0]
    assert missed["action"] == "open" and missed["side"] == "long"
    assert missed["expected_price"] == pytest.approx(112.0)
    assert missed["reason"] == "buy_rule"

    codes = {alert["code"] for alert in body["alerts"]}
    assert "position_drift" in codes and "missed_trade" in codes
    assert body["health"] == "critical"
    drift = next(a for a in body["alerts"] if a["code"] == "position_drift")
    assert drift["severity"] == "critical" and "long" in drift["detail"]


def test_monitor_works_for_a_brand_new_bot_with_no_orders(api, store, fake_price, monitor_market):
    """A freshly created bot answers cleanly: no orders, no window, nothing to be out of sync."""
    monitor_market["df"] = recent_candles([100.0] * 320, freq="8h")
    fake_price["price"] = 100.0
    bot_id = flagship_bot(api, name="newborn")

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    assert body["health"] == "healthy" and body["status"] == "stopped"
    assert body["parity"]["window_candles"] == 0
    assert body["parity"]["expected_side"] is None
    assert body["parity"]["in_sync"] is True
    assert body["parity"]["missed_trades"] == []
    assert body["progress"]["position_side"] is None
    assert body["progress"]["protection"]["entry_price"] is None
    assert body["progress"]["protection"]["breakeven_armed"] is False
    assert len(body["progress"]["rules"]) == 5
    assert body["performance"]["total_orders"] == 0
    assert body["performance"]["current_equity_usd"] == pytest.approx(1000.0)
    assert body["performance"]["max_drawdown_pct"] == pytest.approx(0.0)
    assert body["execution"]["candle_lag_count"] == 0


def test_monitor_degrades_when_market_data_is_unavailable(
        api, store, monkeypatch, fake_price, monitor_market):
    """Binance being down must not blind the whole monitor — it reports and carries on."""
    monitor_market["df"] = recent_candles([100.0] * 320, freq="8h")
    bot_id = flagship_bot(api, name="offline")

    def boom(*args, **kwargs):
        raise MarketDataError("Binance is down")

    monkeypatch.setattr(bot_monitor, "get_btc_data", boom)
    monkeypatch.setattr(bot_monitor, "get_btc_mid_price", boom)

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    codes = {alert["code"] for alert in body["alerts"]}
    assert {"market_data_unavailable", "price_unavailable"} <= codes
    assert body["health"] == "warning"
    assert body["progress"]["rules"] == []
    assert body["progress"]["btc_price"] is None
    assert body["parity"]["detail"] == "No market data available for a shadow comparison"
    # Everything that needs no market data is still reported.
    assert body["performance"]["capital_usd"] == pytest.approx(1000.0)
    assert body["execution"]["poll_interval_sec"] == 15


def test_monitor_is_behind_authentication(client, secret, fake_db):
    bot_id = client.post("/bots/", headers=AUTH, json={
        "name": "guarded", "strategy_config": config().model_dump()}).json()["id"]
    assert client.get(f"/bots/{bot_id}/monitor").status_code == 401
    assert client.get("/bots/does-not-exist/monitor", headers=AUTH).status_code == 404


def test_live_signal_enforces_atr_stop_loss_and_time_stop():
    """Live bots honour Engine v6 stop_loss_atr and time_stop_candles identically to backtests."""
    df = recent_candles([100.0] * 30, freq="1h")
    now_ms = int(df["timestamp"].iloc[-1].value // 1_000_000) + 3_600_000
    # 1) ATR stop loss: candle highs/lows are ±1 around 100 -> ATR ≈ 2.0, so 1.5×ATR SL ≈ 97.
    cfg_atr = config(
        buy_rules=[rule(value=50.0)],
        sell_rules=[],
        stop_loss_atr=1.5,
        trailing_stop_atr_period=5,
        timeframe="1h",
    )
    dec_sl = evaluate_live_signal(
        df, cfg_atr, current_side="long", current_entry_price=100.0,
        current_watermark=100.0, last_candle_ms=None, live_price=95.0, now_ms=now_ms,
    )
    assert dec_sl.action == "close_long" and dec_sl.reason == "stop_loss"

    # 2) Time stop: entered 4 bars before the latest closed candle, time_stop_candles=3 -> closes!
    last_bar_ms = int(df["timestamp"].iloc[-1].value // 1_000_000)
    entry_ms = last_bar_ms - 3 * 3_600_000
    cfg_ts = config(
        buy_rules=[rule(value=50.0)],
        sell_rules=[],
        time_stop_candles=3,
        timeframe="1h",
    )
    dec_ts = evaluate_live_signal(
        df, cfg_ts, current_side="long", current_entry_price=100.0,
        current_watermark=100.0, last_candle_ms=None, live_price=101.0,
        now_ms=now_ms, entry_time_ms=entry_ms,
    )
    assert dec_ts.action == "close_long" and dec_ts.reason == "time_stop"


def test_hyperliquid_broker_cleans_502_html_and_retries_reads_only(monkeypatch):
    """502 HTML pages format cleanly without nginx markup; reads retry, orders never retry."""
    class FakeServerError(Exception):
        def __init__(self, status_code, body):
            super().__init__(status_code, body)
            self.status_code = status_code

    monkeypatch.setattr(hyperliquid_client, "HL_RETRY_DELAYS", (0.0, 0.0))
    broker = HyperliquidBroker("testnet", TEST_ACCOUNT, TEST_KEY)

    html_err = FakeServerError(
        502,
        "<html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1></body></html>",
    )
    cleaned = broker._safe(html_err)
    assert "502 Bad Gateway" in cleaned
    assert "<html" not in cleaned.lower()
    assert TEST_KEY not in cleaned

    # Read calls retry transient 502s and succeed when upstream recovers.
    read_attempts = {"n": 0}

    def flaky_mids():
        read_attempts["n"] += 1
        if read_attempts["n"] < 2:
            raise html_err
        return {"BTC": "95000.0"}

    class FakeInfo:
        all_mids = staticmethod(flaky_mids)

    broker._info = FakeInfo()
    assert broker.mid_price() == pytest.approx(95000.0)
    assert read_attempts["n"] == 2

    # Non-idempotent order calls NEVER auto-retry on 502 (prevents duplicate fills).
    order_attempts = {"n": 0}

    def failing_order():
        order_attempts["n"] += 1
        raise html_err

    with pytest.raises(BrokerOrderError, match="502 Bad Gateway"):
        broker._call("Opening the position", failing_order)
    assert order_attempts["n"] == 1


# ── Launch wait-for-next-signal ──────────────────────────────────────────────

def test_bot_waits_for_next_signal_after_launch_mid_trend(api, store, fake_price, fake_candles):
    """Launching while a signal is already active must not jump mid-trend; it waits for reset."""
    # Closes: 299 warm-up at 150, then 2 bars at 90 (short active), 1 bar at 150 (reset), 1 bar at 90 (fresh).
    df = candles([150.0] * 299 + [90.0, 90.0, 150.0, 90.0])
    fake_candles["df"] = df
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "wait-short", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        "strategy_config": config(
            direction="short",
            short_rules=[rule(comparator="<", value=100.0)],
            cover_rules=[rule(comparator=">", value=140.0)],
        ).model_dump(),
        "auto_start": True,
    }).json()["id"]

    # Tick 1 (candle 299 closed at 90): baseline arms and records short as already active.
    t1 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert t1.decision.action == "hold" and t1.decision.reason == "waiting_for_next_signal"
    assert store.get_bot(bot_id)["position_side"] is None
    armed_event = next(e for e in store.list_events(bot_id) if e["kind"] == "launch_armed")
    assert armed_event["data"]["awaiting_reset_sides"] == ["short"]

    # Tick 2 (candle 300 closed at 90 — STILL the same pre-launch downtrend): stays flat.
    t2 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 301))
    assert t2.decision.action == "hold" and t2.decision.reason == "waiting_for_next_signal"
    assert store.get_bot(bot_id)["position_side"] is None

    # Tick 3 (candle 301 closed at 150 — pre-launch short signal clears): logs signal_reset.
    fake_price["price"] = 150.0
    t3 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 302))
    assert t3.decision.action == "hold" and t3.decision.reason == "no_signal"
    reset_event = next(e for e in store.list_events(bot_id) if e["kind"] == "signal_reset")
    assert reset_event["data"]["cleared_sides"] == ["short"]
    assert reset_event["data"]["awaiting_reset_sides"] == []

    # Tick 4 (candle 302 closed at 90 — genuinely fresh short signal): opens short!
    fake_price["price"] = 90.0
    t4 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 302) + HOUR_MS)
    assert t4.decision.action == "open_short" and t4.decision.reason == "short_rule"
    assert store.get_bot(bot_id)["position_side"] == "short"


def test_bot_launched_mid_short_still_takes_fresh_long_immediately(
        api, store, fake_price, fake_candles):
    """Suppressing a pre-launch short must never block a genuinely fresh long signal."""
    # Candle 299: 90 (short active, long inactive). Candle 300: 200 (long fires fresh).
    df = candles([120.0] * 299 + [90.0, 200.0])
    fake_candles["df"] = df
    fake_price["price"] = 90.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "fresh-opposite", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        "strategy_config": config(
            direction="both",
            buy_rules=[rule(comparator=">", value=180.0)],
            short_rules=[rule(comparator="<", value=100.0)],
        ).model_dump(),
        "auto_start": True,
    }).json()["id"]

    t1 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert t1.decision.action == "hold" and t1.decision.reason == "waiting_for_next_signal"
    assert store.get_bot(bot_id)["position_side"] is None

    fake_price["price"] = 200.0
    t2 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + HOUR_MS)
    assert t2.decision.action == "open_long" and t2.decision.reason == "buy_rule"
    assert store.get_bot(bot_id)["position_side"] == "long"


def test_bot_launched_flat_waits_for_next_closed_candle(api, store, fake_price, fake_candles):
    """Launched with no active signal: skips pre-launch candle, opens on the next closed candle."""
    df = candles([150.0] * 300 + [90.0])
    fake_candles["df"] = df
    fake_price["price"] = 150.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "flat-launch", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(comparator="<", value=100.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]

    t1 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert t1.decision.action == "hold" and t1.decision.reason == "waiting_for_next_signal"
    armed_event = next(e for e in store.list_events(bot_id) if e["kind"] == "launch_armed")
    assert armed_event["data"]["awaiting_reset_sides"] == []

    # Same candle again stays idempotent.
    t1_again = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + 15_000)
    assert t1_again.decision.reason == "already_evaluated"

    # Very next closed candle triggers the buy rule -> opens immediately.
    fake_price["price"] = 90.0
    t2 = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300) + HOUR_MS)
    assert t2.decision.action == "open_long" and t2.decision.reason == "buy_rule"


def test_restarting_a_stopped_flat_bot_waits_for_next_signal(api, store, fake_price, fake_candles):
    """Stopping a flat bot and starting it again resets the baseline so it waits for a fresh signal."""
    df = candles([150.0] * 299 + [90.0, 90.0])
    fake_candles["df"] = df
    fake_price["price"] = 150.0
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "restart-flat", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        "strategy_config": config(buy_rules=[rule(comparator="<", value=100.0)]).model_dump(),
        "auto_start": True,
    }).json()["id"]

    # Arm at candle 298 (150), then stop the bot.
    bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 299))
    api.post(f"/bots/{bot_id}/stop", headers=AUTH)

    # While stopped, candle 299 closed at 90 (buy active). Restarting must re-arm, not jump in!
    restarted = api.post(f"/bots/{bot_id}/start", headers=AUTH).json()
    assert restarted["status"] == "running"
    assert restarted["last_candle_ms"] is None

    fake_price["price"] = 90.0
    t_after = bot_runner.tick_bot_sync(bot_id, store, now_ms=candle_ms(df, 300))
    assert t_after.decision.action == "hold" and t_after.decision.reason == "waiting_for_next_signal"
    assert store.get_bot(bot_id)["position_side"] is None


def test_monitor_parity_is_in_sync_while_waiting_for_pre_launch_signal_reset(
        api, store, fake_price, monitor_market):
    """A bot intentionally waiting for a pre-launch trend to clear must report In Sync, not drift."""
    df = recent_candles(FLAGSHIP_BREAKOUT, freq="8h")
    monitor_market["df"] = df
    fake_price["price"] = 112.0

    bot_id = flagship_bot(api)
    store.update_bot(bot_id, {"status": "running"})

    # First tick arms on the already-active breakout without opening.
    armed = bot_runner.tick_bot_sync(bot_id, store)
    assert armed.decision.action == "hold" and armed.decision.reason == "waiting_for_next_signal"
    assert store.get_bot(bot_id)["position_side"] is None

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    assert body["parity"]["in_sync"] is True
    assert body["parity"]["missed_trades"] == []
    assert "pre-launch signal" in body["parity"]["detail"]
