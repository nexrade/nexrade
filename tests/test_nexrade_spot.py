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


def test_spot_default_skip_does_not_drop_an_explicitly_named_exchange() -> None:
    """A named exchange must survive the default skip set.

    ``_DEFAULT_SKIP_EXCHANGES`` exists so ``exchanges='all'`` stays quiet
    about venues whose public API is currently unreachable. It must not
    make a named venue unreachable: the caller asked for it by name, and
    silently returning an empty aggregator turns into an AttributeError
    (``spot.probit``) at the first attribute access — with an empty
    exchange list in the message, which points at the wrong thing.
    """
    for name in ("probit", "ascendex", "coinex", "bitmart"):
        spot = nexrade.Spot({
            "exchanges": [name],
            "is_show_error": False,
            "max_workers": 0,
        })
        assert list(spot.list()) == [name], name
        assert getattr(spot, name) is not None


def test_spot_explicit_skip_still_applies_to_a_named_exchange() -> None:
    """An explicit skip list is the caller's own instruction — it wins."""
    spot = nexrade.Spot({
        "exchanges": ["mexc", "bybit"],
        "skip_exchanges": ["bybit"],
        "is_show_error": False,
        "max_workers": 0,
    })
    assert list(spot.list()) == ["mexc"]


def test_spot_skip_exchanges_none_means_skip_nothing() -> None:
    """``skip_exchanges=None`` has always meant "skip nothing".

    Presence of the key is what counts, not its value — the previous
    implementation read the key with a default, so an explicit ``None``
    fell through to ``_as_list(None) == []`` and skipped nothing. It must
    keep doing that, and it must keep applying to an explicit request.
    """
    spot = nexrade.Spot({
        "exchanges": ["probit"],
        "skip_exchanges": None,
        "is_show_error": False,
        "max_workers": 0,
    })
    assert list(spot.list()) == ["probit"]


def test_spot_all_skips_the_default_set() -> None:
    """``exchanges='all'`` still drops the default-skipped venues."""
    spot = nexrade.Spot({
        "exchanges": "all",
        "is_show_error": False,
        "max_workers": 0,
    })
    loaded = set(spot.list())
    assert not ({"probit", "ascendex", "coinex", "bitmart"} & loaded)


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
# Regressions pinned from the WEEX spot v3 migration (2026-10). Every claim
# marked "live" below was probed against api-spot.weex.com at audit time;
# the authenticated paths are asserted structurally because CI has no
# WEEX credentials (a fake key is rejected at -1044 before the signature is
# ever validated, so signing is pinned against the docs' own pre-image).
#
#   - the depth route takes an ENUM, {15, 200} — not just 15 as the old
#     constant assumed.
#   - ``/ticker/price`` and ``/ticker/bookTicker`` answer a BARE OBJECT when
#     ``symbol`` is supplied. The old reader only understood lists, so
#     get_price returned 0 and get_bid_ask returned (0, 0) forever.
#   - precision lives on FLAT fields; there is no ``filters`` array.
#   - ``side``/``type`` are UPPERCASE, the client-id key is
#     ``newClientOrderId``, and the batch routes take arrays under
#     ``orderList`` / ``orderIds``.


def _weex_scrubbing_sdk(answer, captured=None):
    """A WEEX spot SDK whose public transport answers ``answer`` verbatim."""
    sdk = nexrade.WeexSpot({"is_show_error": False, "enable_cache": False,
                            "error_waiting": 0})

    class FakeScraping:
        def get(self, url, params=None, **kw):
            if captured is not None:
                captured["url"] = url
                captured["params"] = dict(params or {})

            class R:
                status_code = 200
                text = "{}"

                def json(self_):
                    return answer(params or {}) if callable(answer) else answer
            return R()

        def post(self, *a, **kw):
            raise NotImplementedError

    sdk.session_unauth.scraping = FakeScraping()
    return sdk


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


