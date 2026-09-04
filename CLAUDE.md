# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Quick reference

| Task | Command |
|---|---|
| Run the full test suite (live exchange integration by default) | `pytest` |
| Run tests offline (skip live exchange calls) | `pytest --skip-integration` |
| Run a single test file | `pytest tests/test_nexrade_spot.py` |
| Run a single test by name | `pytest -k "test_name"` |
| Build a wheel + sdist | `python -m build` |
| Publish to PyPI | `python -m twine upload dist/*` |
| Verify install + show version | `python -c "import nexrade; print(nexrade.__version__)"` |

**Always exclude `tests/termplot/` when running bare `pytest`** — those files contain
`while True:` loops that hang collection forever. Use:
```bash
pytest --ignore=tests/termplot
```
The script-style integration tests in `tests/` (e.g. `test_kline_normalize_*.py`,
`test_orderbook_normalize_*.py`) can also be invoked directly as scripts
(`python tests/test_kline_normalize_spot.py`).

## Architecture

nexrade is a multi-exchange crypto trading SDK with three layers per exchange
(spot/future/delivery):

```
nexrade/
├── __init__.py              # Lazy public API: Spot, Futures, exchange(), future_exchange(), delivery_exchange()
│                            # Lazy loads classes via __getattr__ so unused exchanges don't pay import cost
│                            # Also exposes nexrade.http() and nexrade_req rate-limit bypass
├── sdk/
│   ├── base.py              # Base class: logging, error handling, redaction, cache-key helpers
│   ├── base_spot.py         # BaseSpot — declares REQUIRED_METHODS validator (dead code: all spot SDKs inherit Base)
│   ├── base_future.py       # BaseFuture — declares REQUIRED_METHODS (actively used by some futures SDKs)
│   ├── spot/
│   │   ├── nexrade.py       # Spot aggregator — multi-exchange orchestrator with cross-exchange parallel helpers
│   │   ├── binance.py       # BinanceSpotSdk — one file per exchange
│   │   └── ...              # ~30 exchange SDKs + 2 data providers (coingecko, coinmarketcap)
│   ├── future/
│   │   ├── nexrade.py       # Futures aggregator
│   │   └── ...              # ~17 futures SDKs
│   └── delivery/
│       └── nexrade.py       # Delivery aggregator (Gate.io only, coin-margined)
├── api/                     # Thin HTTP wrappers per exchange (no caching, no business logic)
│   └── {exchange}/{version}/{spot|future}.py
├── utils/
│   ├── redis_cache.py       # RedisCacheManager + RedisCache + NullCache + resolve_cache()
│   ├── req.py               # nexrade_req.Client factory (rate-limit bypass)
│   ├── common.py            # Numeric helpers (random_digits, float_to_str, get_token_name)
│   ├── normalize.py         # Unified ticker/trade schema helpers
│   ├── websocket_wrapper.py # WebSocket support
│   └── session_wrapper.py  # Thread-pool HTTP session
└── indicators/              # 50+ technical indicators (no exchange coupling; pure Python)
```

### The two-layer split within each exchange

1. **API client** (`nexrade/api/{exchange}/{version}/...`): thin HTTP wrapper.
   Owns HMAC signing, query-param construction, timeouts. No caching, no error
   recovery, no retries — that's the SDK's job. Always exposes `(self, params)`
   signature on every endpoint method.

2. **SDK wrapper** (`nexrade/sdk/spot|future/{exchange}.py`): business logic.
   Inherits `Base` (or `BaseFuture` for new futures SDKs). Adds caching,
   error recovery, symbol reformatting, return-sentinel mapping. This is where
   the tests run.

### Aggregator pattern (Spot / Futures / Delivery)

Each aggregator class is a multi-exchange orchestrator:

- Holds a `_REGISTRY` dict mapping exchange name → `(module_path, class_name)`
- On init, reads `BOT_ACCOUNT` env var (or `env_data` config override) to
  resolve credentials
- Lazy-imports each exchange class via `importlib`
- Hoists a single `ThreadPoolExecutor` per instance (created in `__init__`,
  size from `max_workers` config) for `all_prices`/`best_ask`/etc.
- Exposes access via `mixed.binance`, `mixed['bybit']`, `mixed.get('gate')`,
  and `_spot`/`_future` aliases (`mixed.binance_spot`)
- Public providers (`coingecko`, `coinmarketcap`) are always loaded,
  excluded from `list()`/`list_auth()`

### Key contracts every SDK must implement

- **Public methods never raise** — return sentinels (`0`, `(0, 0)`, `[]`,
  `self.error_message`, `self.skip_message`) and route errors through
  `handle_error`. The default handler logs and sleeps `error_waiting` before
  returning.
- **All sensitive keys are redacted** in error logs via
  `Base.redact_sensitive(obj)` (recursive, case-insensitive on
  `secret|signature|api_?key|access_?key|token|passphrase|password`).
  `Base.log_error` runs redaction automatically before calling handlers.
- **Cache keys never contain raw `api_key`** — use `self._user_key(suffix)`
  (sha256 fingerprint of `api_key`) as the third argument to cache
  functions. The `_cache_key()` format is `"{exchange}-{market_type}"`.
