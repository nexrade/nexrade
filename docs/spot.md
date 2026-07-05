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
print(spot.list_providers())    # ["coingecko", "coinmarketcap"]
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

CoinGecko and CoinMarketCap are built-in providers accessible through the
same `Spot` object alongside your trading exchanges — no trading required.

```python
import nexrade

# Standalone
cg = nexrade.Coingecko({})
print(cg.get_price("BTC"))
print(cg.get_trending())

cmc = nexrade.CoinMarketCap({"api_key": "YOUR_CMC_KEY"})
print(cmc.get_global_market())

# Via Spot instance (always loaded alongside your exchanges)
spot.coingecko.get_price("ETH")
spot.coinmarketcap.get_market_data("BTC")
```

`spot.list_providers()` returns the loaded provider names so you can check
what's available.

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
| `get_ticker_normalize` | `(delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `[{symbol, lastPrice, bidPrice, askPrice, volume, quoteVolume, priceChangePercent, ...}, ...]` — unified 24h ticker schema across all exchanges |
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