def test_weex_depth_limit_snaps_to_the_15_200_enum() -> None:
    """``/market/depth`` accepts an enum of {15, 200}, nothing else.

    Live-probed: limit=5, 20, 100 and 201 each answer -1142 "Parameter
    'limit' is invalid." ``_depth_limit`` snaps the request onto the enum and
    the normalize path then truncates the sorted book to the depth the caller
    actually asked for — so ``limit=20`` means 20 levels, not 200.

    ``get_orderbook`` itself is Redis-backed, so the normalize path is what
    gets exercised here.
    """
    from nexrade.sdk.spot.weex import _depth_limit

    # 15 or below -> the cheap side; anything above -> the deep side.
    for limit in (1, 5, 15):
        assert _depth_limit(limit) == 15, limit
    for limit in (16, 20, 50, 100, 200, 1000):
        assert _depth_limit(limit) == 200, limit

    captured = {}
    book = {"bids": [[str(100 - i), "1"] for i in range(200)],
            "asks": [[str(200 + i), "1"] for i in range(200)]}
    sdk = _weex_scrubbing_sdk(book, captured)

    for limit in (5, 15, 20, 50, 100):
        out = sdk.get_orderbook_normalize("BTCUSDT", limit=limit)
        # Whatever the caller asks for, the wire call gets an enum member.
        assert captured["params"]["limit"] in (15, 200), (limit, captured["params"])
        assert captured["params"]["limit"] == _depth_limit(limit)
        # ...and the answer is trimmed back to the requested depth, in book
        # order (bids descending, asks ascending).
        assert len(out["bids"]) == min(limit, 200), (limit, len(out["bids"]))
        assert len(out["asks"]) == min(limit, 200), (limit, len(out["asks"]))
        assert out["bids"] == sorted(out["bids"], key=lambda x: -x[0])
        assert out["asks"] == sorted(out["asks"], key=lambda x: x[0])

    # A depth error must not raise — it returns the sentinel.
    bad = _weex_scrubbing_sdk({"code": -1142, "msg": "Parameter 'limit' is invalid."})
    assert bad.get_orderbook_normalize("BTCUSDT", limit=20) == bad.error_message


def test_weex_spot_signing_pre_image() -> None:
    """The signed string is ``ts + METHOD + path + "?" + query + body``.

    Two separate bugs are pinned here. The old client inserted a SECOND
    slash (``...GET//api/v3/...``) and left the query string outside the
    digest entirely — and since every authenticated GET and DELETE carries
    its parameters in the query, that left the request unsigned on every one
    of them.

    WEEX cannot arbitrate live (a bad key is rejected at -1044 before the
    signature is checked), so the docs' own worked pre-image is the oracle:
    ``1561022985382POST/api/v3/order{"symbol":"BTCUSDT",...}``.
    """
    import base64
    import hashlib
    import hmac

    from nexrade.api.weex.v3.spot import WeexSpotApi

    api = WeexSpotApi("KEY", "SECRET")

    def hmac_sha_b64(secret, payload):
        return base64.b64encode(
            hmac.new(secret.encode("utf-8"), payload.encode("utf-8"),
                     hashlib.sha256).digest()).decode()

    ts = "1561022985382"
    body = '{"symbol":"BTCUSDT"}'

    # 1. The docs' pre-image, byte for byte.
    assert api._sign(ts, "POST", "/api/v3/order", body=body) == hmac_sha_b64(
        "SECRET", f"{ts}POST/api/v3/order{body}")

    # 2. The two old bugs each produce a different digest.
    double_slash = hmac_sha_b64("SECRET", f"{ts}POST//api/v3/order{body}")
    dropped_query = hmac_sha_b64("SECRET", f"{ts}GET/api/v3/order")
    assert api._sign(ts, "POST", "/api/v3/order", body=body) != double_slash
    assert api._sign(ts, "GET", "/api/v3/order",
                     query="symbol=BTCUSDT") != dropped_query

    # 3. The "?" is present only when there is a query string.
    with_query = api._sign(ts, "GET", "/api/v3/order", query="symbol=BTCUSDT")
    assert with_query != api._sign(ts, "GET", "/api/v3/order")
    assert with_query == hmac_sha_b64(
        "SECRET", f"{ts}GET/api/v3/order?symbol=BTCUSDT")

    # 4. The signed query is the SAME STRING that is transmitted — the client
    #    serialises once and appends by hand, so no second encoder can
    #    disagree on ordering or escaping.
    captured = {}

    class FakeSession:
        def get(self, url, headers=None, **kw):
            captured["url"] = url
            captured["headers"] = headers

            class R:
                headers = {}
                status_code = 200

                def json(self_):
                    return {"orderList": []}
            return R()

    api.session = FakeSession()
    api.sign_request("GET", "/api/v3/order",
                     {"symbol": "BTCUSDT", "origClientOrderId": "a b"})
    query = captured["url"].split("?", 1)[1]
    assert "symbol=BTCUSDT" in query and "origClientOrderId=a+b" in query
    assert captured["headers"]["ACCESS-SIGN"] == hmac_sha_b64(
        "SECRET", f"{captured['headers']['ACCESS-TIMESTAMP']}GET/api/v3/order?{query}")
    assert captured["headers"]["ACCESS-KEY"] == "KEY"

    # 5. ``None`` never leaks into the query as the string "None"
    #    (``?symbol=None`` is -1141).
    api.sign_request("GET", "/api/v3/order", {"symbol": None})
    assert captured["url"] == "https://api-spot.weex.com/api/v3/order"


