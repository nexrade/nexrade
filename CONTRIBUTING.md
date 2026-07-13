# Contributing to nexrade

Thanks for your interest in contributing! nexrade is a production-grade multi-exchange crypto trading SDK, and contributions — bug reports, fixes, new exchange integrations, and documentation — are welcome.

## Code of conduct

This project follows the standard open-source etiquette: be respectful, assume good faith, focus on the technical merit. Issues and PRs are evaluated on code quality, test coverage, and alignment with the project's design principles.

## Reporting bugs

Open a [GitHub issue](https://github.com/nexrade/nexrade/issues) with:

- **nexrade version** (`python -c "import nexrade; print(nexrade.__version__)"`)
- **Python version** (`python --version`)
- **Exchange name + symbol** (e.g. `gate.io` `BTC_USDT`)
- **Minimal reproducer** — a small script that demonstrates the bug. Without this, the report is hard to action.
- **Observed vs expected behavior**

For security vulnerabilities, please **do not** open a public issue. Email `contact@nexrade.com` instead.

## Development setup

```bash
# Clone and install in editable mode with dev dependencies
git clone https://github.com/nexrade/nexrade.git
cd nexrade
pip install -e .[dev]

# Install the pre-commit hook (required once per clone — .git/hooks is not tracked)
cp scripts/pre-commit .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit

# Verify the install
python -c "import nexrade; print(nexrade.__version__)"
```

Requirements:

- Python ≥ 3.9
- A reachable Redis instance (the default `RedisCacheManager.get_instance(0)` connects to `localhost:6379`)
- Optional: a `BOT_ACCOUNT` env var with exchange credentials for integration testing

### Pre-commit hook

The tracked hook lives at [`scripts/pre-commit`](scripts/pre-commit). Git does **not**
ship hooks with the clone, so every developer must install it once after
cloning (see the `cp` step above). The hook blocks commits that:

1. Use the vulnerable balance cache-key pattern (`f"{token}"` instead of `_user_key`)
2. Print raw signatures
3. Hardcode known empty SHA512 digests
4. Raise Redis `max_connections` to dangerous values
5. Introduce bare `except:` clauses (warning)
6. Break cache-isolation tests when SDK files change
7. Leak non-empty `API_KEY` / `API_SECRET` / `PASSPHRASE` values in any staged `env.py`

If the hook is missing, the credential-leak check will not run. Install it
before your first commit.

## Running tests

```bash
# Run the full suite (unit + integration; hits live exchange APIs)
pytest

# Run with coverage
pytest --cov=nexrade

# Skip integration tests — offline / sandboxed runners
pytest --skip-integration
```

Integration tests **run by default** — they live in [tests/](/tests/) and are
marked with `@pytest.mark.integration`. The flip from "skipped by default"
to "live by default" was made because a passing `pytest` against live
exchanges is the most useful signal a multi-exchange SDK can produce; CI
runners and developer laptops that *can't* reach the exchanges opt out with
`--skip-integration`. See [tests/conftest.py](/tests/conftest.py) for the
opt-out flag.

The script-style integration tests in [tests/](/tests/) (`test_kline_normalize_*.py`, `test_nexrade_*.py`, `test_orderbook_normalize_*.py`, `test_trades_normalize_*.py`) call `sys.exit()` at module level. Run them directly:

```bash
python tests/test_kline_normalize_spot.py
python tests/test_nexrade_spot.py
# etc.
```

## Project layout

```
nexrade/
├── __init__.py              # Public API: Spot, Futures, exchange(), future_exchange(), http()
├── sdk/
│   ├── base.py              # Base class: logging, error handling, redaction
│   ├── base_spot.py         # Base for spot SDKs (interface validator)
│   ├── base_future.py       # Base for futures SDKs (interface validator)
│   ├── spot/
│   │   ├── nexrade.py       # Spot aggregator (multi-exchange orchestrator)
│   │   ├── binance.py       # BinanceSpotSdk
│   │   └── ...              # 27 exchange SDKs + 2 data providers
│   └── future/
│       ├── nexrade.py       # Futures aggregator
│       └── ...              # 14 futures SDKs
├── api/                     # Thin HTTP wrappers per exchange (no caching)
│   └── {exchange}/{version}/spot.py|future.py
├── utils/
│   ├── redis_cache.py       # RedisCacheManager + RedisCache
│   ├── req.py               # nexrade_req.Client factory
│   └── common.py            # Shared numeric helpers
└── indicators/              # 40+ technical indicators (no exchange coupling)
```

## Adding a new exchange

Use the `/create-spot-sdk` or `/create-future-sdk` slash commands — they scaffold both the API layer (`api/{exchange}/`) and the SDK wrapper (`sdk/spot/{exchange}.py`), register the exchange in the aggregator `_REGISTRY`, and follow the existing conventions for symbol normalization, error handling, and caching.

If you'd rather do it by hand, follow the pattern of an existing similar exchange (e.g. `mexc.py` is a good simple template):

1. **API layer** (`api/{exchange}/{version}/spot.py`): raw HTTP client. HMAC signing, query-param construction, timeouts. No caching or error recovery — that's the SDK's job.
2. **SDK wrapper** (`sdk/spot/{exchange}.py`): inherits `Base`, defines `_delays`, implements the standard interface (see below). Use the cache + `is_show_error` machinery from [nexrade/sdk/base.py](/nexrade/sdk/base.py).
3. **Register** in [nexrade/sdk/spot/nexrade.py:14-44](/nexrade/sdk/spot/nexrade.py) `_REGISTRY` dict: `'myexchange': ('nexrade.sdk.spot.myexchange', 'MyExchangeSpotSdk')`.
4. **Symbol normalization**: implement `reformat_symbol()` to convert unified `BTCUSDT` → exchange-native form (e.g. `BTC_USDT` for Gate, `BTC-USD` for Kraken, etc.).
5. **`_default_handle_error`**: extend with exchange-specific error-string patterns (e.g. MEXC's "order quantity exceeds upper bound"). Skip-message patterns (`insufficient balance`, `min notional`) are inherited from `Base`.

### Required spot SDK interface

Every spot SDK must implement:

- **Market data:** `get_price`, `get_bid_ask`, `get_orderbook`, `get_orderbook_normalize`, `get_precision`, `get_tickers`, `get_klines`, `get_kline_normalize`, `get_market_trades`, `get_market_trades_normalize`, `get_symbol_details`
- **Account:** `get_balance`, `get_account_wallet`, `total_assets`
- **Orders:** `place_order`, `cancel_order`, `cancel_orders`, `get_order`, `get_open_orders`, `get_history_orders`, `get_my_trades`, `batch_place_orders`
- **Utilities:** `create_client_oid`, `is_success`

Extended (subset-of-exchanges) methods: `open_buy`, `open_sell`, `open_buy_skip_existing`, `open_sell_skip_existing`, `cancel_side_orders`, `get_currencies`, `get_all_orders`.

`BaseSpot` in [nexrade/sdk/base_spot.py](/nexrade/sdk/base_spot.py) declares this interface as `REQUIRED_METHODS`; new SDKs should inherit `BaseSpot` rather than `Base` directly so the validator runs in `__init__`.

## Coding conventions

- **Never raise exceptions from public SDK methods** — return sentinel values (`0`, `(0, 0)`, `[]`, `self.error_message`) and route errors through `handle_error`.
- **Always pass symbols in unified `BTCUSDT` format** — let `reformat_symbol()` convert per exchange.
- **Always redact sensitive values in error/log paths** — use `Base.redact_sensitive(local_vars)` rather than dumping `params` raw. Defense in depth: the redaction runs even when `is_show_error=True`.
- **Use type hints** on public method signatures. `from __future__ import annotations` is fine.
- **Run `pytest` before submitting a PR.** Pass `--skip-integration` if your environment can't reach the exchanges; for offline-only changes, that's the right thing to do.

## Submitting a PR

1. **Branch from `main`**: `git checkout -b feat/my-exchange` or `fix/cache-key-bug`.
2. **Keep changes focused**: one logical change per PR. Refactors in a separate PR from feature work.
3. **Add a test** if you're fixing a bug or adding a method.
4. **Update CHANGELOG.md** under `[Unreleased]` with a one-line summary.
5. **Reference any related issue** in the PR description (`Fixes #42`).
6. **Make sure CI passes** — the same `pytest` command runs in CI.

PRs are squash-merged; the PR title becomes the commit message.

## Release process

1. Bump version in [pyproject.toml](/pyproject.toml) and [nexrade/__init__.py](/nexrade/__init__.py) (keep them in sync).
2. Move `[Unreleased]` → `[X.Y.Z] - YYYY-MM-DD` in [CHANGELOG.md](/CHANGELOG.md).
3. Tag: `git tag -a vX.Y.Z -m "Release X.Y.Z"`.
4. Push: `git push origin main --tags`.
5. Build: `python -m build`.
6. Publish: `python -m twine upload dist/*`.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
