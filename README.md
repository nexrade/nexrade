# nexrade

[![CI](https://github.com/nexrade/nexrade/actions/workflows/release.yml/badge.svg)](https://github.com/nexrade/nexrade/actions/workflows/release.yml)
[![PyPI](https://img.shields.io/pypi/v/nexrade)](https://pypi.org/project/nexrade/)
[![Python 3.9+](https://img.shields.io/pypi/pyversions/nexrade)](https://pypi.org/project/nexrade/)
[![Downloads](https://static.pepy.tech/personalized-badge/nexrade?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/nexrade)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![CHANGELOG](https://img.shields.io/badge/CHANGELOG-md-orange.svg)](CHANGELOG.md)

A production-grade, multi-exchange crypto trading SDK built for real 24/7 trading systems — Redis caching, rate-limit bypass, multi-exchange aggregators, unified error handling. One consistent interface across the major spot and futures venues; swap exchanges by changing one string.

---

## Quick start

```bash
pip install nexrade
```

```python
import nexrade

# ── Single spot exchange ───────────────────────────────────────────────
binance = nexrade.Binance({"api_key": "...", "secret": "..."})
print(binance.get_price("BTCUSDT"))

# ── Multi-exchange spot / futures via one aggregator ───────────────────
# Same config shape works for both Spot() and Futures(); just swap venues.
spot = nexrade.Spot({"exchanges": ["mexc", "bybit", "gate"],
                     "account_map": {"prefix": "_MAIN"}})
print(spot.best_ask("BTCUSDT"))           # ('gate', 71107.5)
print(spot.all_balances("USDT"))

futures = nexrade.Futures({"exchanges": ["bybit", "gate", "mexc"]})
print(futures.best_ask("BTCUSDT"))
print(futures.all_positions())
```

For per-method tables, position lifecycle helpers, cross-exchange utilities, the WebSocket guide, and the indicator library — see the docs linked below.

---

## Why nexrade

Most exchange SDKs leave the hard parts to you. nexrade handles them out of the box:

- **Rate-limit bypass built in** — all public HTTP calls route through `nexrade_req`, a dedicated request layer with retries and optional scraping/proxy routing. You never hit exchange bans on public endpoints. When the relay has a fast egress (colocated pool, regional scrape), `nexrade_req`-routed calls often beat a direct `requests` call against the exchange; on a slow proxy setup the opposite is true.
- **Production error handling** — every method returns a safe sentinel value on failure (no unhandled exceptions). `handle_error` is fully overridable per-instance.
- **Redis caching at every layer** — orderbooks, tickers, balances, open orders, klines. Redis keys are namespaced per-exchange and per-account so multiple bots share one Redis. Run without Redis via `enable_cache=False`.
- **Multi-exchange in one object** — `Spot` and `Futures` aggregators load multiple exchange clients, resolve credentials automatically, and expose cross-exchange helpers (`best_ask`, `all_prices`, `all_balances`, `all_positions`) running in parallel.
- **Consistent interface** — every SDK implements the same method signatures. Swap an exchange by changing one string.
- **57-indicator TA library** — kline / orderbook / trade inputs in plain Python lists, no pandas required.
- **Terminal-native plotting** — `nexrade.termplot` ships with the SDK: candlestick, line/bar/heatmap, styled tables with auto-colored PnL. No GUI, no extra dependencies — runs over SSH, in Docker logs, on CI.

> **nexrade-req gift code.** `nexrade_req` — the relay that `nexrade.http("API_KEY")` routes public calls through — is a hosted service. Redeem the code `NXR-NEXRADE-PRO-2027` at <https://nexrade.com/dashboard/billing> — see [how to redeem a gift code](https://nexrade.com/blog/how-to-redeem-a-gift-code).

### nexrade vs ccxt

[`ccxt`](https://github.com/ccxt/ccxt) is the dominant crypto trading library — and a good one. Pick **nexrade** when these matter:

- You want **one object for multiple exchanges** with cross-exchange helpers instead of stitching `ccxt.binance()`, `ccxt.mexc()`, `ccxt.gate()` etc. by hand.
- You're running a **24/7 bot** — Redis caching, automatic retries, and rate-limit bypass are built in (`ccxt` leaves them to you).
- You want **consistent, normalized return types** (sentinel zeros on failure, no per-exchange parsing) rather than `ccxt`'s heterogeneous shapes.
- You want a **TA library that speaks the same data shapes as the exchange SDKs** — 57 indicators, all built-in.

Pick **ccxt** if you need its broader market coverage, or you're integrating an exchange nexrade doesn't yet support.

---

## Architecture

```mermaid
flowchart TD
    USER["Your Code"]

    USER --> SE["Single Exchange<br/>nexrade.Binance  nexrade.Mexc  nexrade.Gate ..."]
    USER --> SP["Spot - Multi-exchange spot<br/>spot aggregator"]
    USER --> FU["Futures - Multi-exchange futures<br/>futures aggregator"]
    USER --> DP["Data Providers<br/>Coingecko  CoinMarketCap  DexScreener  CoinPaprika  DIA"]

    SE  --> IFACE["Consistent interface<br/>same methods on every exchange<br/>swap exchange by changing one string"]
    SP  --> AUTO["Auto credential loading<br/>BOT_ACCOUNT env  account_map  prefix"]
    FU  --> AUTO
    SP  --> PAR["Parallel cross-exchange helpers<br/>best_ask  all_prices  all_balances"]
    FU  --> PARF["Parallel cross-exchange helpers<br/>best_ask  all_prices  all_positions"]
    DP  --> DPNOTE["Always available via Spot<br/>or standalone  no trading required"]

    IFACE   --> SHARED["Shared Infrastructure"]
    AUTO    --> SHARED
    PAR     --> SHARED
    PARF    --> SHARED
    DPNOTE  --> SHARED

    SHARED --> REQ["nexrade_req<br/>Rate-limit bypass for all public calls"]
    SHARED --> CACHE["Redis Cache<br/>Per-method TTL  namespaced per account"]
    SHARED --> ERR["Safe error handling<br/>no exceptions  handle_error  is_success"]
```

---

## Production pattern: cache loop + trading loop

For multi-symbol trading at exchange scale — every pair on a venue, 1,000+
symbols — split the workload by request class instead of fanning out from one
process. This is what `examples/utilities/cache_*_ws.py` are built for.

**1. Cache loop — one always-on process owns all public data.** It streams
prices over WebSocket (`cache_bybit_ws.py`, `cache_binance_ws.py`) or polls
public HTTP through `nexrade_req` with rate-limit bypass, and writes to Redis:
best bid/ask and 24h tickers per symbol, balances, open orders, trade history,
and any derived values the strategy needs (funding, PnL, indicators).

**2. Trading loop — one process owns all authenticated calls.** Strategy logic
reads Redis for every input it needs — prices, balances, positions, open
orders — and spends its HTTP budget only on the calls that must be signed:
`place_order`, `cancel_order` (and `set_leverage`, `modify_order` when the
strategy uses them).

| Process | Exchange access | What it spends budget on |
|---|---|---|
| Cache loop | WebSocket / public HTTP (`nexrade_req`) | reading everything, continuously |
| Trading loop | authenticated HTTP | order placement and cancellation only |

Why the split holds up:

- **Rate limits scale with symbols, not processes.** 1,000 pairs fanned out per
  tick from one process dies on the venue's request cap; one stream plus one
  Redis write per message covers all symbols for all consumers.
- **Auth limits are tighter than public ones.** The trading loop's headroom
  goes to orders, not to polling state it already cached.
- **N strategies share one cache.** Ten bots read one Redis instead of each
  paying its own REST fan-out.
- **Short TTLs bound the failure.** TTLs start at 1 s for fast market data
  (`get_price`, `get_orderbook`) and grow per method; a dead cache loop
  degrades to live REST reads within the TTL rather than serving stale prices.
  Every read method's `delay` parameter sets the freshness window:

  ```python
  binance.get_price('BTCUSDT')            # default TTL: 1 s
  binance.get_price('BTCUSDT', delay=0)   # no cache — always a live request
  binance.get_price('BTCUSDT', delay=5)   # cache counts as fresh for 5 s
  ```

---

## Supported exchanges

Every SDK in this table is registered and reachable from its aggregator
(`Spot(exchanges=[...])` / `Futures(exchanges=[...])`). 37 spot + 39 futures
venues, plus 5 data providers and 1 coin-margined delivery venue.

**Status legend**

- ![Done](https://img.shields.io/badge/status-Done-brightgreen) = Full support
  (public + authenticated verified)
- ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) =
  In Progress — full method surface ships and public reads work; authenticated
  paths are not live-verified (often the venue publishes no test credentials)
- ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) = Planned
- ![Maintenance](https://img.shields.io/badge/status-Maintenance-orange) =
  Maintenance
- ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) =
  Unsupported — no SDK at this layer

### CEX — centralized exchanges

| Exchange   | Spot SDK | Futures SDK | Delivery SDK |
|------------|----------|-------------|--------------|
| Binance    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) |
| Bybit      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) |
| Mexc       | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Gate       | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) |
| KuCoin     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) |
| OKX        | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) |
| Bitget     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| HTX        | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Kraken     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| BingX      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Poloniex   | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Coinex     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Cryptocom  | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Phemex     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Bitmart    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Bitrue     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| WhiteBit   | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| XT         | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Bitunix    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Toobit     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Hotcoin    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Blofin     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| OrangeX    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| CoinW      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Weex       | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Planned](https://img.shields.io/badge/status-Planned-lightgrey) |
| BTSE       | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Coinbase   | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Bitfinex   | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| LBank      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Pionex     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Probit     | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Backpack   | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Ascendex   | ![Maintenance](https://img.shields.io/badge/status-Maintenance-orange) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Bithumb    | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Upbit      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |

### DEX — decentralized / on-chain perps

Non-custodial venues: you hold the wallet and sign orders yourself (EIP-712,
EIP-712 + L2 contract signatures, or Starknet SNIP-12 settlement signing).

| Exchange   | Spot SDK | Futures SDK | Delivery SDK |
|------------|----------|-------------|--------------|
| Aster      | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Aden       | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| GateDEX Perps | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Hyperliquid | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| GRVT       | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| ApeX Omni  | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Extended   | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Lighter    | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Trade.xyz | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Polymarket Perps | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![Done](https://img.shields.io/badge/status-Done-brightgreen) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Kalshi Perps | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |
| Ondo Perps | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) | ![In Progress](https://img.shields.io/badge/status-In%20Progress-blue) | ![Unsupported](https://img.shields.io/badge/status-Unsupported-red) |

> **Spot SDK** — Done = full verified support. See [docs/spot.md](docs/spot.md).
>
> **Futures SDK** — see [docs/future.md](docs/future.md) for the per-method surface and verified exchanges.
>
> **Delivery SDK** — coin-margined, Gate.io only.

### BTSE Spot

Read public market data without API credentials or Redis. The SDK maps
`BTCUSDT` to BTSE’s spot pair `BTC-USDT`.

```python
import nexrade

spot = nexrade.exchange("btse", {"enable_cache": False})
tickers = spot.get_tickers_normalize()  # All active spot pairs in one REST request
print(spot.get_bid_ask("BTCUSDT"))
print(spot.get_precision("BTCUSDT"))
```

Authenticated methods have been tested with mocks only. The spot SDK supports
limit buys, limit sells and market sells. Market buys are disabled, and batch
order placement and order history are unsupported. Use `get_my_trades()` for fills.

---

## Documentation

| Doc | What's in it |
| --- | --- |
| **[docs/spot.md](docs/spot.md)** | Spot trading: single exchange + `Spot` aggregator, symbol format, per-method reference, examples |
| **[docs/websocket.md](docs/websocket.md)** | WebSocket streams: `WebSocketStream` (auto-reconnect, hidden threading), live tickers → Redis cache pattern, per-venue subscribe frames |
| **[docs/future.md](docs/future.md)** | Futures trading: single future exchange + `Futures` aggregator, position lifecycle, leverage, examples |
| **[docs/indicators.md](docs/indicators.md)** | 57-indicator TA library: kline / orderbook / trade inputs |
| **[docs/termplot.md](docs/termplot.md)** | Terminal plotting + colored tables: `candlestick`, subplots, themes, CLI; trading dashboards over plain stdout |
| **[docs/configuration.md](docs/configuration.md)** | Env / `BOT_ACCOUNT`, `nexrade_req`, error handling, caching, troubleshooting |

---

## Requirements

Runtime dependencies (auto-installed with `pip install nexrade`):

| Package | Version | Purpose |
|---|---|---|
| `nexrade_req` | latest | Rate-limit bypass HTTP client (public endpoints) |
| `pyureq` | latest | Authenticated HTTP client — native extension, no memory growth under sustained load |
| `requests` | `>=2.28` | Legacy HTTP client (being migrated to pyureq) |
| `redis` | `>=4.0,<=7.4.1` | Caching backend (on by default; disable per-SDK with `enable_cache=False`) |
| `orjson` | `>=3.8` | Fast JSON serialization |
| `numpy` | `>=1.24` | Numeric helpers (indicators) |
| `websocket-client` | `>=1.6,<2.0` | WebSocket streams (`nexrade.utils.websocket_wrapper`) |
| `PyJWT` | `>=2.0,<3.0` | Auth-token signing (Upbit) |

---

## Verify it works

Run a one-liner to confirm install + public REST access. No credentials needed — this hits the public price endpoint.

```bash
python -c "import nexrade; print(nexrade.Binance({}).get_price('BTCUSDT'))"
```

You should see a float price (e.g. `71234.5`). If you see `0`, your network or the exchange is unreachable — see [Troubleshooting](docs/configuration.md#troubleshooting-shared).

### Caching

Redis caching is **on by default** — `redis` is installed with nexrade and caching speeds up repeated reads (orderbooks, tickers, balances, klines) while letting multiple bots share one cache (keys namespaced per exchange + per account).

If you don't run a Redis server, pass `enable_cache=False` in any SDK config to skip Redis entirely (a no-op cache is used; every read is a miss and falls through to a live fetch, no connection is attempted):

```python
import nexrade
binance = nexrade.Binance({"enable_cache": False})   # no Redis server needed
print(binance.get_price("BTCUSDT"))
```

#### Running Redis on Windows

`redis` is the Python client *and* the name of the server itself — `pip install redis` only ships the client. You also need a running `redis-server`. Options for Windows:

- [`nexrade/nexrade-cache`](https://github.com/nexrade/nexrade-cache) — Rust, drop-in for Redis 7, **~10–13% faster** on single-key ops vs Redis 7.0.15 (`redis-benchmark -c 50 -n 100000 -q`, loopback, no TLS). Same org as this SDK, so cache-key formats stay compatible.
- [`microsoftarchive/redis`](https://github.com/microsoftarchive/redis) — Microsoft's archived native port. Use tag `2.8.9` (last stable). Windows service or standalone `redis-server.exe`.
- [Memurai](https://www.memurai.com/) — drop-in replacements for production.

Run the server, then `nexrade.Binance({...})` connects to `localhost:6379` by default. To use a different Redis database, pass `redis_index`:

```python
import nexrade
binance = nexrade.Binance({"redis_index": 1})   # uses db=1
print(binance.get_price("BTCUSDT"))
```

If Redis runs on a non-default host or port, configure it through the SDK config — `nexrade.utils.redis_cache` accepts `redis_host`, `redis_port`, and `redis_password` keys:

```python
import nexrade
binance = nexrade.Binance({
    "redis_host": "redis.internal",
    "redis_port": 6380,
    "redis_password": "secret",
    "redis_index": 1,
})
print(binance.get_price("BTCUSDT"))
```

---

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for setup, code style, and the PR process. Spot SDKs are the primary focus; futures and delivery modules are functional but cross-exchange coverage is still being filled in (see [Supported exchanges](#supported-exchanges)).

## License

MIT — see [LICENSE](LICENSE) for the full text.

Copyright © 2024–2026 nexrade