def test_weex_single_symbol_tickers_are_bare_objects() -> None:
    """``?symbol=X`` collapses the ticker routes to a bare object.

    This is the highest-impact regression in the migration: the old
    ``_order_list`` helper only knew lists, so ``get_price`` returned 0 and
    ``get_bid_ask`` returned ``(0, 0)`` on every single call — not on an
    edge case, on every symbol, forever.
    """
    # /ticker/price?symbol=BTCUSDT -> {"symbol": ..., "price": "..."}
    price_sdk = _weex_scrubbing_sdk({"symbol": "BTCUSDT", "price": "83000.5"})
    assert price_sdk.get_price("BTCUSDT") == 83000.5

    # ...and the same for the no-symbol case, which is an ARRAY.
    price_list_sdk = _weex_scrubbing_sdk([{"symbol": "BTCUSDT", "price": "83000.5"}])
    assert price_list_sdk.get_price("BTCUSDT") == 83000.5

    # /ticker/bookTicker?symbol=BTCUSDT -> {"symbol", "bidPrice", "askPrice"}
    book_sdk = _weex_scrubbing_sdk(
        {"symbol": "BTCUSDT", "bidPrice": "82999.1", "askPrice": "83000.5"})
    assert book_sdk.get_bid_ask("BTCUSDT") == (82999.1, 83000.5)

    # A locked book (bid >= ask) must not be reported as a live spread.
    locked = _weex_scrubbing_sdk(
        {"symbol": "BTCUSDT", "bidPrice": "83000", "askPrice": "82999"})
    assert locked.get_bid_ask("BTCUSDT") == (0, 0)

    # A price of 0 is falsy, not a real quote.
    empty = _weex_scrubbing_sdk({"symbol": "BTCUSDT", "price": "0"})
    assert empty.get_price("BTCUSDT") == 0


def test_weex_precision_comes_from_flat_step_fields() -> None:
    """Step sizes live on flat fields; there is no ``filters`` array.

    Live-checked: 0 of 3536 symbols carry a ``filters`` key. The old
    implementation iterated ``info['filters']`` for PRICE_FILTER/LOT_SIZE,
    found nothing, and fell through to ``baseAssetPrecision`` — which
    disagrees with the real ``stepSize`` on 2128 of the 2142 tradeable
    pairs. Verified against the trade tape: the last 200 CHILLGUYUSDT prints
    are all multiples of ``stepSize=0.1`` and none sit on the 1e-8 grid that
    ``baseAssetPrecision=8`` implies.
    """
    symbol_details = {"symbols": [{
        "symbol": "BTCUSDT",
        "baseAsset": "BTC", "quoteAsset": "USDT",
        "tickSize": "0.1", "stepSize": "0.00001",
        "minTradeAmount": 0.0001, "maxTradeAmount": 100.0,
        "buyLimitPriceRatio": 0.1,
        "enableTrade": True, "status": "TRADING",
        # The trap the old code fell into: 8 decimal places, and the real
        # grid is 5.
        "baseAssetPrecision": 8, "quotePrecision": 8,
    }]}
    tickers = [{"symbol": "BTCUSDT", "bidPrice": "80000.0"}]

    sdk = nexrade.WeexSpot({"is_show_error": False, "enable_cache": False,
                            "error_waiting": 0})
    sdk.session_unauth.get_exchange_info = lambda params: symbol_details
    sdk.get_tickers = lambda delay=-1: tickers

    out = sdk.get_precision("BTCUSDT")
    entry = out["BTCUSDT"]

    # Derived from tickSize="0.1" / stepSize="0.00001", NOT from
    # baseAssetPrecision=8.
    assert entry["pricePrecision"] == 1
    assert entry["qtyPrecision"] == 5
    assert entry["tickSize"] == 0.1
    assert entry["minStepQty"] == 0.00001
    assert entry["sizeMultiplier"] == 0.00001
    assert entry["mintradingQty"] == 0.0001
    assert entry["maxtradingQty"] == 100.0
    assert entry["base"] == "BTC" and entry["quote"] == "USDT"
    assert entry["priceLimitRatio"] == 0.1
    # WEEX publishes no notional floor, so mintradeUSDT is priced off the bid.
    assert entry["mintradeUSDT"] == pytest.approx(0.0001 * 80000.0)

    # ``enableTrade: false`` (1169 live pairs are HALT this way) is filtered
    # out — a precision entry invites an order that cannot be placed.
    halted = dict(symbol_details["symbols"][0])
    halted.update({"symbol": "ETHUSDT", "enableTrade": False})
    sdk.session_unauth.get_exchange_info = lambda params: {"symbols": [halted]}
    assert sdk.get_precision("ETHUSDT") == {}

    # An unknown symbol is ``{}``, not a raise.
    assert sdk.get_precision("NOSUCHPAIR") == {}

    # A non-list / failed symbol list is ``{}`` too, so the attribute is
    # always a dict.
    sdk.session_unauth.get_exchange_info = lambda params: {"code": -1121,
                                                           "msg": "Invalid symbol"}
    assert sdk.get_precision() == {}


