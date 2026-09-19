"""
Pytest version of the live ``nexrade.Spot`` smoke test.

Each numbered section in the original script-style file is now its own
parametrized test (where it makes sense) or a single test. All public
calls are exercised; failures surface as normal pytest failures.

Marked ``integration`` — runs by default against the live public APIs.
Pass ``--skip-integration`` to opt out for offline CI runs.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

import nexrade

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ── Module-level state shared between tests ──────────────────────────────
# The original script built a single `spot` instance and reused it.
# We mirror that with a module-scoped fixture so the cache lookups line
# up with the original behavior.
@pytest.fixture(scope="module")
def spot() -> nexrade.Spot:
    return nexrade.Spot({
        "exchanges": ["mexc", "bybit", "gate"],
        "is_show_error": False,
    })


@pytest.fixture(scope="module")
def spot_all() -> nexrade.Spot:
    return nexrade.Spot({
        "exchanges": "all",
        "is_show_error": False,
        "scraping": nexrade.http(),
    })


def test_spot_all_skips_ascendex_by_default() -> None:
    spot = nexrade.Spot({
        "exchanges": "all",
        "is_show_error": False,
        "max_workers": 0,
    })
    assert "ascendex" not in spot.list()


def test_spot_skip_exchanges_flag() -> None:
    spot = nexrade.Spot({
        "exchanges": ["mexc", "bybit", "gate"],
        "skip_exchanges": ["bybit", "gate_spot"],
        "is_show_error": False,
        "max_workers": 0,
    })
    assert list(spot.list()) == ["mexc"]


def test_spot_skip_exchange_alias_and_opt_in() -> None:
    spot = nexrade.Spot({
        "exchanges": ["mexc", "bybit"],
        "skip_exchange": "mexc",
        "is_show_error": False,
        "max_workers": 0,
    })
    assert list(spot.list()) == ["bybit"]

def test_package_meta() -> None:
    assert hasattr(nexrade, "__version__")
    assert nexrade.Spot is not None
    assert nexrade.Futures is not None
    assert nexrade.exchange is not None
    assert nexrade.future_exchange is not None
    assert nexrade.Coingecko is not None
    assert nexrade.CoinMarketCap is not None


# ── 2. Lazy single-exchange class loading ───────────────────────────────

def test_lazy_class_loading() -> None:
    assert nexrade.Mexc is nexrade.mexc
    assert nexrade.Bybit is not None
    assert nexrade.Gate is not None
    assert nexrade.Binance is nexrade.BinanceSpot


# ── 3. exchange() factory ───────────────────────────────────────────────

@pytest.mark.integration
def test_exchange_factory_public_mexc() -> None:
    mexc = nexrade.exchange("mexc")
    price = mexc.get_price("BTCUSDT")
    assert price and price > 0


@pytest.mark.integration
def test_exchange_factory_public_mexc_eth() -> None:
    mexc = nexrade.exchange("mexc")
    price = mexc.get_price("ETHUSDT")
    assert price and price > 0


# ── 4. Direct class instantiation ──────────────────────────────────────

@pytest.mark.integration
def test_direct_bybit_get_price() -> None:
    bybit = nexrade.Bybit({})
    price = bybit.get_price("BTCUSDT")
    assert price and price > 0


@pytest.mark.integration
def test_direct_gate_get_price() -> None:
    gate = nexrade.Gate({})
    price = gate.get_price("BTCUSDT")
    assert price and price > 0


# ── 5. Spot multi-exchange ─────────────────────────────────────────────

def test_spot_list_methods(spot: nexrade.Spot) -> None:
    listing = spot.list()
    assert isinstance(listing, dict)
    assert all(v in ("auth", "public") for v in listing.values())
    assert isinstance(spot.list_public(), list)
    assert isinstance(spot.list_auth(), list)
    assert isinstance(spot.list_providers(), list)


@pytest.mark.integration
def test_spot_mexc_get_price(spot: nexrade.Spot) -> None:
    price = spot.mexc.get_price("BTCUSDT")
    assert price and price > 0


@pytest.mark.integration
def test_spot_bybit_spot_get_price(spot: nexrade.Spot) -> None:
    price = spot["bybit_spot"].get_price("BTCUSDT")
    assert price and price > 0


@pytest.mark.integration
def test_spot_gate_get_price(spot: nexrade.Spot) -> None:
    price = spot["gate"].get_price("BTCUSDT")
    assert price and price > 0


# ── 6. Cross-exchange helpers ───────────────────────────────────────────

@pytest.mark.integration
def test_spot_all_prices(spot: nexrade.Spot) -> None:
    prices = spot.all_prices("BTCUSDT")
    assert isinstance(prices, dict)
    assert len(prices) > 0


@pytest.mark.integration
def test_spot_best_ask(spot: nexrade.Spot) -> None:
    exchange, ask = spot.best_ask("BTCUSDT")
    if exchange is not None:
        assert ask > 0


@pytest.mark.integration
def test_spot_best_bid(spot: nexrade.Spot) -> None:
    exchange, bid = spot.best_bid("BTCUSDT")
    if exchange is not None:
        assert bid > 0


# ── 7. Data providers ──────────────────────────────────────────────────

@pytest.mark.integration
def test_coingecko_get_price() -> None:
    cg = nexrade.Coingecko({})
    price = cg.get_price("BTC")
    assert price is not None


@pytest.mark.integration
def test_coingecko_get_market_data() -> None:
    cg = nexrade.Coingecko({})
    data = cg.get_market_data("BTC")
    assert data is not None


@pytest.mark.integration
def test_coingecko_get_trending() -> None:
    cg = nexrade.Coingecko({})
    trending = cg.get_trending() or []
    assert isinstance(trending, list)


@pytest.mark.integration
def test_spot_coingecko_get_price(spot: nexrade.Spot) -> None:
    price = spot.coingecko.get_price("ETH")
    assert price is not None


def test_dexscreener_registered(spot: nexrade.Spot) -> None:
    assert "dexscreener" in spot.list_providers()
    # Every documented access style resolves to the same instance
    assert spot.dexscreener is spot["dexscreener"] is spot["dexscreener_spot"]
    assert spot.get("dexscreener") is spot.dexscreener


@pytest.mark.integration
def test_dexscreener_get_price() -> None:
    dex = nexrade.DexScreener({})
    price = dex.get_price("WETH")
    assert price is not None


@pytest.mark.integration
def test_dexscreener_get_market_data() -> None:
    dex = nexrade.DexScreener({})
    data = dex.get_market_data("PEPE") or {}
    assert isinstance(data, dict)
    if data:
        assert data["symbol"] == "PEPE"
        assert data["chain"] and data["pair_address"]


@pytest.mark.integration
def test_dexscreener_search() -> None:
    dex = nexrade.DexScreener({})
    results = dex.search("pepe") or []
    assert isinstance(results, list)


@pytest.mark.integration
def test_dexscreener_get_pair() -> None:
    # Long-running PEPE/SOL pool on Raydium — stable pair address
    dex = nexrade.DexScreener({})
    pool = dex.get_pair("solana", "FCEnSxyJfRSKsz6tASUENCsfGwKgkH6YuRn1AMmyHhZn")
    assert isinstance(pool, dict)
    if pool:
        assert pool["chain"] == "solana"
        assert pool["price"] > 0


@pytest.mark.integration
def test_dexscreener_get_markets() -> None:
    dex = nexrade.DexScreener({})
    markets = dex.get_markets(limit=5) or []
    assert isinstance(markets, list)
    if markets:
        # Synthesized from the boosted-token feed: DEX-scoped, never ranked
        assert markets[0]["volume_24h"] >= markets[-1]["volume_24h"]


@pytest.mark.integration
def test_dexscreener_get_boosts() -> None:
    dex = nexrade.DexScreener({})
    boosts = dex.get_boosts() or []
    assert isinstance(boosts, list)
    if boosts:
        assert boosts[0]["chain"] and boosts[0]["token_address"]


@pytest.mark.integration
def test_dexscreener_price_never_raises() -> None:
    dex = nexrade.DexScreener({"is_show_error": False})
    assert dex.get_price("NOT_A_REAL_TOKEN_ZZZQKX") == 0
    assert dex.get_market_data("") == {}
    assert dex.get_pair("solana", "") == dex.error_message
    assert dex.get_tokens("solana", []) == []


def test_coinpaprika_registered(spot: nexrade.Spot) -> None:
    assert "coinpaprika" in spot.list_providers()
    # Every documented access style resolves to the same instance
    assert spot.coinpaprika is spot["coinpaprika"] is spot["coinpaprika_spot"]
    assert spot.get("coinpaprika") is spot.coinpaprika


@pytest.mark.integration
def test_coinpaprika_get_price() -> None:
    cp = nexrade.CoinPaprika({})
    price = cp.get_price("BTC")
    assert price and price > 0


@pytest.mark.integration
def test_coinpaprika_get_market_data() -> None:
    cp = nexrade.CoinPaprika({})
    data = cp.get_market_data("ETH") or {}
    assert isinstance(data, dict)
    if data:
        assert data["symbol"] == "ETH"
        assert data["id"] == "eth-ethereum"
        assert data["rank"] > 0


@pytest.mark.integration
def test_coinpaprika_get_markets_ranked() -> None:
    cp = nexrade.CoinPaprika({})
    markets = cp.get_markets(limit=10) or []
    assert isinstance(markets, list)
    if markets:
        # /tickers is genuinely market-cap ranked (unlike the DEX/oracle providers)
        ranks = [m["rank"] for m in markets]
        assert ranks == sorted(ranks)


@pytest.mark.integration
def test_coinpaprika_global_market() -> None:
    cp = nexrade.CoinPaprika({})
    g = cp.get_global_market() or {}
    assert isinstance(g, dict)
    if g:
        assert g["total_market_cap"] > 0
        assert g["btc_dominance"] > 0


@pytest.mark.integration
def test_coinpaprika_search() -> None:
    cp = nexrade.CoinPaprika({})
    results = cp.search("eth") or []
    assert isinstance(results, list)


@pytest.mark.integration
def test_coinpaprika_klines() -> None:
    cp = nexrade.CoinPaprika({})
    candles = cp.get_klines("BTC", interval="24h") or []
    assert isinstance(candles, list)
    if candles:
        # Repo kline row: [ts_ms, o, h, l, c, volume, quote_vol, n_trades]
        row = candles[0]
        assert len(row) == 8
        assert row[0] > 10 ** 12          # ms epoch
        o, h, l, c = row[1:5]
        assert l <= o <= h and l <= c <= h


@pytest.mark.integration
def test_coinpaprika_price_never_raises() -> None:
    cp = nexrade.CoinPaprika({"is_show_error": False})
    assert cp.get_price("NOT_A_REAL_TOKEN_ZZZQKX") == 0
    assert cp.get_market_data("") == {}
    assert cp.get_ticker("zzz-no-such-coin") == cp.error_message
    assert cp.get_historical_ticks("BTC", start="") == []
    assert cp.get_key_info() == {}          # no key → empty, no raise


@pytest.mark.integration
def test_coinpaprika_quote_override() -> None:
    # The ticker window is cached per-quote; a quote= override must actually
    # change the numbers (regression: an early build scanned only the USD
    # window and silently returned USD prices for quote='EUR').
    cp = nexrade.CoinPaprika({"enable_cache": False})
    usd = cp.get_market_data("BTC", quote="USD")
    eur = cp.get_market_data("BTC", quote="EUR")
    assert usd and eur
    assert usd["quote"] == "USD" and eur["quote"] == "EUR"
    assert usd["price"] != eur["price"]
    # EUR/USD is a sane FX ratio, not the same figure relabelled
    assert 0.5 < eur["price"] / usd["price"] < 1.3


# ── 7b. DIA provider ────────────────────────────────────────────────────

def test_dia_registered(spot: nexrade.Spot) -> None:
    assert "dia" in spot.list_providers()
    assert spot.dia is spot["dia"] is spot["dia_spot"]
    assert spot.get("dia") is spot.dia


@pytest.mark.integration
def test_dia_get_price() -> None:
    dia = nexrade.DIA({"enable_cache": False})
    # Symbols are case-sensitive on DIA; the SDK uppercases before lookup.
    price = dia.get_price("btc")
    assert price and price > 0


@pytest.mark.integration
def test_dia_get_market_data() -> None:
    dia = nexrade.DIA({"enable_cache": False})
    data = dia.get_market_data("BTC") or {}
    assert isinstance(data, dict)
    if data:
        assert data["symbol"] == "BTC"
        assert data["price"] > 0


@pytest.mark.integration
def test_dia_market_cap_and_supply() -> None:
    dia = nexrade.DIA({"enable_cache": False})
    supply = dia.get_supply("BTC") or {}
    if supply:
        assert supply["circulating_supply"] > 0
        assert dia.get_market_cap("BTC") > 0


@pytest.mark.integration
def test_dia_blockchains_and_symbols() -> None:
    dia = nexrade.DIA({"enable_cache": False})
    assert isinstance(dia.blockchains(), list)
    assert isinstance(dia.symbols(), list)


@pytest.mark.integration
def test_dia_price_never_raises() -> None:
    dia = nexrade.DIA({"enable_cache": False, "is_show_error": False})
    assert dia.get_price("NOT_A_REAL_TOKEN_ZZZQKX") == 0
    assert dia.get_market_data("") == {}
    assert dia.get_price_by_address("", "") == 0
    assert dia.get_supply("") == {}


# ── 8. Spot(all) — stress test ──────────────────────────────────────────

def test_spot_all_loads_every_exchange(spot_all: nexrade.Spot) -> None:
    listing = spot_all.list()
    assert len(listing) > 10, f"only loaded {len(listing)} exchanges"


@pytest.mark.integration
def test_spot_all_prices_returns_most_exchanges(spot_all: nexrade.Spot) -> None:
    prices = spot_all.all_prices("BTCUSDT")
    # Most public exchanges should return a price; allow a small number
    # of geo-blocked ones to be missing.
    assert len(prices) >= 5, (
        f"only {len(prices)} exchanges returned a price out of "
        f"{len(spot_all.list())} loaded"
    )

# ── 9. WEEX spot SDK ──────────────────────────────────────────────────
#
# Two regressions from the WEEX audit:
#   - reformat_symbol must drop `-`/`_` so the SDK's calls (which use the
#     canonical BTCUSDT) hit the spot host.
#   - the spot depth endpoint only accepts limit=15; the SDK clamps any
#     other value so callers asking for 20/50/100 don't silently get a -1142.
#
# Public reads verified live end-to-end at audit time. Authenticated paths
# are Public Only (not exercised in this test file).


def test_weex_reformat_symbol_canonical() -> None:
    sdk = nexrade.WeexSpot({})
    # Already-canonical passes through; delimeters are stripped.
    assert sdk.reformat_symbol("BTCUSDT") == "BTCUSDT"
    assert sdk.reformat_symbol("btcusdt") == "BTCUSDT"
    assert sdk.reformat_symbol("ETH-USDT") == "ETHUSDT"
    assert sdk.reformat_symbol("ETH_USDT") == "ETHUSDT"
    # Empty / None are no-ops (same convention as other SDKs).
    assert sdk.reformat_symbol("") == ""
    assert sdk.reformat_symbol(None) is None


def test_weex_depth_limit_clamped_to_15() -> None:
    """The spot depth endpoint rejects every limit except 15.

    The SDK's ``get_orderbook_normalize`` clamps silently; ``get_orderbook``
    itself is rate-limited (Redis-backed) so we exercise the normalize path.
    """
    sdk = nexrade.WeexSpot({"is_show_error": False})
    captured = {}

    # Stub the session's HTTP layer with a class that exposes ``.get`` so
    # ``public_request``'s ``self.scraping.get(...)`` call hits our recorder.
    class FakeScraping:
        def get(self, url, params=None, **kw):
            captured["limit"] = (params or {}).get("limit")
            class R:
                status_code = 200
                text = "{}"
                def json(self):
                    return {"code": 0, "data": {"bids": [], "asks": []}}
            return R()
        def post(self, *a, **kw):
            raise NotImplementedError
    sdk.session_unauth.scraping = FakeScraping()

    for limit in (5, 15, 20, 50, 100):
        sdk.get_orderbook_normalize("BTCUSDT", limit=limit)
        # Whatever the caller asks for, the wire call gets limit=15.
        assert captured["limit"] == 15, (limit, captured["limit"])


def test_weex_spot_class_is_registered() -> None:
    """The WEEX spot class is registered with the canonical name and module."""
    sdk = nexrade.WeexSpot({})
    assert sdk.exchange == "weex"
    assert sdk.market_type == "SPOT"
    assert type(sdk).__name__ == "WeexSpotSdk"
