# Futures trading

Perpetual futures and delivery (coin-margined) trading, including leverage
management, position lifecycle, and the multi-exchange `Futures` aggregator.

If you're looking for spot trading, see [spot.md](spot.md). For shared
infrastructure (env, error handling, caching, `nexrade_req`, supported
exchanges matrix), see [configuration.md](configuration.md). For technical
analysis helpers that work on both spot and futures normalized data, see
[indicators.md](indicators.md).

> **Status:** Functional and stable. See the README's futures column for current per-exchange coverage; some per-exchange methods may differ from spot — check the per-exchange source for the exact signature.

---

## Table of contents

- [Quick start](#quick-start)
- [Futures aggregator (`nexrade.Futures`)](#futures-aggregator-nexradefutures)
- [Cross-exchange futures helpers](#cross-exchange-futures-helpers)
- [Per-exchange futures methods](#per-exchange-futures-methods)
- [Delivery SDK](#delivery-sdk)
- [Examples](#examples)
- [Supported exchanges (futures)](#supported-exchanges-futures)
- [Troubleshooting (futures)](#troubleshooting-futures)

---

## Quick start

### Single futures exchange

```python
import nexrade

# Public only (no credentials)
bybit = nexrade.BybitFuture({})
print(bybit.get_price("BTCUSDT"))

# Lazy pascal / snake access — both equivalent
binance_f = nexrade.BinanceFuture({'api_key': '...', 'secret': '...'})
mexc_f    = nexrade.mexc_future({'api_key': '...', 'secret': '...'})

# Factory function (preferred when the exchange name is dynamic)
client = nexrade.future_exchange('bybit', {'api_key': '...', 'secret': '...'})
```

### Multi-exchange futures aggregator

```python
import nexrade

futures = nexrade.Futures({
    'exchanges': ['bybit', 'gate', 'mexc'],
    'scraping':  nexrade.http('API_KEY'),   # rate-limit bypass for public calls
    # BOT_ACCOUNT env var should contain:
    # {
    #   "BYBIT_MAIN": {"API_KEY": "...", "API_SECRET": "..."},
    #   "GATE_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
    #   "MEXC_MAIN":  {"API_KEY": "...", "API_SECRET": "..."}
    # }
    'account_map': {
        'prefix': '_MAIN',       # BYBIT_MAIN, GATE_MAIN, MEXC_MAIN
        'bybit':  'BYBIT_BOT2',  # explicit override for one exchange
    },
})

print(futures.list())              # {'bybit': 'auth', 'gate': 'auth', 'mexc': 'public'}
print(futures.list_auth())         # ['bybit', 'gate']
print(futures.best_ask('BTCUSDT')) # ('gate', 71080.4)
print(futures.all_positions())     # {'bybit': [...], 'gate': [...], 'mexc': 'public'}

# Access styles — all equivalent
futures.bybit
futures.bybit_future
futures['gate']
futures['gate_future']
```

> Pass `'exchanges': 'all'` to load every registered futures exchange
> (see [Supported exchanges](../README.md#supported-exchanges)).

---

## Futures aggregator (`nexrade.Futures`)

`nexrade.Futures` is the futures counterpart to `nexrade.Spot`. Same config
shape, same `account_map` resolution, same access patterns.

```python
futures = nexrade.Futures({
    'exchanges':     ['bybit', 'gate', 'mexc'],
    'scraping':      req.client(),
    'is_show_error': True,
    'account_map': {
        'prefix': '_MAIN',
        'bybit':  'BYBIT_BOT2',
    },
})
```

The aggregator manages its own thread pool for cross-exchange parallel
calls. Size it via `max_workers` (default: `min(32, cpu_count*4)`); pass
`max_workers=0` to fall back to inline (sequential) execution — useful for
tests and debugging.

**Auth & access:**

```python
futures.list()           # {'bybit': 'auth', 'gate': 'auth', 'mexc': 'public'}
futures.list_auth()      # ['bybit', 'gate']
futures.list_public()    # ['mexc']
futures.is_auth('gate')  # True

futures.bybit            # bybit client (or .bybit_future)
futures['gate']          # gate client (or futures['gate_future'])
futures.has('mexc')      # True if loaded
futures.close()          # shut down thread pool
```

---

## Cross-exchange futures helpers

| Method | Returns | Notes |
|--------|---------|-------|
| `futures.list()` | `{"bybit": "auth", "gate": "public", ...}` | Auth status per exchange |
| `futures.list_auth()` | Exchange names with valid credentials | |
| `futures.list_public()` | Exchange names with public-only access | |
| `futures.is_auth("bybit")` | `True` / `False` | |
| `futures.all_prices(symbol)` | `{"bybit": 71100.0, ...}` | Fetched in parallel |
| `futures.best_ask(symbol)` | `("gate", 71080.4)` | Lowest ask across exchanges |
| `futures.best_bid(symbol)` | `("bybit", 71129.2)` | Highest bid across exchanges |
| `futures.all_positions(symbol=None)` | `{"bybit": [...], "gate": [...]}` | Positions per exchange (parallel) |
| `futures.all_tickers_normalize()` | `{"bybit": [...], "gate": [...]}` | 24h tickers per exchange |
| `futures.close()` | `None` | Shut down the thread pool |

Pass `candidates=[...]` to `all_prices`, `best_ask`, `best_bid`, or
`all_tickers_normalize` to restrict the scan to a subset of the loaded
exchanges.

---

## Per-exchange futures methods

Every futures exchange SDK exposes a consistent interface for market data
and trading, but **extends** it with futures-specific methods (`set_leverage`,
position lifecycle helpers, etc.). The set of extensions varies per
exchange — see the per-exchange source in `nexrade/sdk/future/` for the
exact surface.

### Parameters: `delay`

Most read methods accept a `delay` argument with the same semantics as
spot: `delay=-1` (default) uses the SDK's per-method default from
`config['delays']`; `delay=0` always goes to the network; `delay=N` caches
the response for `N` seconds. See [spot.md → Parameters: `delay`](spot.md#parameters-delay).

### Return conventions

nexrade never raises from these methods. Every call returns either a real
value or one of three sentinels: `0` / `(0, 0)` for numeric failures,
`error_message` (a `dict`) when an order/position/wallet call fails, and
`skip_message` (a `dict`) when the caller should NOT retry — e.g.
"insufficient margin", "position already closed", "order not found".

For `Raw`-return methods, check the response with `sdk.is_success(resp)`:

```python
position = bybit.my_position('BTCUSDT')
if not bybit.is_success(position):
    # error_message or skip_message — handle appropriately
    ...
```

`get_balance` is not part of the canonical futures surface — the five
representative exchanges above do not expose it. These newer SDKs add a
spot-style `get_balance(token)` convenience returning `(total, available)`:
aden, apex, blofin, coinw, extended, gateperpdex, hotcoin, kalshi, lighter,
ondoperps, polymarket. Everywhere else, use `get_account_wallet()` for the
wallet snapshot and `my_position()` for position-level data.

### Method reference

The methods below are representative of the
![Done](https://img.shields.io/badge/status-Done-brightgreen) exchanges
(Bybit, Mexc, Gate, KuCoin, Bitget). Other exchanges implement most of
these but may have minor signature differences.

### Market data — public, no auth

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `get_price` | `(symbol, is_ask=True, delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `float` — ask or bid price; `0` on failure |
| `get_orderbook` | `(symbol, limit=20, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw orderbook dict from exchange |
| `get_orderbook_normalize` | `(symbol, limit=20)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{"bids": [[p,q],...], "asks": [[p,q],...]}` — canonical input for orderbook indicators |
| `get_market_trades` | `(symbol, limit=1000, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw recent trades from exchange |
| `get_market_trades_normalize` | `(symbol, limit=500)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Canonical input for trade-based indicators |
| `get_klines` | `(symbol, timeframe='1m', start=None, end=None, limit=1000)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw klines array from exchange |
| `get_kline_normalize` | `(symbol, timeframe='1m', start_time=None, end_time=None, limit=200)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | 8-field canonical kline shape — see [indicators.md](indicators.md) |
| `get_tickers` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw tickers list/dict from exchange |
| `get_tickers_normalize` | `(delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Unified 24h ticker schema |
| `get_symbol_details` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw symbol info from exchange |
| `get_precision` | `(symbol=None, delay=999)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Per-symbol precision map, venue-keyed — key names vary by venue (bybit: `minTradeUSDT`, `minQty`/`maxQty`, `qtyStep`, `sizeMultiplier`, `tickSize`, `pricePrecision`, `qtyPrecision`; gate adds leverage bounds). Use [`calculate_qty`](#order-sizing-with-calculate_qty) for sizing that is normalized across venues. |

### Funding rates

On supported venues, `sdk.get_funding_rate_normalize(symbol)` returns
`funding_rate`, `next_funding_time` and `mark_price`. Use the normalized
method for scheduling: some venues' raw `get_funding_rate` methods return
settled history instead.

```python
from datetime import datetime, timezone

quote = bybit.get_funding_rate_normalize('BTCUSDT')
if quote.get('next_funding_time'):
    settlement = datetime.fromtimestamp(quote['next_funding_time'] / 1000, timezone.utc)
    print(settlement, quote['funding_rate'])
```

- `next_funding_time` is the upcoming settlement in Unix **milliseconds**.
  `0` means the exchange did not provide a usable future timestamp. Don't
  schedule a trade from that row or assume an eight-hour interval.
- `funding_rate` can change until settlement. When the timestamp is `0`,
  the rate may be historical. `mark_price` is `0.0` when unavailable.
- HTX also supports `get_funding_rates()` for all markets in one request,
  keyed by unified symbol.

### Account & positions — auth required

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `get_account_wallet` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw wallet snapshot from exchange (includes unrealized PnL, margin used, etc.) |
| `my_position` | `(delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw open positions for the account — no symbol argument; venue-native shape (size, entry price, unrealized PnL, leverage). Use `my_position_normalize` below for the unified schema. |
| `my_position_normalize` | `(delay=-1)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Open positions in the unified schema — see [Unified positions](#unified-positions-my_position_normalize). `[]` when nothing is open or the call fails. Available on every futures SDK. |

### Orders — auth required

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `place_order` | `(symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw order response or `error_message`. `reduce=True` sends a reduce-only flag and will **not** flip the position on one-way accounts. `marginMode` is `'cross'` (full account margin) or `'isolated'` (position-only). |
| `get_order` | `(symbol, orderId=None, clientOid=None, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw order status dict or `error_message` |
| `get_pending_orders` | `(symbol, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw open orders list for the symbol |
| `cancel_order` | `(symbol, orderId=None, clientOid=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw cancel response or `error_message` / `skip_message` |
| `cancel_orders` | `(symbol)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw batch cancel response. Unlike spot, futures `cancel_orders` does **not** accept `order_ids`/`client_oids` — it always cancels everything on the symbol. For selective cancels, loop `cancel_order` per id. |
| `cancel_all_orders` | `()` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw response for cancel-everything-across-symbols |
| `modify_order` | `(symbol, newPrice=None, newSize=None, orderId=None, clientOid=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw amended-order response |
| `get_historical_position` | `(symbol=None, limit=100, delay=-1)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Historical closed positions |

> `size` is the venue's wire unit — base coins on some exchanges, a count of contracts on others — and the position helpers' `qty` is the same number. Use [`calculate_qty`](#order-sizing-with-calculate_qty) to turn a USD budget into it.

### Position lifecycle helpers

These are convenience wrappers around `place_order` / `cancel_order` for
common position-management flows. Available on most
![Done](https://img.shields.io/badge/status-Done-brightgreen) exchanges;
check the per-exchange source if you don't see one.

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `set_leverage` | `(symbol, leverage)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw response from exchange. **Call before opening a position** — leverage is per-symbol, per-margin-mode. Bounds vary by exchange; check `get_symbol_details()` for the actual limits. |
| `open_position_limit` | `(symbol, qty, price_precision, ask_price, is_long)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw limit-order entry response. `is_long=True` opens a long; `False` opens a short. |
| `open_position_fill` | `(symbol, qty, price_precision, is_long, is_market=True)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw market-or-fill entry response |
| `close_position_limit` | `(symbol, qty, price_precision, ask_price, is_long)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw limit-order close response. Pass the matching `is_long` for the position you're closing. |
| `close_position_fill` | `(symbol, qty, price_precision, is_long, is_market=True)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw market-or-fill close response |
| `loop_order_limit` | `(symbol, qty, side, reduce, price_precision, is_long, temp_price=None)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw final-order response after looping limit orders until filled |
| `loop_order_fill` | `(symbol, qty, side, reduce, price_precision, is_long, is_market=True)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw final-order response after looping orders until filled |
| `loop_cancel` | `(symbol, orderid)` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | Raw cancel confirmation after looping until confirmed |
| `cancel_side_orders` | `(symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={})` | ![Raw](https://img.shields.io/badge/return-Raw-lightgrey) | No return value. `side='BUY'` cancels open long entries; `side='SELL'` cancels open short entries. Leave `orders_id` / `all_order` empty to act on every pending order on the symbol — the method fetches the open-order list itself. The parameter names are the same on every futures SDK; positional calls are the most portable form. |
| `order_normalize` | `(raw)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Static method. Converts any exchange's raw order response to `{"orderId", "avgPrice", "status"}` or `None`. Available on all futures SDKs. |

### Cross-exchange helpers

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `futures.all_positions(symbol=None)` | parallel across exchanges | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{exchange: position_data, ...}` — fetched in parallel |
| `futures.all_positions_normalize(candidates=None)` | parallel across exchanges | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{exchange: [unified position rows], ...}` — the `my_position_normalize` schema per exchange; only authenticated exchanges with the method are queried, failures are omitted |
| `futures.best_ask` / `best_bid` | parallel across exchanges | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `(exchange, price)` — same shape as spot |
| `futures.all_prices` | parallel across exchanges | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | `{exchange: price, ...}` — same shape as spot |

### `order_normalize(raw)` → unified order dict

Every futures SDK exposes a **static** `order_normalize(raw)` method that
converts the exchange-specific raw order response (from `get_order`,
`open_position_fill`, `close_position_limit`, etc.) into a unified dict:

```python
{"orderId": str, "avgPrice": str|None, "status": str|None}
```

Returns `None` if the input is not a valid order response (e.g.
`error_message` or `skip_message` sentinel). Each SDK handles its own
key mapping internally — Bybit uses `result.list[0].orderId`, OKX uses
`data[0].ordId`, Gate uses flat `id`, etc. This lets cross-exchange
code inspect order results without branching on exchange name:

```python
result = client.open_position_fill("BTCUSDT", qty, prec, is_long=True)
norm = client.order_normalize(result)
if norm and norm["status"] == "filled":
    fill_price = float(norm["avgPrice"])
```

### Unified positions (`my_position_normalize`)

`my_position` returns each venue's raw position shape. `my_position_normalize` maps it into one schema, so position logic does not branch on the exchange. It is available on every futures SDK.

```python
for pos in bybit.my_position_normalize():
    if pos["symbol"] == "BTCUSDT" and pos["side"] == "long":
        print(pos["contracts"], pos["entryPrice"], pos["unrealizedPnl"])
```

| Key | Meaning |
|---|---|
| `symbol` | Unified symbol (`BTCUSDT`) |
| `side` | `long` / `short` — read from the venue's side field, or from the sign of the size. `''` when neither exists |
| `positionSide` | The venue's own leg name where it has one (`long`/`short`/`both`/`net`), else `''` |
| `contracts` | Position size as a positive number, in the venue's wire unit — base coins or contracts |
| `entryPrice`, `markPrice`, `liquidationPrice` | Prices; `0` where the venue publishes none |
| `leverage` | Leverage; `0` where the venue publishes none |
| `unrealizedPnl`, `notional` | Unrealized PnL and position value in quote currency |
| `marginMode` | `cross` / `isolated` where the venue publishes one, else `''` |
| `timestamp` | Last update time in milliseconds; `0` where the venue publishes none |

Zero-size records are dropped, so the list only holds positions you currently have open.

The aggregator wraps this as `futures.all_positions_normalize(candidates=None)`: every authenticated exchange's unified positions in one parallel call, keyed by exchange name.

### Order sizing with `calculate_qty`

`place_order`'s `size` — the `qty` that every `open_position_*` / `close_position_*` helper takes — is the venue's wire unit: base coins on Binance, Bybit, Bitget or Hyperliquid, but a count of venue contracts on OKX, Gate, KuCoin, HTX, MEXC or Kraken. `calculate_qty` turns a USD budget into that unit from the venue's own precision record, so one call sizes an order on any exchange.

```python
sizing = bybit.calculate_qty("BTCUSDT", 100)   # $100 notional
if sizing is None:
    ...   # below the venue minimum, or the metadata is unknown — do not place the order
bybit.open_position_fill("BTCUSDT", sizing["orderQty"], sizing["pricePrecision"], is_long=True)
```

| Method | Signature | Return format | Returns |
|--------|-----------|:---:|---------|
| `calculate_qty` | `(symbol, usd, price=None)` | ![Normalized](https://img.shields.io/badge/return-Normalized-brightgreen) | Sizing dict (keys below), or `None` |

| Key | Meaning |
|---|---|
| `orderQty` | What to pass as `qty` to the position helpers (the `size` of `place_order`) — base coins on unit venues, contracts on contract venues |
| `baseQty` | The same quantity in base-asset units |
| `notional` | Order value at `price`; never more than `usd` |
| `quantityType` | `'unit'` or `'contract'` |
| `qtyStep` | The step `orderQty` was floored to |
| `contractSize` | Base units per contract; `None` on unit venues |
| `symbol`, `price` | The symbol and price the sizing used |
| `pricePrecision`, `qtyPrecision` | The venue's price and quantity precisions |

- **Floored, never rounded up.** The quantity is the largest whole number of steps that fits the budget, and a budget that is an exact multiple of the step keeps its last step.
- **Venue minimums apply.** The minimum order size, and the minimum notional where the venue publishes one, are read from the precision record. A budget that cannot clear them returns `None`.
- **Fails closed.** `None` — never an exception — when the symbol is unknown, the price cannot be fetched, or the venue's step, contract size or unit cannot be determined. Treat it as "do not place this order".
- **Price.** Fetched through `get_price(symbol)` when `price` is omitted.
- **Symbols.** Pass the unified form (`BTCUSDT`); native spellings are matched too, including the bare asset (`BTC`) that Hyperliquid keys precision by.
- **Precision loads on first use.** The precision map is fetched once through `load_symbols()`; pass `create_symbol_details=True` when constructing the SDK to load it at start-up instead.

The unit is declared per SDK in `EXCHANGE_INFO`:

| `quantity_type` | Wire size | Venues | Contract size field |
|---|---|---|---|
| `'unit'` | Base coins | Binance, Bybit, Bitget, Hyperliquid, … | — |
| `'contract'` | Contracts / lots | OKX, Gate, KuCoin, HTX, MEXC, Kraken, … | Declared per venue in `contract_size_field` — `ctVal` (OKX), `sizeMultiplier` (Gate, KuCoin, HTX, MEXC), `contractSize` (Kraken), `oneLotSize` (CoinW) |

Kalshi additionally declares `price_per_contract`: its quote is dollars per contract, so one contract costs its quoted price and the contract size is not applied again.

Spot SDKs expose the same helper and are sized in base coins.

---

## Delivery SDK

Coin-margined delivery contracts live in `nexrade/sdk/delivery/`. Gate.io
is the only currently-implemented delivery exchange — see the
[supported-exchanges matrix](../README.md#supported-exchanges).

API surface mirrors the futures SDK (same `get_price`, `place_order`,
position helpers, etc.), but routes to Gate's delivery endpoints.

```python
import nexrade

gate = nexrade.GateDelivery({'api_key': '...', 'secret': '...'})

# Symbols are dated contracts: BTC_USDT_20260925, ETH_USDT_20251226, ...
print(gate.get_price('BTC_USDT_20260925'))

delivery = nexrade.Delivery({
    'exchanges':    ['gate'],
    'account_map':  {'prefix': '_MAIN'},
})
print(delivery.list())          # {'gate': 'auth'}
print(delivery.gate.get_price('BTC_USDT_20260925'))
```

---

## Examples

Real-world futures strategies. See
[examples/strategy/README.md](../examples/strategy/README.md) for detailed
documentation.

- **[Futures Arbitrage](../examples/strategy/arbitrage_future.py)** — Monitors
  cross-exchange futures price spreads, validates margin, and executes
  simultaneous long/short positions when profitable. Includes optional
  funding-rate arbitrage (long on negative funding, short on positive
  funding). Defaults to `dry_run=True` so you can scan without placing
  real orders.

```python
import nexrade

# From examples/strategy/arbitrage_future.py — initialization only
strategy = StrategyTrading(
    exchanges=['gate', 'bybit', 'bitget'],
    symbols=['BTC_USDT', 'ETH_USDT'],
    position_size_usdt=100,
    leverage=1,
    min_spread_percent=0.5,
    trading_fee_percent=0.05,
    scraping_key='YOUR_NEXRADE_REQ_KEY',
    scan_interval=5,
    dry_run=True,    # flip to False to actually trade
)
```

---

## Supported exchanges (futures)

See the futures column of [README → Supported exchanges](../README.md#supported-exchanges) for the source of truth.

---

## Troubleshooting (futures)

**`all_positions()` returns an exchange with value `'public'`.**

The aggregator fetches positions only from authenticated exchanges. An
exchange loaded without credentials (public-only) appears in the result
with no entry, or is skipped — depending on which path the call takes. If
you expect a position from `mexc` and don't see it, check `futures.list()`
to confirm `mexc` shows `'auth'`, not `'public'`.

**`set_leverage` fails with "leverage exceeds limit".**

Each exchange enforces different leverage caps per symbol and per margin
mode (cross vs isolated). Check the exchange's symbol info via
`sdk.get_symbol_details(symbol)` for the actual limits, or call
`sdk.get_precision()` to inspect the normalized precision map.

**`place_order` returns `{'msg': 'failed'}` immediately.**

The SDK's error handler short-circuits with `error_message` on
authentication, lot-size, price-tick, or balance failures. Check
`is_show_error=True` logs for the underlying exchange error message. See
[Configuration → Error handling](configuration.md#error-handling) for the
`handle_error` callback shape.

**Order rejected for "position would cross".**

On most exchanges you need to set the leverage first via
`sdk.set_leverage(symbol, leverage)` and then place the order. Some
exchanges also require you to switch the position's margin mode
(`cross` ↔ `isolated`) before opening.

For all other shared concerns (Redis, `BOT_ACCOUNT` resolution, testnet
URLs, rate limits, error silencing) see
[Configuration → Troubleshooting (shared)](configuration.md#troubleshooting-shared).

---

See also: [Configuration](configuration.md) · [Indicators](indicators.md) · [Spot](spot.md) · [README](../README.md)