def test_weex_order_body_field_names_and_casing() -> None:
    """v3 renamed three fields on the way in, and upcased two more.

    ``clientOrderId`` -> ``newClientOrderId`` on the REQUEST (the RESPONSE
    still says ``clientOrderId`` — the asymmetry is the venue's), and
    ``side``/``type`` are UPPERCASE: the lowercase spelling is -1117/-1116.
    ``timeInForce`` rides along with LIMIT only; pairing it with MARKET is
    an invalid parameter combination.
    """
    sdk = nexrade.WeexSpot({"is_show_error": False, "enable_cache": False,
                            "error_waiting": 0})
    captured = {}

    def rec(ret):
        def f(params):
            captured["params"] = params
            return ret
        return f

    filled = {"symbol": "BTCUSDT", "orderId": 1, "clientOrderId": "x",
              "transactTime": 1}
    sdk.session_auth.place_order = rec(filled)

    # Canonical form, dirty input.
    assert sdk.place_order("btc-usdt", 0.01, 83000, "buy") == filled
    assert captured["params"]["symbol"] == "BTCUSDT"
    assert captured["params"]["side"] == "BUY"
    assert captured["params"]["type"] == "LIMIT"
    assert captured["params"]["timeInForce"] == "GTC"
    assert captured["params"]["quantity"] == "0.01"
    assert "newClientOrderId" in captured["params"]
    assert "clientOrderId" not in captured["params"]

    # MARKET drops both price and timeInForce.
    sdk.place_order("BTCUSDT", 0.01, 0, "sell", orderType="market")
    assert captured["params"]["type"] == "MARKET"
    assert "price" not in captured["params"]
    assert "timeInForce" not in captured["params"]

    # An invalid side returns the sentinel instead of raising.
    assert sdk.place_order("BTCUSDT", 0.01, 83000, "long") == sdk.error_message

    # A caller-supplied id is sanitised: <= 40 chars, [A-Za-z0-9_-] only (-1180).
    sdk.place_order("BTCUSDT", 0.01, 83000, "buy", clientOid="my tag!/#" * 10)
    oid = captured["params"]["newClientOrderId"]
    assert len(oid) <= 40
    assert all(c.isalnum() or c in "_-" for c in oid)


def test_weex_batch_routes_take_arrays_under_v3_keys() -> None:
    """Batch place/cancel use ``orderList`` / ``orderIds``, as arrays.

    The old SDK sent ``{'orders': orders}`` for placement — -1140 "orderList
    must not be empty" on every call — and comma-joined the cancel ids into
    a string posted to ``DELETE /api/v3/openOrders``, a different route with
    different semantics (cancel-by-symbol, not cancel-by-id).
    """
    sdk = nexrade.WeexSpot({"is_show_error": False, "enable_cache": False,
                            "error_waiting": 0})
    captured = {}

    def rec(ret):
        def f(params):
            captured["params"] = params
            return ret
        return f

    sdk.session_auth.batch_order = rec({"orderList": [{"orderId": 1}]})
    assert sdk.batch_place_orders([
        {"symbol": "btc-usdt", "side": "buy", "type": "limit",
         "timeInForce": "gtc", "quantity": "0.01", "price": "83000"},
        {"symbol": "BTCUSDT", "side": "SELL", "type": "market",
         "quantity": "0.02"},
    ]) == {"orderList": [{"orderId": 1}]}

    params = captured["params"]
    # symbol is a TOP-LEVEL sibling of orderList, not a field in each element.
    assert params["symbol"] == "BTCUSDT"
    assert len(params["orderList"]) == 2
    assert all("symbol" not in e for e in params["orderList"])
    assert params["orderList"][0]["side"] == "BUY"
    assert params["orderList"][0]["type"] == "LIMIT"
    assert params["orderList"][0]["timeInForce"] == "GTC"
    assert params["orderList"][1]["type"] == "MARKET"
    assert "timeInForce" not in params["orderList"][1]
    # Both id spellings normalise to the one v3 accepts.
    assert all("newClientOrderId" in e for e in params["orderList"])
    assert all("clientOrderId" not in e for e in params["orderList"])

    # Empty list / no symbol -> sentinel, never a raise.
    assert sdk.batch_place_orders([]) == sdk.error_message
    assert sdk.batch_place_orders([{"side": "buy", "quantity": "1"}]) == sdk.error_message

    # Batch cancel: ARRAYS, under orderIds / origClientOrderIds.
    sdk.session_auth.cancel_batch_orders = rec(
        {"orderList": [{"orderId": 1, "status": "CANCELED"}]})
    sdk.cancel_orders("BTCUSDT", [1, 2, 3])
    assert captured["params"] == {"orderIds": ["1", "2", "3"]}
    sdk.cancel_orders("BTCUSDT", clientOid=["a", "b"])
    assert captured["params"] == {"origClientOrderIds": ["a", "b"]}
    assert sdk.cancel_orders("BTCUSDT") == sdk.error_message

    # cancel-all is cancel-BY-SYMBOL on spot: the symbol is mandatory.
    sdk.session_auth.cancel_all_open_orders = rec(
        [{"orderId": 1, "status": "CANCELED"}])
    sdk.cancel_all_orders("btc-usdt")
    assert captured["params"] == {"symbol": "BTCUSDT"}
    assert sdk.cancel_all_orders(None) == sdk.error_message

    # Single cancel / lookup use origClientOrderId, not clientOrderId.
    sdk.session_auth.cancel_order = rec({"orderId": 1, "status": "CANCELED"})
    sdk.cancel_order("BTCUSDT", clientOid="abc")
    assert captured["params"] == {"origClientOrderId": "abc"}
    sdk.session_auth.get_order = rec({"orderId": 1})
    sdk.get_order("BTCUSDT", clientOid="abc")
    assert captured["params"] == {"origClientOrderId": "abc"}
    assert sdk.cancel_order("BTCUSDT") == sdk.error_message


