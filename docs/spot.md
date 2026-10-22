# Spot trading

Spot market data, spot trading, multi-exchange aggregation, and data
providers. This is the primary, fully-supported surface of nexrade.

If you're looking for futures, see [future.md](future.md). For shared
infrastructure (env, error handling, caching, `nexrade_req`, supported
exchanges matrix), see [configuration.md](configuration.md). For technical
analysis helpers, see [indicators.md](indicators.md).

---

## Table of contents

- [Quick start](#quick-start)
- [Data providers](#data-providers)
- [Examples](#examples)
- [Symbol format](#symbol-format)
- [Spot cross-exchange helpers](#spot-cross-exchange-helpers)
- [Per-exchange spot SDK methods](#per-exchange-spot-sdk-methods)
- [WebSocket streams (recipe)](#websocket-streams-recipe)
- [Troubleshooting (spot)](#troubleshooting-spot)

---

## Quick start

### Single exchange

```python
import nexrade

# Public only (no credentials)
binance = nexrade.Binance({})
print(binance.get_price("BTCUSDT"))

# Or via factory function
binance = nexrade.exchange("binance", {})

# With credentials and rate-limit bypass
binance = nexrade.Binance({
    "api_key":  "...",
    "secret":   "...",
    "scraping": nexrade.http("API_KEY"),
})
```

### Multi-exchange spot client

```python
import nexrade

spot = nexrade.Spot({
    "exchanges": ["mexc", "bybit", "gate"],
    "scraping":  nexrade.http("API_KEY"),  # rate-limit bypass for all public calls
    # BOT_ACCOUNT env var should contain a JSON dict:
    # {
    #   "MEXC_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
    #   "BYBIT_BOT2": {"API_KEY": "...", "API_SECRET": "..."}
    # }
    "account_map": {
        "prefix": "_MAIN",     # MEXC_MAIN, GATE_MAIN, ...
        "bybit":  "BYBIT_BOT2" # bybit uses a different account
    },
})

print(spot.list())              # {"mexc": "auth", "bybit": "auth", "gate": "public"}
print(spot.list_auth())         # ["mexc", "bybit"]
print(spot.list_public())       # ["gate"]
print(spot.list_providers())    # ["coinmarketcap", "coingecko", "dexscreener", "coinpaprika", "dia"]
print(spot.best_ask("BTCUSDT")) # ("gate", 71107.5)

# Access styles — all equivalent
spot.mexc
spot.mexc_spot
spot["gate"]
spot["gate_spot"]
```

The `Spot` aggregator loads multiple exchange clients from a single config
dict, resolves credentials automatically from the `BOT_ACCOUNT` env var
(see [configuration.md](configuration.md#environment--credential-loading)),
and exposes cross-exchange helpers (`best_ask`, `all_prices`, `all_balances`)
that run in parallel.

---

## Data providers

CoinGecko, CoinMarketCap, DexScreener, CoinPaprika and DIA are built-in
providers accessible through the same `Spot` object alongside your trading
exchanges — no trading required.

```python
import nexrade

# Standalone
cg = nexrade.Coingecko({})
print(cg.get_price("BTC"))
print(cg.get_trending())

cmc = nexrade.CoinMarketCap({"api_key": "YOUR_CMC_KEY"})
print(cmc.get_global_market())

dex = nexrade.DexScreener({})                  # no API key — all routes are public
print(dex.get_price("PEPE"))                   # symbol → biggest live pool
print(dex.get_pair("solana", "0x…pairAddress"))
print(dex.get_markets(limit=20))               # top boosted pools by 24h volume

cp = nexrade.CoinPaprika({})                   # no API key on the free host
print(cp.get_price("BTC"))
print(cp.get_markets(limit=10))                # rank-ordered, like CoinGecko
print(cp.get_klines("BTC", interval="24h"))

dia = nexrade.DIA({})                          # oracle prices, no API key
print(dia.get_price("BTC"))                    # case-sensitive symbol → uppercased
print(dia.get_price_by_address("Ethereum", "0x…tokenAddress"))
print(dia.get_market_cap("ETH"))               # Price × CirculatingSupply

# Via Spot instance (always loaded alongside your exchanges)
spot.coingecko.get_price("ETH")
spot.coinmarketcap.get_market_data("BTC")
spot.dexscreener.get_trending()
spot.coinpaprika.get_global_market()
spot.dia.get_price("BTC")
```

`spot.list_providers()` returns the loaded provider names so you can check
what's available.

### DexScreener caveats

DexScreener is pair-oriented, so it is not a drop-in for the two CEX
providers. Know these before swapping it in:

- Pairs are keyed by **chain + address**. `get_pair`, `get_pairs`,
  `get_tokens`, `get_token_pairs` and `get_price_by_address` take a `chain`
  (`DexScreener.chains()` lists the known ids).
- `get_price("PEPE")` resolves a symbol through search, which returns at most
  30 pools. The biggest *live* pool wins (pools with zero 24h volume are
  dropped, then `min_liquidity` / `min_volume` floors, default `$10,000`), but
  a token whose real pool sits outside those 30 rows resolves wrong. For
  anything that matters, pass `chain=` or use the address-based methods.
- `get_markets()` / `get_trending()` are **synthesized** from DexScreener's
  boosted-token feed (there is no chain-wide listing endpoint) and are ordered
  by 24h volume / boost amount — not market-cap rank. `rank` is always `0`.
- There is **no `get_global_market()`** and **no OHLCV/kline** method — the API
  serves neither. `get_categories()` is the closest thing to global stats:
  aggregate market cap / liquidity / volume per trending meta category.
- Public routes are capped at **60 requests/min** (300/min on `/tokens/v1`),
  so every method caches; lower `delay` per call or in `delays` config to trade
  freshness for rate-limit headroom.

| Method                                       | Returns                                                     |
| -------------------------------------------- | ----------------------------------------------------------- |
| `get_price("PEPE", delay=-1, chain=None)`    | USD price of the token's biggest live pool                    |
| `get_prices(["PEPE", "WIF"])`                | `{SYMBOL: price}`                                             |
| `get_market_data("PEPE")`                    | Full normalized pool row (see below)                          |
| `get_markets(limit=50, page=1, chain=None)`  | Top boosted pools by 24h volume                              |
| `get_trending(limit=20, chain=None)`         | Same rows ordered by boost amount                             |
| `search(query, chain=None)`                  | Up to 30 normalized pools matching symbol/name/address        |
| `get_pair(chain, pair_address)`              | One pool by chain + pair address                              |
| `get_pairs(chain, [pair_address, …])`        | Up to 30 pools per call (chunked automatically)               |
| `get_token_pairs(chain, token_address)`      | Every pool a token trades in on that chain                    |
| `get_tokens(chain, [token_address, …])`      | Latest pool per token address (300 rpm route, ≤30 per call)   |
| `get_price_by_address(chain, token_address)` | USD price for a known contract — no symbol resolution         |
| `get_boosts(top=True)`                       | Boosted tokens (paid promotion), with `total_amount`          |
| `get_profiles(recent=False)`                 | Tokens with a claimed profile (socials, website, CTO flag)    |
| `get_categories()`                           | Trending meta categories with aggregate cap / liquidity       |
| `DexScreener.chains()`                       | Known `chainId` values (static — the API has no list route)   |

Normalized pool row:

```python
{
    "symbol": "PEPE", "name": "Pepe", "price": 0.001277,
    "market_cap": 1313390.0, "volume_24h": 2324638.26, "change_24h": 21.47,
    "rank": 0, "id": "<pairAddress>",
    "chain": "solana", "dex": "raydium",
    "pair_address": "FCEn…", "token_address": "B5WT…",
    "base_token": "PEPE", "quote_token": "SOL",
    "base_address": "B5WT…", "quote_address": "So11…",
    "liquidity_usd": 362464.98, "fdv": 1313390.0, "price_native": 1.142e-05,
    "txns_24h": {"buys": 18206, "sells": 18819},
    "url": "https://dexscreener.com/solana/…", "created_at": 1716658709000,
    "boost_amount": 0.0,
}
```

### CoinPaprika

CoinPaprika is a CEX-oriented provider (12,000+ coins across 350+ exchanges),
so `get_markets`/`get_price`/`get_global_market`/`search` are drop-in
compatible with CoinGecko and CoinMarketCap. The differences worth knowing:

- Coins are keyed by a **slug id** (`btc-bitcoin`, `eth-ethereum`), not a
  ticker. Symbol lookups resolve through the cached ticker window first, then
  `/search/`. Pass a slug id directly to skip resolution.
- The quota is **monthly** (free: 20,000 requests/month), not per-minute, and
  there is no burst limit. TTLs are long by design and every method caches; a
  single `/tickers` call is ~1.6 MB, so avoid `delay=0` in a hot loop.
- `get_markets()` is **genuinely rank-ordered** (unlike the DEX/oracle
  providers) — `/tickers` returns coins by market-cap rank, capped at 2000
  assets on the free plan.
- `get_trending()` is **synthesized** as the biggest 24h movers
  (`losers=True` for the downside) — CoinPaprika has no trending feed.
- OHLCV is thin on free: `get_klines()` (`/ohlcv/historical`) serves only the
  last 24 hours at `24h` granularity. For daily history use
  `get_historical_ticks()` (price/volume/market-cap back a year) — that is
  close+volume, not OHLC.
- A key switches to `api-pro.coinpaprika.com` and is sent as the whole
  `Authorization` header (no `Bearer`). `eth_dominance` and `markets` are `0`
  in `get_global_market` — `/global` publishes neither.

| Method                                        | Returns                                                    |
| --------------------------------------------- | ---------------------------------------------------------- |
| `get_price("BTC", quote="USD")`               | USD (or `quote`) price of a symbol or slug id              |
| `get_prices(["BTC", "ETH"])`                  | `{SYMBOL: price}` from one cached window                   |
| `get_market_data("BTC")`                      | Full normalized tick row (see below)                       |
| `get_markets(limit=250, page=1)`              | Top coins by market-cap rank (≤2000 on free)               |
| `get_trending(limit=20, losers=False)`        | Synthesized 24h movers                                     |
| `get_global_market()`                         | Market-wide cap / volume / BTC dominance / ATHs            |
| `search(query, limit=6)`                      | Normalized currency matches                                |
| `get_ticker("BTC")`                           | One coin's full tick (all change buckets, supply, ATH)     |
| `get_coin("BTC")`                             | Descriptive data: supply, tags, links, team (no price)     |
| `get_coin_markets("BTC")`                     | Every market a coin trades on                              |
| `get_coin_events("BTC")`                      | Conferences, releases, hard forks                          |
| `get_exchanges()` / `get_exchange("binance")` | Exchange list / one exchange                               |
| `get_exchange_markets("binance")`             | Every market on an exchange                                |
| `get_tags()` / `get_tag("proof-of-work")`     | Categories / one category                                  |
| `get_klines("BTC", interval="24h")`           | OHLC candles (thin on free — see above)                    |
| `get_historical_ticks("BTC", start=…)`        | Daily price/volume/market-cap points                       |
| `convert_price(1.5, "BTC", "ETH")`            | Convert an amount between two assets                       |
| `get_ticker_by_contract("eth-ethereum", "0x…")` | Tick for a token by platform + contract                  |
| `CoinPaprika.quotes()` / `.intervals()`       | Accepted quote currencies / history intervals              |

Normalized tick row:

```python
{
    "symbol": "BTC", "name": "Bitcoin", "price": 81203.17,
    "market_cap": 1631091168068.0, "volume_24h": 28691834893.9, "change_24h": 4.2,
    "rank": 1, "id": "btc-bitcoin",
    "quote": "USD",
    "change_1h": -0.02, "change_6h": 0.28, "change_12h": 0.16,
    "change_7d": 3.1, "change_30d": -5.4, "change_1y": 42.0,
    "market_cap_change_24h": 4.2, "volume_24h_change_24h": 29.27,
    "total_supply": 20086550.0, "max_supply": 21000000.0, "beta_value": 1.02291,
    "ath_price": 126198.0, "percent_from_ath": -35.6,
    "last_updated": "2026-09-19T11:04:16Z",
}
```

### DIA

DIA (diadata.org) is an oracle provider — prices sourced directly from exchange
trade data. The parity interface works, but the data model differs enough to
call out:

- **Symbols are case-sensitive and not unique.** Lowercase `btc` resolves to an
  unrelated $0.025 token; `BTC` is Bitcoin. Every lookup uppercases first. When
  the contract matters, use `get_price_by_address(blockchain, address)`.
- **`get_markets()` / `get_trending()` are synthesized** from a bounded leading
  slice of DIA's symbol list (`universe_size`, default 50), priced one request
  per symbol and cached as a unit. Rows are re-ranked by volume; `rank` is
  always `0` (DIA publishes none) and list-row `market_cap` is `0.0` (needs a
  per-symbol GraphQL supply call).
- **`volume_24h` / `change_24h` are DIA's *yesterday* figures** (no trailing-24h
  field exists). The raw values are also exposed as `price_yesterday` /
  `volume_yesterday_usd`. Do not sum `volume_24h` across providers.
- **No OHLCV/history, no `get_global_market()`, no pair/liquidity data** — DIA
  prices assets, not pools. `get_market_data()` / `get_market_cap()` do fetch
  market cap as `Price × CirculatingSupply`.

| Method                                            | Returns                                                    |
| ------------------------------------------------- | ------------------------------------------------------------ |
| `get_price("BTC", blockchain=None)`               | USD price (symbol uppercased)                                |
| `get_prices(["BTC", "ETH"])`                      | `{SYMBOL: price}`                                            |
| `get_market_data("BTC")`                          | Normalized row **with** market cap (extra GraphQL call)      |
| `get_markets(limit=50, page=1)`                   | Synthesized universe by volume (`rank` 0)                    |
| `get_trending(limit=20)`                          | Same universe ranked by 24h change                           |
| `search(query)`                                   | Symbol substring matches (bare rows, no price)               |
| `get_quotation("BTC")` / `get_quotation_by_address(...)` | Raw normalized quotation row                          |
| `get_price_by_address(blockchain, address)`       | Unambiguous price by contract                                |
| `get_supply("BTC")` / `get_supplies("BTC")`       | GraphQL supply (one / all sources)                           |
| `get_market_cap("BTC")`                           | `Price × CirculatingSupply`                                  |
| `get_change_24h("BTC")`                           | Percent vs `PriceYesterday`                                  |
| `get_exchanges()`                                 | DIA's scrape coverage (CEX/DEX venues)                       |
| `symbols()` / `blockchains()`                     | All quotable symbols / all supported chains                  |

Normalized quotation row:

```python
{
    "symbol": "BTC", "name": "Bitcoin", "price": 81203.62,
    "market_cap": 0.0,                       # 0.0 in list rows; get_market_data fills it
    "volume_24h": 11541212397.18,            # DIA's VolumeYesterdayUSD
    "change_24h": 3.86,                       # vs PriceYesterday
    "rank": 0, "id": "Bitcoin:0x000…",
    "blockchain": "Bitcoin", "address": "0x000…",
    "price_yesterday": 78186.13, "volume_yesterday_usd": 11541212397.18,
    "timestamp": 1789814399000, "source": "diadata.org",
}
```

---

## Examples

Real-world trading strategies and utilities demonstrating nexrade's spot
capabilities. See [examples/strategy/README.md](../examples/strategy/README.md)
for detailed documentation.

- **[DCA Bot](../examples/strategy/dca_spot.py)** — Dollar cost averaging:
  buys fixed USDT amount when price drops below threshold. Supports multiple
  exchanges with automatic precision handling.
- **[Spot Arbitrage](../examples/strategy/arbitrage_spot.py)** — Cross-exchange
  arbitrage scanner for spot markets. Monitors price spreads and executes
  profitable trades.
- **[Grid Trade (Gate.io)](../examples/strategy/grid_trade_spot_gate.py)** —
  Grid trading strategy example on a single exchange.

---

## Symbol format

Always pass symbols in the unified `BTCUSDT` format — no separators, quote
asset at the end. Each SDK has an internal `reformat_symbol()` that converts
to the exchange's native format before every API call. You never need to know
or manage per-exchange symbol conventions.

```python
# Same call on every exchange — nexrade handles the conversion
binance.get_price('BTCUSDT')   # native: BTCUSDT
gate.get_price('BTCUSDT')      # converts to: BTC_USDT
kucoin.get_price('BTCUSDT')    # converts to: BTC-USDT
htx.get_price('BTCUSDT')       # converts to: btcusdt

# Inspect the native form directly
sdk.reformat_symbol('BTCUSDT')  # → whatever the exchange's API expects
```

> Every SDK has a `reformat_symbol(symbol)` method that returns the
> exchange's native form, so you can preview or override per-exchange
> without hard-coding conversions.

---

## Spot cross-exchange helpers

These live on the `Spot` aggregator and run calls in parallel across the
loaded exchanges.

| Method                       | Returns                                                      |
| ---------------------------- | ------------------------------------------------------------ |
| `spot.list()`                | `{"mexc": "auth", "bybit": "auth", "gate": "public", ...}`   |
| `spot.list_auth()`           | Exchange names with valid credentials                        |
| `spot.list_public()`         | Exchange names with public-only access                       |
| `spot.list_providers()`      | Loaded data provider names                                   |
| `spot.is_auth("mexc")`       | `True` / `False`                                             |
| `spot.all_prices("BTCUSDT")` | `{"mexc": 71100.0, ...}` — fetched in parallel               |
| `spot.best_ask("BTCUSDT")`   | `("gate", 71080.4)` — lowest ask across exchanges            |
| `spot.best_bid("BTCUSDT")`   | `("bybit", 71129.2)` — highest bid across exchanges          |
| `spot.all_balances("USDT")`  | `{"mexc": {"total": ..., "available": ...}, ...}`            |
| `spot.total_usdt()`          | `{"mexc": 1200.5, ...}` — total portfolio value per exchange |

---

## Per-exchange spot SDK methods

Every exchange SDK exposes a consistent interface. All **core** methods are
available on every exchange class. **Extended** methods are present on a
subset — check `hasattr(sdk, '<method_name>')` or the
[supported-exchanges matrix](../README.md#supported-exchanges) for
per-exchange coverage.

### Parameters: `delay`

Most read methods accept a `delay` argument:

- `delay=-1` (default) — use the SDK's per-method default from `config['delays']`
  in the constructor. See [`Base.delays`](../README.md#caching).
- `delay=0` — always go to the network; never read from cache.
- `delay=N` — cache the response for `N` seconds; treat cache hits as fresh.

If the SDK has caching disabled (`enable_cache=False`), `delay` is ignored
and every call is a live fetch.

### Return conventions

nexrade never raises from these methods. Every call returns either a real
value or one of three sentinels you should check for:

| Sentinel | Returned by | Meaning |
|---|---|---|
| `0` | `get_price` | Failure — see `log_error` for the cause. |
| `(0, 0)` | `get_bid_ask`, `get_balance` | Failure — same as above. |
| `error_message` (a `dict`) | `place_order`, `cancel_order`, `cancel_orders`, `get_order`, `get_open_orders`, `get_history_orders`, `get_my_trades` | Failure — `sdk.is_success(response)` returns `False` on this. |
| `skip_message` (a `dict`) | Same order methods | Caller should NOT retry — e.g. "insufficient balance", "order already filled", "order not found". |

For `Raw`-return methods, check the response with `sdk.is_success(resp)`:

```python
orders = binance.get_open_orders("BTCUSDT")
if not binance.is_success(orders):
    # error_message or skip_message — handle appropriately
    ...
```

### Method reference

**Return format legend**

- ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) —
  same structure returned by every exchange, safe to use without per-exchange
  parsing
- ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) — raw response
  from the exchange API, structure varies per exchange

### Market data — public, no auth

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `get_price` | `(symbol, is_ask=True, delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `float` — ask or bid price; `0` on failure |
| `get_bid_ask` | `(symbol, delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `(float, float)` — (bid, ask); `(0, 0)` on failure |
| `get_precision` | `(symbol=None, delay=999)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{symbol: {"mintradeAmount": float, "maxtradingQty": float, "minStepQty": float, "minStepPrice": float, "qtyPrecision": int, "pricePrecision": int}}` |
| `get_orderbook` | `(symbol, limit=150, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw orderbook dict from exchange |
| `get_orderbook_normalize` | `(symbol, limit=20)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{"bids": [[p,q],...], "asks": [[p,q],...]}` (sorted) — canonical input for orderbook-based indicators |
| `get_tickers` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw tickers list/dict from exchange |
| `get_tickers_normalize` | `(delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `[{symbol, lastPrice, bidPrice, askPrice, volume, quoteVolume, priceChangePercent, ...}, ...]` — unified 24h ticker schema across all exchanges |
| `get_klines` | `(symbol, timeframe, start_time, end_time, limit=200)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw klines array from exchange |
| `get_kline_normalize` | `(symbol, timeframe='1m', start_time=None, end_time=None, limit=200)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | 8-field `[[ts_ms, o, h, l, c, vol, quote_vol, trades_count], ...]` — canonical input for kline-based indicators |
| `get_market_trades` | `(symbol, limit=1000, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw recent trades from exchange |
| `get_market_trades_normalize` | `(symbol, limit=500)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `[{"price","quantity","timestamp","is_buyer_maker"}, ...]` — canonical input for trade-based indicators |
| `get_symbol_details` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw symbol info from exchange |

### Account — auth required

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `get_balance` | `(token, delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `(float, float)` — (total, available); `(0, 0)` on failure |
| `total_assets` | `(skip_token=[])` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `(float, float, dict)` — (total_usdt, usdt_free, {token: usdt_value}) |
| `get_account_wallet` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw wallet snapshot from exchange |

### Orders — auth required

| Method | Signature | Return format | Notes |
|--------|-----------|:---:|-------|
| `place_order` | `(symbol, size, price, side, order_type, time_in_force, client_oid)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw order response or `error_message` on failure |
| `cancel_order` | `(symbol, order_id, client_oid=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw cancel response from exchange |
| `cancel_orders` | `(symbol, order_ids=[], client_oids=[])` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw batch cancel response |
| `get_order` | `(symbol, order_id=None, client_oid=None, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw order status dict |
| `get_open_orders` | `(symbol=None, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw open orders list |
| `get_history_orders` | `(symbol, start_time, end_time, limit=100)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw order history list |
| `get_my_trades` | `(symbol, start_time, end_time, limit=...)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw trade history list |

### Utilities — core

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `create_client_oid` | `(symbol, is_custom=False, name_strategy=...)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `str` — unique client order ID for tracking |

### Extended methods — subset of exchanges

Not all exchanges implement these. Calling on an unsupported exchange raises
`AttributeError`.

| Method | Signature | Return format | Notes |
|--------|-----------|:---:|-------|
| `open_buy` | `(symbol, qty, price_precision, bid_price=0)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Places a buy limit order only if none is already open. Implemented on a subset — check `hasattr(sdk, 'open_buy')`. |
| `open_sell` | `(symbol, qty, price_precision, ask_price=0)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Places a sell limit order only if none is already open. Same coverage rule as `open_buy`. |
| `open_buy_skip_existing` | `(symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Cancels the outdated matching buy order first, then places fresh. Same coverage rule as `open_buy`. |
| `open_sell_skip_existing` | `(symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Cancels the outdated matching sell order first, then places fresh. Same coverage rule as `open_buy`. |
| `cancel_side_orders` | `(symbol, side, skip_price=0, skip_text_id=None, all_orders={})` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | No return value; cancels all open orders on one side, optionally skipping by price or client ID prefix |
| `get_currencies` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Full list of supported tokens with deposit/withdraw info. Implemented on a subset — check `hasattr(sdk, 'get_currencies')` or the [supported-exchanges matrix](../README.md#supported-exchanges). |
| `get_all_orders` | `(...)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Full order history without time filter. |
| `get_subaccounts` | `()` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | List sub-accounts under the master account. Now Gate only |

> **Raw** methods return the exchange's native response structure. Use
> exchange docs to parse fields like `orderId`, `clientOrderId`, `status`,
> etc.
>
> **Tip:** To check whether a raw response succeeded without knowing the
> exchange structure, call `sdk.is_success(response)` — returns `True` if
> the response is a non-empty list or a non-empty dict that is not an
> error, `False` otherwise.
>
> ```python
> orders = binance.get_open_orders("BTCUSDT")
> if binance.is_success(orders):
>     for order in orders:
>         print(order["orderId"], order["price"])
> ```

---

## Supported exchanges (spot)

See the spot column of [README → Supported exchanges](../README.md#supported-exchanges) for the source of truth.

---

## WebSocket streams (recipe)

nexrade ships REST only. The repo does include `nexrade.utils.websocket_wrapper`
(a thin reconnect/heartbeat helper) but it is **not** a full WS client — pair
nexrade for REST/RPC with `websockets` (or `asyncio`, `aiohttp`, etc.) for
live streams. The pattern below is what production bots use.

**Install:** `pip install websockets`

**Example — live book ticker on Binance:**

```python
import asyncio
import json
import websockets
import nexrade

binance = nexrade.Binance({})

async def stream_book_ticker(symbol="BTCUSDT"):
    # Binance uses lowercase symbol in stream names: BTCUSDT -> btcusdt
    stream = f"{symbol.lower()}@bookTicker"
    url = "wss://stream.binance.com:9443/ws"

    async with websockets.connect(url) as ws:
        await ws.send(json.dumps({
            "method": "SUBSCRIBE",
            "params": [stream],
            "id": 1,
        }))

        while True:
            msg = json.loads(await ws.recv())
            # {"u":..., "s":"BTCUSDT", "b":"71123.45", "B":"0.123", "a":"71123.50", "A":"0.456"}
            bid = float(msg["b"])
            ask = float(msg["a"])
            mid = (bid + ask) / 2
            print(f"{symbol}  bid={bid}  ask={ask}  mid={mid}")

asyncio.run(stream_book_ticker("BTCUSDT"))
```

> **For production:** wrap `await ws.recv()` in `try`/`except
> `websockets.ConnectionClosed` and reconnect with exponential backoff.
> Add a `ping`/`pong` heartbeat to detect silent drops. The
> `nexrade.utils.websocket_wrapper` helper handles reconnect + heartbeat
> internally — use it when you don't need a custom protocol.

**For other exchanges**, the symbol format differs — call
`sdk.reformat_symbol("BTCUSDT")` first, lowercase it, then append the
exchange's stream suffix. See the [Binance](https://binance-docs.github.io/apidocs/spot/en/#websocket-market-streams),
[Bybit](https://bybit-exchange.github.io/docs/v5/ws/connect),
[OKX](https://www.okx.com/docs-v5/en/#websocket-api), and
[Mexc](https://mexcdevelop.github.io/apidocs/spot_v3_en/#websocket-market-streams)
public docs for the exact subscription payloads.

**Common partial-book streams:**

| Exchange | Stream | URL |
|---|---|---|
| Binance | `btcusdt@depth20@100ms` | `wss://stream.binance.com:9443/ws` |
| Bybit | `orderbook.50.BTCUSDT` | `wss://stream.bybit.com/v5/public/spot` |
| OKX | `books5-BTC-USDT` | `wss://ws.okx.com:8443/ws/v5/public` |
| Mexc | `spot@public.depth.v3.api@BTCUSDT` | `wss://wbs-api.mexc.com/ws` |

Use the REST SDK to fetch the initial snapshot, then keep it in sync with
the WS diff stream for production-grade orderbook maintenance.

---

## Troubleshooting (spot)

**`get_price` returns `0`.**

That's the sentinel for failure. Errors are logged by default
(`is_show_error=True`); the underlying exception will appear in the output.
Common causes: (1) your network, (2) the exchange's public endpoint status,
(3) the symbol format (use the unified `BTCUSDT` form). See
[Configuration → Silencing errors](configuration.md#silencing-errors)
to quiet output.

For all other shared concerns (Redis, `BOT_ACCOUNT` resolution, testnet
URLs, rate limits, error silencing) see
[Configuration → Troubleshooting (shared)](configuration.md#troubleshooting-shared).

---

See also: [Configuration](configuration.md) · [Indicators](indicators.md) · [Future](future.md) · [README](../README.md)