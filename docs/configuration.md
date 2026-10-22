# Configuration & shared infrastructure

This document covers the cross-cutting concerns that apply to **both** the spot
and futures SDKs: environment & credential loading, the `nexrade_req` rate-limit
bypass layer, error handling, Redis caching, the supported-exchanges matrix, and
development / testing.

If you're new to nexrade, start with the root [README](../README.md) and then
jump into either [spot](spot.md) or [future](future.md).

---

## Table of contents

- [Environment & credential loading](#environment--credential-loading)
- [Core modules](#core-modules)
- [HTTP transport — why pyureq instead of requests](#http-transport--why-pyureq-instead-of-requests)
- [Rate-limit bypass — `nexrade_req`](#rate-limit-bypass--nexrade_req)
- [Error handling](#error-handling)
- [Caching](#caching)
- [Supported exchanges](#supported-exchanges)
- [Development & tests](#development--tests)
- [Troubleshooting (shared)](#troubleshooting-shared)

---

## Environment & credential loading

Credentials are loaded automatically from the `BOT_ACCOUNT` environment
variable — a JSON dict mapping logical account names to credential objects:

```json
{
  "MEXC_MAIN":  {"API_KEY": "xxxx", "API_SECRET": "yyyy"},
  "BYBIT_BOT2": {"API_KEY": "aaaa", "API_SECRET": "bbbb"},
  "CMC_MAIN":   {"API_KEY": "your-coinmarketcap-key"}
}
```

Both `Spot` and `Futures` aggregators resolve each exchange's credentials in
this order:

1. **Explicit mapping** in `account_map` — e.g. `"bybit": "BYBIT_BOT2"`.
2. **Prefix pattern** — `exchange.upper() + prefix`, e.g. `MEXC_MAIN` when
   `prefix = "_MAIN"`.
3. **Bare upper name** — `MEXC`.
4. **Public-only fallback** — the exchange still loads, but no authenticated
   methods are usable.

If the JSON is malformed, the aggregator silently falls back to public-only
access for all exchanges.

### Override the env var directly

Pass `env_data` to skip the env-var lookup entirely — useful in tests and
notebooks:

```python
spot = nexrade.Spot({
    "exchanges": ["mexc", "bybit"],
    "env_data": {
        "MEXC_MAIN": {"API_KEY": "xxx", "API_SECRET": "yyy"},
        "BYBIT_BOT2": {"API_KEY": "aaa", "API_SECRET": "bbb"},
    },
    "account_map": {"prefix": "_MAIN", "bybit": "BYBIT_BOT2"},
})
```

---

## Core modules

| Module                       | Description                                                                                                                                      |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `nexrade.__init__`           | Public entry points: `Spot`, `Futures`, `exchange()`, `future_exchange()`, `http()`. Lazy `nexrade.Binance` / `nexrade.binance_future` via `__getattr__`. |
| `sdk/spot/nexrade.py`        | `class Spot` — multi-exchange spot aggregator with env/account resolution and cross-exchange helpers.                                            |
| `sdk/future/nexrade.py`      | `class Futures` — multi-exchange futures aggregator (parallel to `Spot`).                                                                       |
| `sdk/spot/*.py`              | Per-exchange spot SDKs implementing a common interface.                                                                                         |
| `sdk/future/*.py`            | Per-exchange futures SDKs (subset of exchanges — see [Supported exchanges](#supported-exchanges)).                                               |
| `sdk/delivery/*.py`          | Per-exchange delivery (coin-margined) SDKs. Gate.io only.                                                                                          |
| `sdk/spot/_coingecko.py`     | CoinGecko data provider.                                                                                                                         |
| `sdk/spot/_coinmarketcap.py` | CoinMarketCap data provider (same interface as CoinGecko).                                                                                      |
| `sdk/spot/_dexscreener.py`   | DexScreener data provider — on-chain/DEX pairs by chain + address, no auth.                                                                   |
| `sdk/spot/_coinpaprika.py`   | CoinPaprika data provider — CEX market data (12,000+ coins), OHLCV, exchanges, tags; no auth on the free host.                                 |
| `sdk/spot/_dia.py`           | DIA data provider — oracle prices from exchange trade data; case-sensitive symbols, no bulk/history endpoints.                                 |
| `api/`*                      | Raw HTTP API wrappers (no caching, minimal logic) used internally by the SDKs.                                                                   |
| `utils/redis_cache.py`       | Redis-backed caching with `RedisCacheManager`.                                                                                                   |
| `utils/req.py`               | Thin wrapper: `nexrade.http()` → `req.client()` → `nexrade_req.Client()`.                                                                        |

---

## HTTP transport — why pyureq instead of requests

Every exchange API client in the `nexrade/api/` layer uses `pyureq.Session()`
for its authenticated session:

```python
import pyureq
self.session = pyureq.Session()  # private/authenticated calls
```

### The problem with `requests` in long-running processes

`requests` is the standard Python HTTP library — and it's fine for scripts,
CLIs, and short-lived processes. But a 24/7 trading bot that makes hundreds of
authenticated API calls per minute hits two problems that compound over days:

**1. TCP TIME_WAIT accumulation.** When a TCP connection closes, the OS holds
the socket in `TIME_WAIT` state (typically 60–240 seconds) before freeing it.
Python's `requests` opens a new connection per session when the pool is
exhausted; at high frequency, closed sockets pile up in `TIME_WAIT` faster than
the OS reaps them. The process hits two simultaneous failures: (a) ephemeral
port exhaustion on the client side, and (b) growing kernel socket-table memory
that the process can't control.

**2. Unbounded session memory.** `requests.Session` connection pools hold onto
idle connections by default. Under sustained high-frequency use, each thread's
session accumulates socket objects, headers dicts, and intermediate buffers.
The process RSS grows steadily — not from a true leak, but from the pool never
releasing connections at rest. After 6–12 hours of production trading, a
`requests`-based bot can show 2×–4× its startup memory with no change in
traffic.

### How pyureq fixes all three

`pyureq` is a drop-in replacement for `requests.Session` with the same
`get()`/`post()`/`request()` API, backed by a native compiled extension
(`_pyureq.pyd` on Windows, `.so` on Linux). Three differences matter for
production bots:

- **~1.8× faster per request, lower tail latency under concurrency.**
  Benchmarked mean latency across GET/POST: pyureq 1.5 ms vs requests 2.8 ms.
  At 1 000 concurrent threads, pyureq delivers 19% more throughput and 17×
  fewer timeouts — the compiled response parser holds the GIL for ~0.3 ms vs
  requests' ~0.8 ms, so GIL contention drops sharply under load.
- **Aggressive connection-pool lifecycle.** pyureq reuses connections but
  actively cleans up idle/stale connections. Socket objects are freed as soon
  as they're no longer needed rather than held in the pool indefinitely. This
  prevents the slow RSS creep that `requests` exhibits under sustained load.
- **Native connection management.** The compiled extension handles TCP
  handshake, TLS negotiation, and socket cleanup at the C level, bypassing
  Python's garbage-collector-driven socket finalization. `TIME_WAIT`
  connections are closed deterministically rather than waiting for the GC to
  discover them.

The result: a bot running pyureq for authenticated calls runs faster, uses
less CPU, and stays at a flat memory baseline regardless of uptime — hours,
days, or weeks.

---

## Rate-limit bypass — `nexrade_req`

All **public** HTTP calls in every exchange SDK are routed through `nexrade_req`
— a dedicated HTTP client layer built for high-frequency crypto data fetching.

### What it solves

- Exchange public endpoints have strict rate limits (e.g. Binance: 1200
  weight/min). Hitting them directly from your server IP will get you banned or
  throttled.
- `nexrade_req` routes requests through a configurable endpoint, supporting
  rotating proxies and scraping infrastructure, so your trading system never
  gets blocked on public data.

### How to use it

- Pass a `nexrade_req.Client` instance as the `scraping` key in any SDK config.
- If `scraping` is omitted, the SDK falls back to plain `requests` (suitable
  for testing or low-frequency use).

```python
import nexrade

# Create a nexrade_req client (handles rate-limit bypass for all public calls)
http = nexrade.http()             # anonymous
http = nexrade.http("API_KEY")    # with your nexrade_req key

# Pass it to a single exchange
binance = nexrade.Binance({
    "scraping": http,
})

# Or pass it to all exchanges at once via Spot
spot = nexrade.Spot({
    "exchanges": ["mexc", "bybit", "gate", "binance"],
    "scraping":  nexrade.http("API_KEY"),
})
```

> **Important:** `scraping` affects only **public** (unauthenticated) endpoints
> like `get_price`, `get_orderbook`, `get_tickers`, and `get_klines`.
> Authenticated calls (orders, balances) always use direct connections via
> the `session_auth` client.

---

## Error handling

### Return sentinels

nexrade never raises from SDK methods. Every failed call returns one of
four safe values — call sites can check for these without try/except:

| Sentinel | Returned by | Meaning |
|---|---|---|
| `0` | `get_price` | Failure (network, auth, malformed response). |
| `(0, 0)` | `get_bid_ask`, `get_balance` | Same as above. |
| `error_message` (`{'msg': 'failed'}`) | `place_order`, `cancel_order`, `cancel_orders`, `get_order`, `get_open_orders`, etc. | Retryable failure — `sdk.is_success(resp)` returns `False`. |
| `skip_message` (`{'msg': 'skip'}`) | Same order methods | Caller should NOT retry (insufficient balance, order already filled, etc.). |

For the full per-method return contract, see [spot.md → Return conventions](spot.md#return-conventions)
or [future.md → Return conventions](future.md#return-conventions).

Every SDK exposes a `handle_error` callback (default: `_default_handle_error`)
that:

- Logs the error message (controlled by `is_show_error`).
- Returns the appropriate sentinel value above **instead of raising**.
- Can be overridden via config at init time **or** replaced directly on the
  instance after init.

### Override at init

```python
mexc = nexrade.Mexc({
    "api_key": "...",
    "secret": "...",
    "handle_error": my_callback,
})
```

### Override after init

```python
mexc = nexrade.Mexc({"api_key": "...", "secret": "..."})

def _handle_error(func, error, params=None, *args, **kwargs):
    mess = f"*ERROR* {func} | {error}"
    if params:
        mess += f" | params={params}"
    if mexc.is_show_error:
        mexc.log(mess)
    if func == "get_price":
        return 0
    elif func == "get_bid_ask":
        return 0, 0
    elif func == "get_balance":
        return 0, 0
    elif func in ("place_order", "batch_place_orders"):
        if "Insufficient position" in str(error):
            return mexc.skip_message
    if not mexc.debug:
        sleep(random.randint(mexc.error_waiting, mexc.error_waiting * 2))
    return mexc.error_message

mexc.handle_error = _handle_error
```

The signature is always `(self, func: str, error: Exception, params=None, *args, **kwargs)`
where `func` is the method name that failed and `params` is the dict passed to
the failing method (may be `None`). Return `sdk.error_message` to signal a
retryable failure, `sdk.skip_message` to silently skip, or a safe default
value (`0`, `(0, 0)`, etc.) for data methods.

### Skip-on-every-error switch (`skip_exception`)

If an SDK should skip on **every** error (instead of sleeping and retrying on
unmatched ones), set the top-level `skip_exception` key in `EXCHANGE_INFO`
(sibling of `exceptions` / `sentinels`):

```python
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'skip_exception': 'ANY_ERROR',                     # or 'ALL_ERROR' / 'ALL'
    'sentinels': {...},
}
```

Accepted values for `skip_exception`:

| Value | Behaviour |
|---|---|
| `'ANY_ERROR'` / `'ALL_ERROR'` / `'ALL'` (case-insensitive) | Skip every error; `last_error_class = 'AnyError'`. |
| `(PRECISE, COARSE, ...)` (tuple/list) | Skip every error; `last_error_class = PRECISE`, `last_error_types = [COARSE, ...]`. |
| any other string | Skip every error; `last_error_class = <that string>`. |

When `skip_exception` is absent and `exceptions` is present and non-empty, the
SDK falls back to the normal match-vs-retry behaviour (matched key -> skip,
unmatched -> sleep + retry).

### Silencing errors

Three knobs, in order of aggression:

```python
binance.is_show_error = False   # stop printing the *ERROR* lines
binance.debug = True            # skip the post-error sleep
binance.error_waiting = 0       # set the sleep base to 0
```

---

## Caching

Optional, enabled when Redis is available. Cache keys follow the pattern
`{type}:{exchange-market}:{rest}` where `{exchange-market}` is `binance-SPOT`,
`bybit-FUTURE`, etc. (exchange name + market type):

- `BEST_PRICE:{exchange-market}:{symbol}`
- `ORDERBOOK:{exchange-market}:{symbol}`
- `TICKER:{exchange-market}`
- `BALANCE:{exchange-market}:{user_hash}:{token}` — `{user_hash}` is the first
  12 hex chars of `sha256(api_key)`; the raw key is never embedded in cache keys.

Each SDK ships with default TTLs per method. Pass a `delays` dict in config to
override them:

```python
mexc = nexrade.Mexc({
    "api_key": "...",
    "secret": "...",
    "delays": {
        "get_bid_ask":       1,      # cache 1s
        "get_price":         1,
        "get_orderbook":     1,
        "get_tickers":       10,
        "get_precision":     10000,  # rarely changes
        "get_account_wallet": 100,
        "get_balance":       100,
        "get_open_orders":   10,
        "get_order":         30,
        "get_history_orders": 100,
    }
})
```

Each method resolves its TTL as:

- explicit `delay` parameter → `delays[method_name]` → `0` (no cache).

Pass `delay=0` on any call to skip the cache entirely for that call.
`delay=-1` (the default) uses the method's TTL from the `delays` config. Any
positive integer sets a custom TTL for that one call.

> Redis behavior depends on the failure mode:
>
> - **Redis package not installed** — `nexrade` raises `RuntimeError` at SDK
>   construction time (one clear error, not per-call). `redis` is a core
>   dependency of nexrade and ships with `pip install nexrade`; this
>   normally only happens if you installed with `pip install --no-deps`
>   and forgot redis. Either reinstall nexrade normally or pass
>   `enable_cache=False` (or `redis_cache=NullCache()`).
> - **Redis reachable at startup, then connection drops mid-run** — the SDK
>   prints an error per failed cache call but continues falling through to
>   the live API. To eliminate the noise, restart Redis (`redis-server`)
>   or pass `delays={}` to disable cache entirely.

---

## Supported exchanges

The full capability matrix lives in the root
[README → Supported exchanges](../README.md#supported-exchanges). Both
[spot](spot.md) and [future](future.md) docs link to it from their own
sections to keep the matrix in one place.

---

## Development & tests

Install dependencies:

```bash
pip install -e .        # install package in editable mode
pip install -e .[dev]   # with dev dependencies (pytest, coverage)
```

Run the tests:

```bash
pytest --ignore=tests/termplot --ignore=tests/stress             # offline + integration suite
pytest --ignore=tests/termplot --ignore=tests/stress --cov=nexrade  # + coverage
```

> `tests/termplot/` contains demo scripts that hang `pytest` collection
> (see [Troubleshooting](#troubleshooting-shared)). Always pass
> `--ignore=tests/termplot` unless you're running a specific demo by path.
>
> `tests/stress/` holds standalone CLI stress-runners (currently
> `tests/stress/stress_redis_cache.py`) — invoke them directly with
> `python tests/stress/stress_redis_cache.py`. They aren't pytest tests
> and don't need to be excluded for correctness, but `--ignore=tests/stress`
> keeps a bare `pytest` collection silent.

The full suite runs **integration tests by default** — these hit live
exchange APIs to verify connectivity, kline/orderbook/trade shapes, and
the `Spot` / `Futures` aggregators end-to-end. Pass `--skip-integration`
on offline CI runners or sandboxed environments that can't reach the
exchanges.

- With `--skip-integration` (offline): unit tests + SDK method-existence
  checks + Redis cache + normalize helpers. No network calls. Fast
  (~30 s).
- Without it (default): everything in offline suite + live tests against
  the registered exchanges. Requires network egress; will fail or skip
  tests in sandboxed environments. Slower (~2–5 min).

The unit suite (indicators, naming patterns, Redis cache, normalize
helpers) covers everything that doesn't need a network. Authenticated
integration tests require a `BOT_ACCOUNT` env var with valid credentials.
See [CONTRIBUTING.md](../CONTRIBUTING.md) for the full development guide
and [tests/conftest.py](../tests/conftest.py) for the opt-out flag.

The script-style integration tests in [tests/](../tests/)
(`test_kline_normalize_*.py`, `test_nexrade_*.py`,
`test_orderbook_normalize_*.py`, `test_trades_normalize_*.py`) are runnable
directly as well:

```bash
python tests/test_kline_normalize_spot.py
python tests/test_nexrade_spot.py
```

---

## Troubleshooting (shared)

**Redis isn't running — does nexrade crash?**

It depends on when Redis fails:

- **At SDK construction (no Redis server, package not installed)** — nexrade
  raises `RuntimeError` once. Install Redis or pass `enable_cache=False`.
- **Mid-run (connection drops after startup)** — nexrade prints an error per
  failed cache call but continues. Restart Redis or pass `delays={}` to
  silence the noise.

**`BOT_ACCOUNT` is set but `spot.list()` shows `'public'` for an exchange.**

The aggregator looks up `EXCHANGE + account_map['prefix']` (default prefix
`_MAIN`). So `mexc` looks for `MEXC_MAIN`. Either (a) match the prefix, (b)
set `"prefix": ""` to use the bare exchange name, or (c) add an explicit
`"mexc": "MY_CUSTOM_KEY"` to `account_map`. If the JSON is malformed, the
aggregator silently falls back to public-only for all exchanges.

**`delay=0` in a method call — does it skip cache?**

Yes. The three values:

- `delay=0` — always hits the live API (no cache read or write).
- `delay=-1` (the default) — uses the method's TTL from the `delays` config.
- `delay=N` (any positive integer) — sets a custom TTL for this one call only (overrides the `delays` config).

**`place_order` returned `{'msg': 'failed'}` or `{'msg': 'skip'}`.**

`{'msg': 'failed'}` is the generic `error_message` sentinel — check the logs
for the exchange's error. `{'msg': 'skip'}` is `skip_message` — the SDK
intentionally skipped (insufficient balance, lot size, price out of bounds,
order already cancelled, etc.). The triggering rules are hardcoded per-SDK
in `_default_handle_error`.

**My bot hangs for 30–60 seconds after a failed call.**

That's by design. `_default_handle_error` sleeps
`random.randint(error_waiting, error_waiting*2)` seconds after any failure
(default `error_waiting=30`). Set `debug=True` to skip the sleep:

```python
binance = nexrade.Binance({})
binance.debug = True
```

**I need a testnet. Where's the testnet config?**

Every exchange SDK (future + spot) accepts a `testnet` config key. When set
to `True`, both `session_auth` and `session_unauth` route requests to the
exchange's testnet endpoints. No URL manipulation needed.

```python
import nexrade

# Mainnet (default)
binance = nexrade.Binance({"api_key": "...", "secret": "..."})

# Testnet — single config flag
binance_test = nexrade.Binance({
    "api_key": "...",
    "secret": "...",
    "testnet": True,
})

# Works with all 50 SDKs (future + spot)
spot_test = nexrade.Spot({
    "exchanges": ["binance", "bybit", "gate"],
    "testnet": True,
    "account_map": {"prefix": "_TESTNET"},
})

# Works with the Futures aggregator too
futures_test = nexrade.Futures({
    "exchanges": ["bybit", "gate", "kraken", "binance"],
    "testnet": True,
})
```

### Which exchanges have a real testnet?

| Has Real Testnet | Same URL (no-op when `testnet=True`) |
|---|---|
| Binance (futures & spot) | OKX |
| Bybit (futures & spot) | MEXC |
| Coinbase (sandbox) | CoinEx |
| Gate | HTX |
| KuCoin | Bitmart |
| Phemex | BingX |
| Kraken | WhiteBit |
| Hyperliquid | XT |
| | Bitunix, Bithumb, Toobit, Upbit, Pionex, Probit, CoinUp, Gopax, HashKey, Bitrue, Poloniex, Ascendex, Backpack, Bitfinex |

For exchanges without a real testnet, the SDK still accepts `testnet=True` —
the URL just stays the same (a no-op), but the config remains consistent
across the whole SDK.

### Manual URL override (legacy)

For granular control, you can still override the base URL after init. This is
useful if your exchange has a testnet the SDK doesn't auto-detect:

```python
import nexrade

# Initialize with mainnet (default)
spot_client = nexrade.Mexc({"api_key": "...", "secret": "..."})

# Switch to testnet URLs
spot_client.session_auth.base_url = 'https://testnet-api.mexc.com'
spot_client.session_unauth.base_url = 'https://testnet-api.mexc.com'

# Now all calls use testnet
price = spot_client.get_price('BTCUSDT')
```

Set both `session_auth` (authenticated requests: orders, balances) and
`session_unauth` (public requests: prices, orderbook, tickers) to ensure all
traffic routes to testnet. This works for any exchange SDK — just replace the
URLs with the exchange's testnet endpoints.

**I'm getting rate-limited on public endpoints. How do I use `nexrade_req`?**

Pass a `nexrade_req` `Client` as the `scraping` key in your config. See
[Rate-limit bypass — `nexrade_req`](#rate-limit-bypass--nexrade_req) above.
Without an API key, the SDK falls back to plain `requests` (fine for
low-frequency use, will get throttled under load).

**How do I silence the error logs entirely?**

Three knobs, in order of aggression:

```python
binance.is_show_error = False   # stop printing the *ERROR* lines
binance.debug = True            # skip the post-error sleep
binance.error_waiting = 0       # set the sleep base to 0
```

---

See also: [Indicators](indicators.md) · [Spot](spot.md) · [Future](future.md) · [README](../README.md)