def test_weex_is_success_reads_the_v3_envelope() -> None:
    """v3 errors are ``{"code": <negative int>, "msg": ...}``; successes are bare.

    ``is_success`` has to tell those apart without treating a payload that
    merely *has* a ``code`` key as an error, and must fail a batch when any
    element carries its own error.
    """
    sdk = nexrade.WeexSpot({})

    # Errors.
    assert not sdk.is_success({"code": -1142, "msg": "Parameter 'limit' is invalid."})
    assert not sdk.is_success({"code": -1044, "msg": "Invalid ACCESS_KEY"})
    assert not sdk.is_success({"error": "connection reset"})

    # Bare payloads — no envelope at all.
    assert sdk.is_success({"symbol": "BTCUSDT", "price": "83000"})
    assert sdk.is_success({"bids": [], "asks": []})
    assert sdk.is_success([{"symbol": "BTCUSDT", "orderId": 1}])
    assert sdk.is_success([])

    # Batch verdicts: one bad element fails the batch.
    assert sdk.is_success({"orderList": [{"orderId": 1}, {"orderId": 2}]})
    assert not sdk.is_success({"orderList": [{"orderId": 1},
                                             {"orderId": 2, "errorCode": -2011,
                                              "errorMsg": "order does not exist"}]})
    assert not sdk.is_success([{"orderId": 1}, {"errorMsg": "nope"}])


def test_weex_spot_interval_enum_has_12_members_and_no_monthly() -> None:
    """Spot serves 2h/6h/8h and has NO monthly bar — the futures box differs.

    Live-probed across all fourteen candidates: every entry in the map below
    resolves, and ``1M`` is -1142 on spot. The futures interval set skips 8h
    and 3m; porting either list across unchanged would reject valid requests.
    """
    from nexrade.api.weex.v3.spot import INTERVALS
    from nexrade.sdk.spot.weex import _TIMEFRAME_MAP

    assert set(INTERVALS) == {
        "1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"}
    assert len(_TIMEFRAME_MAP) == 12
    assert "1M" not in _TIMEFRAME_MAP
    for tf in ("2h", "6h", "8h"):
        assert _TIMEFRAME_MAP[tf] == tf

    # An unsupported interval never leaves the SDK.
    sdk = nexrade.WeexSpot({"is_show_error": False, "enable_cache": False,
                            "error_waiting": 0})
    assert sdk.get_klines("BTCUSDT", timeframe="1M") == sdk.error_message


def test_weex_spot_class_is_registered() -> None:
    """The WEEX spot class is registered with the canonical name and module."""
    sdk = nexrade.WeexSpot({})
    assert sdk.exchange == "weex"
    assert sdk.market_type == "SPOT"
    assert type(sdk).__name__ == "WeexSpotSdk"