- **Unified symbol format**: call sites pass `BTCUSDT`; each SDK's
  `reformat_symbol()` converts to the exchange-native form (`BTC_USDT` for
  Gate, `BTC-USD` for Kraken, `BTCUSDT` for Binance, etc.).
- **Testnet**: every API client exposes `MAINNET_URL` and `TESTNET_URL`
  class constants + `testnet=False` constructor parameter. SDK wrappers
  forward `config.get('testnet', False)` to both `session_unauth` and
  `session_auth`. Testnet flag is a no-op for exchanges without a real
  testnet endpoint (same URL is used).
- **Symbol precision loads via `Base.load_symbols()`** — never assign
  `self.symbol_details` in an SDK. `Base.__init__` sets it to `{}`; the
  `__init__` ends with `if self.create_symbol_details: self.load_symbols()`.
  `load_symbols()` calls the SDK's `get_precision()`, is idempotent once
  populated (`force_reload=True` to re-fetch), leaves a failed fetch
  retryable, and coerces error sentinels to `{}` so the attribute is always
  a dict. It's also callable lazily, so a caller needing precision can pay
  the fetch cost on demand instead of at construction.

### Caching layer

- `nexrade.utils.redis_cache.RedisCacheManager.get_instance()` is the single
  entry point for a process-wide Redis client. Keyed on the full connection
  tuple `(host, port, db, username, password)` — not just `db` — to prevent
  leaking credentials across databases.
- `NullCache()` is the in-process no-op used when `config['enable_cache']`
  is False.
- SDKs call `resolve_cache(config)` to pick a backend; the precedence is
  explicit cache → no-cache flag → default manager instance.

## Common pitfalls

- **Don't ever raise from a public SDK method.** Always return a sentinel.
  Bots use these in tight loops; a raise becomes a 30s hang or worse.
- **Don't add `api_key` to cache keys.** Anyone with `redis-cli` access
  sees them in plaintext. Use `self._user_key(suffix)`.
- **Don't skip the `delay` parameter checks in cached methods.** `delay > 0`
  means "use cache if fresh"; `delay == -1` (default) means "use the
  method's TTL from the `delays` config"; `delay == 0` means "always hit
  the live API". The three values look similar but mean different things.
- **Hyperliquid kline endpoints require integer `startTime`/`endTime` as
  integers (in ms).** Sending `None` causes a 422. The SDK wrapper has
  logic to default to `(now - limit × tf, now)` if neither is supplied.
- **Hyperliquid `recentTrades`** uses request type `recentTrades` (not
  `trades`). The WebSocket `trades` subscription is separate.
- **Aster SDK** uses 3-part authentication: user wallet + signer wallet +
  private key. The signer address goes in `signer`, the private key in
  `passphrase`.
- **Every API client uses `pyureq.Session()` for auth calls** (mirrors
  Gate.io pattern). `self.scraping` is configurable for public reads.
  For exchanges that use EIP-712 (Hyperliquid, Aster), `eth_account` is
  imported lazily inside `_sign_*` so the module imports cleanly even
  without it.

## Adding a new exchange (handoff)

Use the `/create-spot-sdk` or `/create-future-sdk` slash commands — they
scaffold the API layer, the SDK wrapper, register the aggregator entry,
and follow existing conventions for symbol normalization and error handling.

If hand-rolling:
1. `api/{exchange}/{version}/{spot|future}.py` — raw HTTP client. No
   caching, no error recovery. Expose `(self, params)` on every method.
   Include `MAINNET_URL`/`TESTNET_URL` + `testnet=False` param.
2. `sdk/{spot|future}/{exchange}.py` — inherits `Base` (or
   `BaseFuture.check_subclass(type(self), name=EXCHANGE)` for new
   futures SDKs).
3. Register in the aggregator `_REGISTRY`.
4. Implement `reformat_symbol()` to map `BTCUSDT` → exchange-native form.
5. `_default_handle_error`: extend with exchange-specific non-retryable
   error patterns. Common inherited patterns: `insufficient balance`,
   `position size`, `not found`.
6. End `__init__` with `if self.create_symbol_details: self.load_symbols()`
   — don't assign `self.symbol_details` yourself.

## Release process (from CONTRIBUTING.md)

1. Bump version in `pyproject.toml` AND `nexrade/__init__.py` (keep in sync).
2. Move `[Unreleased]` → `[X.Y.Z] - YYYY-MM-DD` in `CHANGELOG.md`.
3. `git tag -a vX.Y.Z -m "Release X.Y.Z"` then `git push origin main --tags`.
4. `python -m build` then `python -m twine upload dist/*`.

## Credentials and security

Real exchange credentials belong in `~/.bashrc` or in a file outside the
repo. The `examples/env.py` template ships with empty strings only — the
pre-commit hook (`.git/hooks/pre-commit`, check #7 via
`nexrade/utils/check_env_leaks.py`) blocks any commit where `API_KEY` /
`API_SECRET` / `PASSPHRASE` hold non-empty values. The hook is local only
(`.git/hooks/` is not tracked), so it must be re-installed per clone.