def test_weex_spot_routes_are_v3() -> None:
    """Every endpoint the spot SDK calls must be a real ``/api/v3/...`` route.

    WEEX answered a dead path with ``-1150 Request method ... not supported``
    while every live route got as far as validating its parameters, so the
    route set is pinned here rather than discovered at runtime. Notably the
    spot box is ``/api/v3/`` — the futures box is ``/capi/v3/``, and a v2
    route kept in this client would 404 against this host.
    """
    import inspect

    from nexrade.api.weex.v3.spot import WeexSpotApi

    api = WeexSpotApi("KEY", "SECRET")
    assert api.MAINNET_URL == "https://api-spot.weex.com"

    expected = {
        "get_orderbook":         ("GET",    "/api/v3/market/depth"),
        "get_trades":            ("GET",    "/api/v3/market/trades"),
        "get_kline":             ("GET",    "/api/v3/market/klines"),
        "get_history_klines":    ("GET",    "/api/v3/market/historyKlines"),
        "get_ticker":            ("GET",    "/api/v3/market/ticker/24hr"),
        "get_book_ticker":       ("GET",    "/api/v3/market/ticker/bookTicker"),
        "get_price_ticker":      ("GET",    "/api/v3/market/ticker/price"),
        "get_exchange_info":     ("GET",    "/api/v3/exchangeInfo"),
        "get_currencies":        ("GET",    "/api/v3/coins"),
        "place_order":           ("POST",   "/api/v3/order"),
        "batch_order":           ("POST",   "/api/v3/order/batch"),
        "cancel_order":          ("DELETE", "/api/v3/order"),
        "cancel_batch_orders":   ("DELETE", "/api/v3/order/batch"),
        "cancel_all_open_orders": ("DELETE", "/api/v3/openOrders"),
        "get_order":             ("GET",    "/api/v3/order"),
        "get_open_orders":       ("GET",    "/api/v3/openOrders"),
        "get_all_orders":        ("GET",    "/api/v3/allOrders"),
        "get_my_trades":         ("GET",    "/api/v3/myTrades"),
        "get_account":           ("GET",    "/api/v3/account"),
    }
    for name, (verb, path) in expected.items():
        src = inspect.getsource(getattr(WeexSpotApi, name))
        assert f'"{verb}"' in src, (name, verb)
        assert f'"{path}"' in src, (name, path)

    # No v1/v2 path and no futures box path may survive in a request call.
    whole = inspect.getsource(WeexSpotApi)
    call_lines = [ln for ln in whole.splitlines()
                  if "public_request(" in ln or "sign_request(" in ln]
    for bogus in ("/v1/", "/v2/", "/capi/", "api.weex.com"):
        assert not any(bogus in ln for ln in call_lines), bogus


# ── 10. BingX spot SDK ──────────────────────────────────────────────────
# Regressions pinned from the BingX spot audit (2026-10):
#
#   * Six routes in the API client returned 100400 "this api is not exist"
#     against the live gateway (trade/history, account/balances, trade/fills,
#     trade/batchCancel and the whole wallet subtree), so every authenticated
#     SDK method built on them failed.
#   * The signature travelled as an ``X-BX-SIGNATURE`` header. That header
#     appears ZERO times in BingX's own docs bundle while ``signature=``
#     appears 24 times — the request arrived effectively unsigned. The same
#     bug was already fixed in ``api/bingx/v1/future.py``.
#   * K-line rows are ``[openTime, o, h, l, c, volume, closeTime,
#     quoteVolume]``: index 6 is the close *timestamp*, index 7 the quote
#     volume. The SDK read index 6, so every normalized candle reported a
#     ~1.79e12 "quoteVolume".
#   * ``get_precision`` derived tick/step decimals with ``str(float(v))``,
#     which renders ``1e-05`` as ``"1e-05"`` (no dot) and therefore as 0
#     decimals — rounding DOGE prices to whole units and BTC quantities to
#     integers.
#
# Public reads verified live at audit time; the authenticated paths are
# asserted structurally (no credentials in CI).


def test_bingx_spot_endpoint_paths_exist() -> None:
    """Every endpoint the spot SDK calls must be a real BingX route.

    Each path below was probed against the live gateway: a dead path answers
    ``100400 "this api is not exist"``, whereas these all answer ``100413
    "Null apiKey"`` — i.e. the route exists and only needs credentials. This
    pins the corrected set so a typo can't silently404 every call again.
    """
    import inspect
    from nexrade.api.bingx import BingXSpotApi

    expected = {
        'get_symbols':          'GET    /openApi/spot/v1/common/symbols',
        'get_tickers':          'GET    /openApi/spot/v1/ticker/24hr',
        'get_orderbook':        'GET    /openApi/spot/v1/market/depth',
        'get_trades':           'GET    /openApi/spot/v2/quote/trades',
        'get_candlesticks':     'GET    /openApi/spot/v2/market/kline',
        'create_order':         'POST   /openApi/spot/v1/trade/order',
        'batch_orders':         'POST   /openApi/spot/v1/trade/batchOrders',
        'cancel_order':         'POST   /openApi/spot/v1/trade/cancel',
        'batch_cancel_orders':  'POST   /openApi/spot/v1/trade/cancelOrders',
        'get_order':            'GET    /openApi/spot/v1/trade/query',
        'get_open_orders':      'GET    /openApi/spot/v1/trade/openOrders',
        'get_order_history':    'GET    /openApi/spot/v1/trade/historyOrders',
        'get_account_balances': 'GET    /openApi/spot/v1/account/balance',
        'get_trade_history':    'GET    /openApi/spot/v1/trade/myTrades',
        'get_deposit_address':  'GET    /openApi/wallets/v1/capital/deposit/address',
        'get_withdrawals':      'GET    /openApi/api/v3/capital/withdraw/history',
        'get_deposits':         'GET    /openApi/api/v3/capital/deposit/hisrec',
        'withdraw':             'POST   /openApi/wallets/v1/capital/withdraw/apply',
    }
    for name, expected_call in expected.items():
        src = inspect.getsource(getattr(BingXSpotApi, name))
        verb, path = expected_call.split()
        assert f"'{verb}'" in src, (name, expected_call)
        assert (f'"{path}"' in src) or (f"'{path}'" in src), (name, expected_call)

    # And no dead path may survive in a request call.
    whole = inspect.getsource(BingXSpotApi)
    call_lines = [ln for ln in whole.splitlines()
                  if 'sign_request(' in ln or 'public_request(' in ln]
    for bogus in ('trade/history"', 'account/balances', 'trade/fills"',
                  'trade/batchCancel', '/spot/v1/wallet/'):
        assert not any(bogus in ln for ln in call_lines), bogus


def test_bingx_spot_signature_goes_in_query_not_header() -> None:
    """The signature must be a query parameter, never a header.

    Mirrors ``test_bingx_signature_goes_in_query_not_header`` for the
    futures client. BingX's docs bundle contains ``X-BX-SIGNATURE`` zero
    times and ``signature=`` 24 times, so signing via the header leaves the
    request unsigned and every authenticated call fails. Live probing can't
    arbitrate (the gateway rejects the api key before the signature), so the
    docs are the authority.

    The signature is taken over the RAW, un-URL-encoded, key-sorted
    parameters; only values are percent-encoded in the URL.
    """
    import hashlib
    import hmac
    from nexrade.api.bingx import BingXSpotApi

    api = BingXSpotApi('KEY', 'SECRET')
    class FakeResp:
        headers = {}
        status_code = 200
        def json(self):
            return {'code': 0}
    class FakeSession:
        def request(self, method, url, headers=None, **kw):
            captured['url'] = url
            captured['headers'] = headers
            return FakeResp()
    captured = {}
    api.session = FakeSession()

    real_time = time.time
    time.time = lambda: 1700000000.0
    try:
        api.sign_request('POST', '/openApi/spot/v1/trade/cancelOrders',
                         {'symbol': 'BTC-USDT', 'orderIds': '1,2'})
    finally:
        time.time = real_time

    # Signed over the key-sorted, un-encoded text.
    raw = 'orderIds=1,2&symbol=BTC-USDT&timestamp=1700000000000'
    expected_sig = hmac.new(b'SECRET', raw.encode(), hashlib.sha256).hexdigest()

    assert f'signature={expected_sig}' in captured['url']
    assert 'X-BX-SIGNATURE' not in captured['headers']
    assert 'X-BX-APIKEY' in captured['headers']
    # Key order must not leak through: the URL is in sorted-key order, so
    # ``orderIds`` precedes ``symbol`` regardless of the caller's dict order.
    url_query = captured['url'].split('?', 1)[1].rsplit('&signature=', 1)[0]
    keys = [kv.split('=', 1)[0] for kv in url_query.split('&') if kv]
    assert keys == ['orderIds', 'symbol', 'timestamp'], keys
    # The signature covers the RAW text and, absent ``[``/``{``, the wire
    # carries that same raw text (a comma is legal in a query string).
    assert url_query == raw


def test_bingx_spot_kline_quote_volume_is_index_7() -> None:
    """BingX k-line arrays end ``..., closeTime, quoteVolume``.

    Reading index 6 (closeTime) reported a ~1.79e12 "quote volume" on every
    normalized candle.
    """
    sdk = nexrade.BingXSpot({"is_show_error": False})

    open_time, close_time, quote_vol = 1791554400000, 1791554459999, 11277214.5
    row = [open_time, 82627.6, 83296.89, 82477.2, 83047.0,
           135.888957, close_time, quote_vol]
    sdk.session_unauth.get_candlesticks = (
        lambda params: {"code": 0, "data": [row]}
    )

    candles = sdk.get_kline_normalize("BTC-USDT", "1h", limit=1)
    assert isinstance(candles, list) and candles, candles
    assert candles[0][6] == quote_vol, candles[0]
    assert candles[0][6] != close_time
    assert candles[0][0] == open_time


def test_bingx_spot_book_level_honours_any_limit() -> None:
    """BingX depth accepts any integer limit in 1..1000.

    The SDK used to snap to a discrete set {5,10,20,50,100,500,1000}, so a
    caller asking for 150 levels silently got 100. Docs: "default 20,
    max 1000"; a live probe returned exactly the requested count for
    1/3/7/15/150/500/1000 and rejected only >1000.
    """
    sdk = nexrade.BingXSpot({"is_show_error": False})

    assert sdk._clamp_book_level(150) == 150
    assert sdk._clamp_book_level(1) == 1
    assert sdk._clamp_book_level(7) == 7
    assert sdk._clamp_book_level(1000) == 1000
    assert sdk._clamp_book_level(5000) == 1000   # docs: max 1000
    assert sdk._clamp_book_level("bogus") == 20  # documented default


def test_bingx_spot_client_oid_charset_and_prefix() -> None:
    """``newClientOrderId`` accepts "only letters, numbers and _".

    No ``t-``/``t_`` prefix — ``convert_to_base64_short`` already yields the
    legal charset. The oid must round-trip through ``cancel_side_orders``'
    prefix filter, and ``BTC-USDT`` / ``BTCUSDT`` must produce the same id.
    """
    import re
    from nexrade.utils import common
    sdk = nexrade.BingXSpot({"is_show_error": False})

    def symbol_part(symbol):
        """The cleaning ``create_client_oid`` applies to a symbol."""
        return re.sub(r'[^0-9a-zA-Z_]', '',
                      common.convert_to_base64_short(symbol.replace("$", "")))

    allowed = re.compile(r'^[A-Za-z0-9_]{1,40}$')
    for symbol in ("BTC-USDT", "BTCUSDT", "$BTCUSDT", "ETH-USDC", "1000SATS-USDT"):
        oid = sdk.create_client_oid(symbol)
        assert allowed.match(oid), (symbol, oid)
        assert len(oid) <= 32, (symbol, oid)
        # Body is the symbol part; only the trailing 10 digits are random.
        assert oid.startswith(symbol_part(symbol)), (symbol, oid)

    # Native and unified spellings collapse to the same body.
    assert symbol_part("BTC-USDT") == symbol_part("BTCUSDT") == "BTCUSDT"
    # A non-alphanumeric base is base64'd by convert_to_base64_short, so the
    # id still satisfies BingX's charset.
    assert allowed.match(sdk.create_client_oid("X/USD:BTC"))

    # Strategy-tagged variant, no prefix either.
    custom = sdk.create_client_oid("BTC-USDT", is_custom=True, name_strategy="LOCKTR")
    assert allowed.match(custom), custom
    assert custom.startswith("LOCKTR"), custom
    # A hostile strategy name must not smuggle illegal characters through.
    assert allowed.match(sdk.create_client_oid("BTCUSDT", True, "A-B.C/D")), custom

    # cancel_side_orders' prefix filter must match what create_client_oid makes.
    assert sdk.create_client_oid("BTC-USDT").lower().startswith(
        symbol_part("BTC-USDT").lower())


def test_bingx_spot_precision_handles_scientific_notation() -> None:
    """``str(float(v))`` turns ``1e-05`` into ``"1e-05"`` -> 0 decimals.

    Using it rounded DOGE prices to whole units and BTC quantities to
    integers. ``common.decimals_from_step`` handles the scientific form.
    Also checks ``allowTradingAPI`` gating and the ``minQty`` deprecation.
    """
    sdk = nexrade.BingXSpot({"is_show_error": False})

    def _symbol(symbol, **over):
        base = {"symbol": symbol, "tickSize": 1e-05, "stepSize": 1e-06,
                "minQty": 1, "minNotional": 10, "status": 1,
                "apiStateBuy": True, "apiStateSell": True}
        base.update(over)
        return base

    sdk.get_symbol_details = lambda delay=-1: {
        "code": 0, "data": {"symbols": [
            _symbol("LIVE-USDT"),
            _symbol("DEAD-USDT", status=0),
            _symbol("NOSTATE-USDT", apiStateBuy=False, apiStateSell=False),
            _symbol("SUSPEND-USDT", status=25),
        ]}
    }
    # minNotional=10 at $2 -> floor is 5 base units, on a 1e-06 step.
    sdk.get_tickers = lambda delay=9999: {
        "code": 0, "data": [{"symbol": "LIVE-USDT", "lastPrice": 2.0}]
    }

    result = sdk.get_precision()
    live = result["LIVEUSDT"]

    assert live["pricePrecision"] == 5, live   # 1e-05, not 0
    assert live["qtyPrecision"] == 6, live     # 1e-06, not 0
    assert live["allowTradingAPI"] is True
    assert live["minStepPrice"] == 1e-05
    # minNotional/price = 5, rounded up onto the 1e-06 step.
    assert abs(live["mintradingQty"] - 5.0) < 1e-12, live
    assert abs(live["mintradingQty"] * 2.0 - live["mintradeAmount"]) < 1e-12

    assert result["DEADUSDT"]["allowTradingAPI"] is False       # status != 1
    assert result["NOSTATEUSDT"]["allowTradingAPI"] is False    # apiState off
    assert result["SUSPENDUSDT"]["allowTradingAPI"] is False    # suspended

    # Native spelling resolves to the same unified entry; unknown -> {}.
    assert sdk.get_precision("LIVE-USDT") == {"LIVEUSDT": live}
    assert sdk.get_precision("NOSUCHUSDT") == {}
