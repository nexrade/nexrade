# Changelog

All notable changes to **nexrade** are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.2] — 2026-12-31

### Added

- **BTSE Spot and Futures.** Use `nexrade.exchange("btse")` for spot and `nexrade.future_exchange("btse")` for futures. `BTCUSDT` maps to `BTC-USDT` on spot and `BTC-PERP` on futures. Futures quantities are contract counts. Public endpoints were verified live; authenticated operations were tested with mocks. See [BTSE Spot](README.md#btse-spot) for trading limitations.
- **Bulk futures funding.** On supported venues, `get_tickers_normalize()` includes funding rates, next settlement times and mark prices when available, without making a request per symbol. Tickers remain available if supplementary funding data cannot be retrieved.

### Fixed

- Normalized Hyperliquid and Trade.xyz ticker symbols to USD pairs and WhiteBIT futures symbols to USDT pairs. Toobit skips malformed swap tickers without stripping `SWAP` from asset names.
- Corrected Bitunix and Kraken funding rates and Phemex ticker timestamps. WEEX clears invalid bid and ask prices without dropping funding data.

## [0.4.1] — 2026-12-29

### Fixed

- **Futures funding settlements.** `get_funding_rate_normalize()` now reports the upcoming settlement in Unix milliseconds, or `0` when no reliable future timestamp is available. KuCoin and ApeX no longer report the previous settlement, and OKX no longer skips ahead one cycle. HTX uses the same mapping for single and bulk funding reads. Several venues now use current market data instead of settled history, including Bybit, Gate and WhiteBIT. See [Funding rates](docs/future.md#funding-rates).
- **Targeted spot cancellations.** Bitunix, Coinbase, KuCoin, LBank, MEXC, ProBit and Upbit validate cancellation targets before sending requests so invalid IDs cannot broaden the cancellation scope.
- **Aden and GatePerpDEX order handling.** Order retries are bounded, replacements account for partial fills, and amendments require a confirmed order side.

### Added

- `get_funding_rate_normalize()` on Extended, Poloniex and Hotcoin futures.
- `nexrade.GeckoTerminal` for on-chain token prices, pool discovery, candles and trades.

## [0.4.0] — 2026-12-20

### Changed

- **`open_buy_skip_existing` / `open_sell_skip_existing` behave the same on every spot SDK.** Three differences between venues were removed. First, Binance, Coinbase and Bithumb compared a caller-supplied price against resting orders *before* rounding it to the venue's precision, so a price such as `44000.123456` with two decimals never matched the resting order at `44000.12` and the method cancelled and re-placed on every call; they now round first, like the other venues. Second, Aster, Backpack, Bitfinex, LBank and CoinW passed the order price as the skip price to `cancel_side_orders`, which kept one order resting at that price; they now pass `0`, like the other venues, so the cancel step clears every order on the side before the new one is placed. **Behaviour change on those five:** when two or more orders rest at your price, they are now cancelled and replaced rather than kept. Third, Backpack and Bitfinex made a single attempt and returned `error_message` on a transient failure; they now retry, like the other venues.

- **Extended futures: an unauthorised call now returns the skip sentinel, and a failed position read raises.** A bad API key is permanent, so every dict-returning method skips (never sleeps and retries a dead credential); `get_balance` keeps its numeric `(0, 0)` sentinel. `my_position_normalize` raises when the position read *fails*, because `Futures.all_positions_normalize()` drops a venue whose method raises but would otherwise store the error in place of the position list — and an error dict or an empty list must never read as "no positions". A *successful* read with no positions still returns `[]`, so a flat account does not make the venue disappear.

## [0.3.9] — 2026-12-18

### Changed

- **Bithumb spot moved to Bithumb's v2 Open API.** A new client, `nexrade/api/bithumb/v2/spot.py` (`BithumbSpotApiV2`), replaces the legacy `Api-Key`/`Api-Sign`/`Api-Nonce` scheme with the JWT scheme Bithumb's v2 API requires (the same one Upbit uses): a `Bearer` token whose payload carries `access_key`, a `nonce`, a millisecond `timestamp` and, for requests with parameters, a `query_hash` — the SHA-512 digest of the raw `key=value&…` string — plus `query_hash_alg`. The legacy v1 client stays importable but is no longer used by the SDK. Symbols are now addressed as v2 market codes (`BTCKRW` → `KRW-BTC`), and every SDK method reads the v2 response shapes, where a failure is an `error` object rather than a `status` code. What this gains: **`client_oid` now works on Bithumb** — v2 order placement accepts `client_order_id`, so `place_order(..., client_oid=...)` and the `*_skip_existing` helpers send one, which the v1 API had no way to do. Candles come from Bithumb's real candle endpoints (`/v1/candles/minutes/<n>`, `/days`, `/weeks`, `/months`) instead of being rebuilt from the trade feed. `get_precision` reads each market's real order limits from the authenticated order-chance endpoint (price step and minimum order value) instead of guessing them from ticker strings. Open orders use the v2 pending-orders endpoint (already open-only), order history the finished-orders endpoint, and batch orders `/v2/orders/batch`. Two venue limits found while verifying against the live API are handled: `markets` on the ticker endpoint is one comma-joined value capped at 200 markets per request (the ~490-market KRW board is fetched in chunks), and the day/week/month candle routes take no size suffix. The public surface — bid/ask, price, order book, recent trades, the full ticker board and candles for every timeframe — was verified against the live API. The authenticated surface (signing, balances, orders) is verified against faked responses only, as it needs an API key.

- **`cancel_side_orders` has one signature on every spot SDK: `(symbol, side, skip_price, skip_text_id, all_orders)`.** Binance, BingX, Bithumb and Coinbase previously took an extra `orders_id` parameter in third position; it was never passed a non-empty value anywhere in the repo and is removed — these four now derive the orders to cancel from the open-order list exactly like the other 32 venues. **This is a breaking change for callers of those four venues:** the `orders_id` argument and keyword are gone, so calls written for the six-parameter form must drop it. Separately, the open-order list parameter is now spelled `all_orders` everywhere: eight SDKs (backpack, bitfinex, bitget, bybit, coinex, cryptocom, bitmart, bingx) spelled it `all_order` or `open_orders`, so the keyword `all_orders=` now works on all 36.

- **LBank's `open_buy_skip_existing` / `open_sell_skip_existing` now use the shared parameter order.** LBank had `(symbol, qty, price_precision, skip_text_id="", bid_price=0)` — the fourth positional argument was `skip_text_id`, not the price, so a call written for the shared form put the price in the wrong slot. It is now `(symbol, qty, price_precision, price, client_oid=None, skip_text_id=None)` like every other spot SDK, and forwards `client_oid`. **Breaking for LBank callers using the old positional order.**

- **Coinbase's four order helpers no longer crash on a missing import.** `open_buy`, `open_sell`, `open_buy_skip_existing` and `open_sell_skip_existing` imported `common` from a `utils` module that does not exist, so every call raised an error before placing anything; they now use the `common` already imported at the top of the file.

- **Bithumb's missing order-list API method was added.** The SDK called `session_auth.get_order_detail(...)` in four places, but the v1 API client had no such method, so the call raised an error on every attempt; the v1 client now provides it (`POST /info/orders`) for anyone still using v1 directly.

### Fixed

- **The `*_skip_existing` helpers pass their arguments to `cancel_side_orders` in the right positions on Coinbase.** The call was written for a five-parameter method while Coinbase's took six, so the text filter landed in the price-skip slot and the order list in the filter slot. Fixed as part of the signature unification above.

- **`docs/spot.md` and `docs/future.md` signature corrections found while auditing the docs against the SDKs** (eleven in total, including `place_order`'s `force` parameter on futures, `cancel_side_orders`' empty-list semantics, the venues that expose `get_balance`, and the `candidates` argument on the spot cross-exchange helpers).

## [0.3.8] — 2026-12-08

### Changed

- **Three parameter names now match the documented surface on the SDKs that spelled them differently. Positional callers are unaffected; keyword callers must switch names — none existed in the repo, its examples or its tests.** Bybit futures `get_klines(symbol, timeframe='1m', start=None, end=None, limit=1000)`: the parameter was `interval`, making Bybit the only one of fourteen futures SDKs not to use `timeframe` (the wire request still carries the venue's `interval` key). Bybit and MEXC futures `cancel_side_orders(symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={})`: the two spelled their fourth and fifth parameters `ordersID`/`skipPrice` where every other futures SDK uses the snake_case names. Spot `open_buy(symbol, qty, price_precision, bid_price=0)` on Ascendex, Backpack, Bitfinex, Bitget, Gate and Phemex: those six spelled the third parameter `pricePrecision` while the other spot SDKs and the docs use `price_precision` (their `open_sell` already did). Each rename touches only the Python parameter and its uses inside the method; the `'pricePrecision'` key in each venue's `get_precision` record is unchanged.

### Added

- **`docs/websocket.md` — a guide to streaming with nexrade, written around the two cache utilities (`examples/utilities/cache_bybit_ws.py`, `cache_binance_ws.py`).** It documents `WebSocketStream` (constructor parameters, lifecycle, exactly-one-of `subscribe`/`subscribe_factory`, verified TLS, frames paced 100 ms after every reconnect), the reference pattern of streaming live tickers into the `BEST_PRICE` Redis rows that `get_bid_ask` already reads, the message-hygiene rules the utilities follow, the Bybit-versus-Binance subscribe-frame differences (including why Binance frames are built inline with a per-frame `id`), `build_subscribe_frames` chunking, a stream-URL reference and the steps for adding another venue. The WebSocket recipe that lived in `docs/spot.md` moved there; the spot doc now links to it.

- **README gained a "Production pattern: cache loop + trading loop" section** — the two-process split for trading every pair on a venue (1,000+ symbols). One always-on process owns public data (WebSocket, or `nexrade_req`-routed public HTTP) and writes prices, tickers, balances, open orders, trade history and derived values to Redis; the trading process reads Redis for every input and spends its authenticated request budget only on `place_order`/`cancel_order`. The section includes the `delay` freshness control (`-1` the method default, `0` always live, `N` seconds).

- **The README badge block was rebuilt**: a CI badge for the release workflow plus dynamic PyPI version, Python-versions and download badges replace the hardcoded `pypi-0.1.6` badge; the License and CHANGELOG badges stay.

- **Kalshi Perps and Ondo Perps moved to the DEX table** of the README capability matrix.

- **A PyPI release workflow (`.github/workflows/release.yml`).** A pushed `vX.Y.Z` tag runs a read-only build job — the tag must agree with the versions in `pyproject.toml` and `nexrade/__init__.py`, then `python -m build`, `twine check` and an installed-wheel smoke import run from outside the checkout — and a separate `pypi`-environment job publishes the artifacts through PyPI trusted publishing (OIDC; no token in repository secrets). Tags cut before the workflow existed trigger nothing.

### Fixed

- **Eleven signature and claim corrections across `docs/future.md` and `docs/spot.md`, found by auditing both documents against the SDKs.** In `docs/future.md`: `place_order`'s sixth parameter is `force` on all 32 futures SDKs, not `time_in_force`; `loop_cancel` takes `orderid`; the `cancel_side_orders` row carries the real signature and its empty-list semantics (an empty `orders_id`/`all_order` acts on every pending order on the symbol); `my_position` takes no symbol and returns the account's raw positions; `get_balance` is exposed by eleven futures SDKs (aden, apex, blofin, coinw, extended, gateperpdex, hotcoin, kalshi, lighter, ondoperps, polymarket) although the five reference venues do not; the futures `get_precision` keys are venue-specific (`minTradeUSDT`, `minQty`/`maxQty`, `qtyStep`, `sizeMultiplier`, `tickSize` on Bybit) rather than "the same shape as spot"; and `Futures.all_positions_normalize(candidates=None)` joined the cross-exchange helper table. In `docs/spot.md`: `get_precision`'s quantity key is `mintradingQty` on 31 venues (`maxtradingQty` is an extra key on three), the `*_skip_existing` note names the four venues that take `orders_id` instead of `client_oid`/`skip_text_id`, and the cross-exchange helpers document `candidates=[...]`.

## [0.3.7] — 2026-12-04

### Changed

- **Every futures SDK's `my_position_normalize()` now reports the same canonical symbol form as that venue's other normalized surfaces.** Five SDKs emitted the venue's native spelling because they had no inverse-symbol step before the shared `clean_symbol` pass: WhiteBit `BTC_PERP` → `BTCPERP`, KuCoin `XBTUSDTM`, Crypto.com `BTCUSD-PERP` → `BTCUSDPERP`, GRVT `BTC_USDT_Perp` → `BTCUSDTPERP`, and Toobit `BTC-SWAP-USDT` → `BTCSWAPUSDT`. A position row's `symbol` is now `BTCUSDT` on all five, matching the keys `get_precision` and the ticker board already use, so cross-exchange reconciliation by `symbol` is exact. `normalize_position_record` gained an opt-in `symbol_fn` hook applied to the native symbol after `symbol_prefix` stripping and before `clean_symbol` (errors and empty returns fall back to the raw symbol); each affected SDK passes its own inverse. Hyperliquid/Trade.xyz (bare base, e.g. `BTC`) and Polymarket (USD quote) keep their own internally consistent forms.

- **Kraken's `get_precision` now describes contract sizing instead of approximating it in base coins.** Kraken's order wire size is a contract count, and `contractValueTradePrecision` is the decimal count of that count: the smallest step is `10^-cvtp` contracts (cvtp=4 → 0.0001 contracts, cvtp=0 → 1 contract), and the minimum in base units is `contractSize × 10^-cvtp`. The old record derived `min_qty = 10 ** abs(cvtp)` — 10,000 XBT at cvtp 4 — and never exposed `contractSize`, so any contract-sized consumer read the wrong unit by four orders of magnitude. The record now carries `contractSize`/`sizeMultiplier` (the declared face), `minStepQty`/`minQty`/`qtyStep` (the step in contracts), `mintradingQty` (that step in base units), `tickSize` (mirroring `minStepPrice`) and `minTradeUSDT` (the true minimum priced off the live bid — `impactMidSize` is a base-coin impact threshold, not a USDT floor). Pinned by an offline regression using a synthetic non-unit face, the only configuration where the contract-vs-base distinction is visible.

### Added

- **Poloniex, Deepcoin and OrangeX futures SDKs gained `my_position_normalize()`, closing the last three gaps in the unified position surface.** Before this the futures aggregator's `all_positions_normalize()` silently omitted them — it queries only clients that expose the method, so their positions simply never appeared. All three now emit the 12-key unified schema with canonical symbols: Poloniex runs native `BTC_USDT_PERP` through `_unified_key` (the same inverse `get_precision` uses, so position symbols and precision keys cannot drift) and derives notional as `lever * im`, since the venue publishes initial margin rather than position value; Deepcoin's new `unformat_symbol` strips the `-SWAP` contract suffix from `DOGE-USDT-SWAP` (`reformat_symbol` is not a safe inverse — fed a canonical symbol it re-appends the suffix), and `useMargin` stays out of `notional` because it is posted collateral; OrangeX is Deribit-lineage JSON-RPC (`result` envelope, `instrument_name`, `direction`), so its key lists stay wide rather than pinning one unverified spelling, with `positionSide` explicitly excluded from Deribit's `direction` so that field holds the canonical long/short leg name. Poloniex and Deepcoin map `posSide` to the canonical side rather than the order side, and margin-model variants (`cross_pm`, `isolated_pm`, `segregated_pm`, `full`, `fixed`) fold onto `cross`/`isolated`. Phemex needed no change: its native USDT-perp ids are already `BTCUSDT` and `my_position` filters `currency: USDT`, so adding a `reformat_symbol` inverse would have been dead weight — its canonical output and notional field are now pinned by a regression test instead. Eight offline end-to-end cases in `tests/test_position_normalize_future.py` cover the three normalizers' envelopes, symbol inverses, side mapping and error degradation, and the file's parametrized existence checks now run against 24 SDK classes instead of 21.

- **Every futures SDK now declares the unit of its order-size parameter: `EXCHANGE_INFO['quantity_type']` is `'unit'` (base-asset amount, e.g. `0.001 BTC`) or `'contract'` (venue contract/lot count), and `EXCHANGE_INFO['contract_size_field']` names the `symbol_details` key that holds base-asset units per contract (e.g. `'ctVal'` on OKX, `'contractSize'` on Kalshi and Kraken; `None` on unit-sized venues).** `place_order(symbol, size, ...)` means different things per venue, and the precision record cannot disambiguate it — `sizeMultiplier` is a base-unit *step* on binance/bybit/bitget/hyperliquid/…, *base units per contract* on gate/htx/kucoin/mexc/…, and a contract-count step on kalshi/hotcoin/bitmart. Nineteen venues are `'unit'`, nineteen are `'contract'`, and `tests/test_exchange_info_quantity_type.py` pins the partition and the per-venue field names offline so a venue's wire unit cannot flip silently.

- **Every SDK now exposes `Base.calculate_qty(symbol, usd, price=None)`**, a metadata-driven conversion from a USD notional to the quantity `place_order` expects on that venue. It reads `EXCHANGE_INFO['quantity_type']`/`['contract_size_field']` plus the `get_precision` record, so unit-sized venues (base coins) and contract-sized venues (face value from the declared field) both work from one call: the quantity is floored — never rounded up — so the notional cannot exceed the requested budget — and because the arithmetic is exact end to end, a budget that is a whole number of steps keeps its last step instead of losing it to a float artefact such as `3 × 1.1` = `3.3000000000000003` — and the result reports `orderQty`, `baseQty`, `notional`, `quantityType`, `qtyStep`, `contractSize` and the price/qty precisions. The step is taken from `qtyStep`/`lotSize` before `minStepQty`, because Gate, Aden, GatePerpDEX and KuCoin reuse `minStepQty` for the contract face — there the real step is one whole contract, which the helper detects. Minimum quantity and minimum notional are enforced from the venue's own record, while a USDT-named floor is only trusted as dollars when it is `>= 1` (Binance spot publishes base quantity in `mintradeAmount`, and Blofin publishes `mintradeUSDT` in base units, so contract venues gate on the contract minimum instead). Symbols, separators and native spellings are matched through `reformat_symbol`, a separator-insensitive fallback and a quote-stripped bare asset (`BTCUSDT` → `BTC`, the form Hyperliquid and builder-dex markets key precision by), precision loads lazily via `load_symbols()`, and a negative `qtyPrecision` (WeeX's "multiples of 100") is honoured. A fourth declaration, `EXCHANGE_INFO['price_per_contract']`, marks the venues whose quote is already dollars per contract (Kalshi: `6.4223` for a 0.0001 BTC contract) — there one step costs `price × step` and notional is `orderQty × price`, because multiplying by the face again would size the order 10,000x too large; `baseQty` and `contractSize` still report the underlying asset amount. Base-unit minimums published as `mintradeQty` are enforced too. A venue whose multiplier, step, contract face, unit or price cannot be determined returns `None` instead of guessing; Spot SDKs, which declare no `quantity_type`, are treated as unit-sized. The helper never places an order and never raises. Pinned by 44 offline cases in `tests/test_calculate_qty.py`. Docs in `docs/future.md` (§Order sizing with `calculate_qty`, §Unified positions).

- **Trade.xyz overrides `get_precision` with the venue's own sizing and price rules.** The inherited Hyperliquid entry exposed only `szDecimals` and the derived price step; the override adds `qtyStep`/`minQty` (10^-szDecimals base units — sizes are base-asset units, no contract multiplier), `tickSize`, the hard $10 minimum order value (`minTradeUSDT`/`mintradeUSDT`; rejections surface as skip errors) and `priceSigFigs: 5` — Hyperliquid-lineage matching rejects a price carrying more than five significant figures, so a tick-derived decimal count alone is not a sufficient rounding rule.

- **OrangeX gained `order_normalize()`,** accepting both Deribit-lineage envelope shapes: `{result: {order_id, order_state, …}}` from `get_order_state` (which `open_position_fill` reads) and the place ack `{result: {order: {…}}}` (which `close_position_fill` reads). Before this, normalizing a live order from either shape returned `None`. Pinned alongside the camelCase sibling spellings.

- **Lighter's integer-sized markets are now sizable.** `get_precision` emitted a step of `0.0` whenever `supported_size_decimals` was `0`, which made `calculate_qty` refuse every whole-unit market on the venue; the step is now one base unit, matching the encoder's `10**0` scale. Pinned by an offline regression on the existing `KIOXIA` fixture.

## [0.3.6] — 2026-11-26

### Added

- **Ondo Perps futures SDK (`ondoperps`).** `api/ondoperps/v1/future.py` + `sdk/future/ondoperps.py` (`OndoperpsFutureSdk`, registered in the futures aggregator and exposed as `nexrade.ondoperps_future`). Ondo Perps is a USD-settled centralized perps venue (crypto plus tokenized equities) with API-key HMAC auth: `ONDO-SIGN = hex(HMAC_SHA256(secret, timestamp + METHOD + path_with_query + body))`, with both the `ondoKeyId_`/`ondoApiSecret_` prefixes and the exact query string included in the signed pre-image. Native markets are `<BASE>-USD.P` (`BTC-USD.P`, `AAPL-USD.P`); the SDK maps the repo's unified `BTCUSDT`/`BTCUSD`/bare symbols onto them and emits `<BASE>USDT` normalized rows. Public data is live-verified (contracts board, depth, trades, funding, increments); only `disabled` contracts are dropped — the undocumented `isClosed` flag is TRUE on most equity perps while their book is live, so filtering it would erase most of the board. Candles are an authenticated route with nanosecond ISO timestamps, precision comes from `/v1/markets` increments and margin brackets, and the semantic error codes (`post_only_has_match`, `order_already_canceled`, `insufficient_margin`, …) route through `EXCHANGE_INFO['exceptions']`. No leverage-setting or position-history route exists; `modify_order` is emulated as get → cancel → place. 54 offline regression cases in `tests/test_ondoperps_regressions.py`.

- **Kalshi Perps futures SDK — the CFTC-regulated centralized margin venue (`kalshi`).** `api/kalshi/v2/future.py` + `sdk/future/kalshi.py` (`KalshiFutureSdk`, registered as `kalshi`; `nexrade.KalshiFuture` / `nexrade.kalshi_future` / `future_exchange('kalshi')` all resolve from the registry). Kalshi's perps product is **not a prediction-market CLOB and not a wallet DEX**: it is a margin account on a US-regulated contract market, USD-settled, one signed position count per (subaccount, market) with no position side. Credentials are a private key, not an HMAC secret — `api_key` is the `KALSHI-ACCESS-KEY` id and `secret` is the PEM (RSA-PSS-SHA256 with digest-length salt, or plain Ed25519; the signer detects which from the key itself), and `cryptography` is an optional extra (`pip install nexrade[kalshi]`) imported lazily so public-data users need nothing new.
  - **Symbols are market tickers, not pairs.** `KXBTCPERP`, `KXAAPLPERP`, `KXBRENTFUTURE`. The suffix is not derivable (oil is `FUTURE`, everything else `PERP`), so the SDK keeps a base→ticker table built from the live `/margin/markets` list and maps `BTCUSDT` / `BTCUSD` / bare `BTC` through it, falling back to `KX<base>PERP` before the table loads. Normalized rows are projected onto the unified `<BASE>USDT` form.
  - **The order book is worst-first on both sides.** `/margin/markets/{ticker}/orderbook` returns `bids` ascending and `asks` descending, i.e. the best level is the **last** element, and `depth=N` trims the far end. Every read path re-sorts (`_sort_book` → bids desc, asks asc); trusting the venue's order quotes a phantom spread.
  - **Everything is a fixed-point string** — counts 2 decimals, dollars up to 6 — and `fractional_trading_enabled` is false across the live universe, so counts are floored to whole contracts and below `minimum_quantity` means skip. Prices snap to the market's `tick_size` because an off-grid price is a 400.
  - **There is no leverage endpoint**, so `set_leverage` is declared unsupported (`skip_message`, `NotSupported`) and leverage is exposed instead: the market's `leverage_estimate` / `leverage_estimates` tiers in precision plus `get_leverage`.
  - **Candles exist only at 1m / 1h / 1d.** Every other canonical timeframe (3m/5m/15m/30m/2h/4h/6h/8h/12h/1w) is resampled locally from 1m or 1h — never invented, a 4h bar is four 1h bars — with `bucket_end = ceil(end / tf) × tf` and the emitted timestamp being the bar's open. Both kline timestamps are mandatory on the venue, so the window is derived from `limit × timeframe` when the caller omits them.
  - **Market orders are crossing limit orders**: `price` is required and there is no market TIF, so `orderType='market'` sends an IOC priced at the touch (or through it). `reduce_only` forces IOC/FOK (the venue rejects GTC reduce-only orders) and a crossing taker order drops the post-only flag rather than failing — post-only is a resting-order concept.
  - **`/margin/balance` only reports `available_balance` when asked**, at 10× the token cost (50 vs 5), so the SDK passes `compute_available_balance=true` by default (config-overridable): a balance call that silently reports zero available is worse than the rate-limit cost. `get_balance` returns `(settled_total, available_balance)` — no public method ever raises.
  - **Fills stand in for position history** (`/margin/fills` has no ticker filter, so a symbol is applied client-side), and the error taxonomy routes the documented 400 rejection codes (`invalid_order_size`, `insufficient_balance`, `post_only`, `reduce_only`, `stock_perps_application_required`, `market_version_mismatch`, …) to skip while leaving `too_many_requests` unmatched so it retries.
  - Offline regression tests in `tests/test_kalshi_regressions.py` (114 cases) pin the worst-first re-sort, the signed pre-image and path/query split, the fixed-point formatting, the nested `{"error": {...}}` envelope, the resample grid and its bar timestamps, the ticker-board active filter, the precision shape, the wire shapes of every order/cancel/amend/decrease call, and the taxonomy.

### Fixed

- **Both new futures SDKs now carry the standard convenience surface.** Ondo declared `get_bid_ask` and `get_balance` sentinels/delays but never implemented the methods — a caller got `AttributeError` instead of the promised `(0, 0)` sentinel — and had no `get_funding_rate_normalize`, `my_position_normalize`, `get_leverage` or `order_normalize`; Kalshi lacked only `order_normalize`. Ondo's `get_bid_ask` now returns the repo-wide `(bid, ask)` order from its depth feed, `get_balance` reads `walletBalance` / `availableMargin`, `get_leverage` reads the account leverage, and the funding/position projections map the venue's bare float rate and signed `netQuantity` into the unified schemas. Both `order_normalize` helpers emit `{orderId, externalId, avgPrice, status}` — Kalshi derives the status from fill/remaining counts because its `MarginOrder` has no status field. Five regression cases pin the shapes.

- **A Kalshi market outside its session no longer reaches the board.** Equity/metal/energy perps keep `status: active` when their session closes and flag the closure on `schedule.is_open`; the quote is frozen then, so `get_tickers` drops it.


## [0.3.5] — 2026-11-17

### Added

- **Polymarket Perps futures SDK — the pUSD-margined perp venue (`polymarket`).** `api/polymarket/v1/future.py` + `sdk/future/polymarket.py` (`PolymarketFutureSdk`, registered as `polymarket`; `nexrade.PolymarketFuture` / `nexrade.polymarket_future` / `future_exchange('polymarket')` all resolve from the registry). Polymarket Perps is a **separate venue from the prediction-market CLOB**: `api.perpetuals.polymarket.com`, Polygon-settled, quoted in pUSD, 90 live perpetuals (BTC/ETH/SOL, equities, indices, metals, oil) — an off-chain matching engine with on-chain settlement, not a CLOB token market.
  - **Orders address a numeric `iid`, never a symbol.** Every read and write uses `instrument_id`, so the SDK keeps an id table and resolves `BTCUSDT` / `BTCUSD` / `BTC-USD` onto the venue's `BTC-USD` form. `get_precision` keys stay in the repo's separator-free unified shape (`BTCUSD`), so precision lookups work with the same spelling callers already use everywhere else.
  - **Writes are EIP-712 signed over `keccak256(msgpack(compact_op))`.** The signed pre-image is a **compact ARRAY**, not the JSON body, and it is **MessagePack**-encoded — not JSON, not protobuf. `PolymarketFutureApi._compact_op` builds the array for all eleven operations (`createOrders` incl. the TPSL `grp` slot, `modifyOrders`, `modifyOrdersCOID`, `cancelOrders`, `cancelOrdersCOID`, `cancelAll`, `autoCancel`, `updateLeverage`, `updateLeverages`, `updateMargin`), and `sign_op` wraps the digest in the venue's `Op{data,salt,ts}` typed data over `{name:"Polymarket", version:"1", chainId:137}` with `salt` replay protection and a ms timestamp. MessagePack is an optional extra (`pip install nexrade[perps]`) imported lazily inside the hash helper, so public-data users need nothing new.
  - **Three credential layers, and the owner key never signs a trade.** Public `/v1/info/*` reads need nothing; `/v1/account/*` reads need the `polymarket-proxy` + `polymarket-secret` headers; `/v1/trade/*` needs those headers plus the proxy's signature. `register_proxy` signs a `CreateProxy` payload with the owner key once, POSTs it to `/v1/account/proxy`, and stores the returned secret; the SDK does this lazily on first authenticated call and then trades with the proxy key. A missing credential makes order methods return `skip_message`, never raise.
  - **`/v1/info/tickers` has no bid/ask and no 24h OHLCV.** Top of book lives on a *separate* bulk route (`/v1/info/bbo`, 90 instruments in one call) and the 24h open / quote volume / hourly bars come from `/v1/info/statistics` (also bulk). `get_tickers` fires all three legs through `run_parallel` and merges by `instrument_id`, deriving high/low/base-volume/change from the day's bars — the same failure-tolerant aux-leg pattern as the binance/toobit/xt bookTicker merges. Without the merge every ticker carries a zero bid, a zero ask and a **zero 24h volume**, which drops the whole venue out of any volume-based venue screen.
  - **Book depth is whitelisted** to `{10, 100, 500, 1000}` (anything else is a 400), so `limit` snaps up to the nearest allowed depth. **Kline intervals** are `1s/1m/5m/15m/30m/1h/4h/6h/12h/1d/1w` — 3m, 2h, 8h, 3d and 1M do not exist, and unsupported canonical timeframes are refused instead of shipped as a 400; `start_timestamp` is mandatory and is derived from `limit × interval` when the caller omits it.
  - **One position per instrument.** The order schema has no position side, so `supports_hedge` is false and `is_hedge_mode` is `False`; `supports_testnet` is false because the venue has no separate testnet host (the flag is a no-op rather than a wrong host).
  - `get_balance` reads `total_account_value` / `available_order_margin` out of the portfolio's margin summary, and price/quantity travel as shortest positional decimal strings (`_num_str`) so an integer price never ships as `64000.0` on an instrument with zero allowed price decimals.
  - Offline regression tests in `tests/test_polymarket_regressions.py` (88 cases) pin the registry/cache namespace, the symbol and `iid` resolution, the three-leg ticker merge and its dead-leg tolerance, the depth and interval whitelists, the kline row mapping, every compact-op form, the op hash (msgpack+keccak), the EIP-712 domain, the empty-header omission on proxy registration, the order/cancel/modify/leverage wire shapes, the client-order-id hex contract, and the error taxonomy.

### Fixed

- **`RedisCache.save_multiple_data` hung forever above ~12k items on Windows.** A single `pipeline()` with more than roughly 12k queued commands deadlocks: the client blocks writing the request while the server's reply buffer fills, and neither side ever moves (measured: 12k items → 2s, 14k items → never returns). The write is now split into bounded chunks of 1000 items (`_PIPELINE_CHUNK`, one pipeline per chunk), and a failed chunk only marks that batch as not-OK instead of aborting the rest. Regression test in `tests/test_redis_cache.py` asserts the per-pipeline batch sizes (35 items at chunk 10 → 10/10/10/5 pipelines) and that every item still round-trips.

## [0.3.4] — 2026-11-15

### Added

- **Lighter futures SDK — the zk-rollup perps DEX (`lighter`).** `api/lighter/v1/future.py` + `sdk/future/lighter.py` (`LighterFutureSdk`, registered as `lighter`; the aggregator pulls `ACCOUNT_INDEX` / `API_KEY_INDEX` for it). Lighter (`https://lighter.xyz`, REST at `mainnet.zklighter.elliot.ai/api/v1`) has **no api-key string**: the credentials are `account_index` + `api_key_index` + the L2 API **private key**, private reads ride a short-lived `Authorization` token from the venue's compiled Go signer, and every write is an L2 transaction signed by that signer and POSTed form-urlencoded to `/sendTx`. `code: 200` there means **accepted, not executed**, and the response carries no order id — the SDK generates a uint48 `client_order_index` (`ms << 4 | seq`), echoes it, and `get_order` matches either `order_index` or `client_order_index`. The signer lives in the `lighter` pip package and is imported lazily, so a public-only install works without it.
  - **The leverage scale is the margin fraction, not the leverage.** `set_leverage` signs `UpdateLeverage` with `10000/leverage` in percent units (20x → `500`). The account snapshot's per-position `initial_margin_fraction` is a plain percent (`5.00` → 20x) and `orderBookDetails.min_initial_margin_fraction` is 1e4-scaled (`500` → 20x) — three scales in one API.
  - **Nonce.** Every transaction fetches its nonce from `GET /nextNonce`; a rejected nonce (21104) is refetched and re-signed once. 21104 and 23000 are deliberately absent from the error taxonomy so they stay retryable.
  - **No tickers route, no real market orders, no position history.** The 24h stats ride `orderBookDetails` per market (`daily_*`, `open_interest`, mark/index); a "market" order is a crossing order priced 1.5% through the touch (bounded 5% off mark); `get_historical_position` returns `accountInactiveOrders`.
  - **Flat book, bare symbols, eight candles.** `orderBookOrders` lists individual orders, so `get_orderbook_normalize` aggregates `remaining_base_amount` per price into real depth rows. Symbols are the bare base (`ETH`, `KIOXIA` — some listings carry no quote suffix at all, so they resolve through an alias table instead of a blind suffix-strip). Only `1m/5m/15m/30m/1h/4h/12h/1d` exist: every other resolution comes back HTTP 200 with an **empty** candle list, which a bot reads as a quiet market rather than an unsupported interval, so `get_klines` refuses them outright.
  - **`get_bid_ask` returns `(bid, ask)`** — the repo-wide order the strategy examples unpack it in — and settlement-stage markets (`status != active`) are left out of the ticker board, matching the precision map.
  - Offline regression tests in `tests/test_lighter_regressions.py` (13 cases) pin the envelope (`code: 200` **and** `code: 0` are success), the alias table, the precision keys, the flat-book aggregation, the funding-feed filter (the venue-level `/funding-rates` also carries binance/bybit rows), the margin-fraction scale, the nonce retry, the uint48 client order index, the candle whitelist and the sentinels.

- **Trade.xyz futures SDK — Hyperliquid's HIP-3 builder dex `xyz`.** `api/tradexyz/v1/future.py` (a thin `TradexyzFutureApi(HyperliquidFutureApi)` that pins `dex="xyz"`) and `sdk/future/tradexyz.py` (`TradexyzFutureSdk`, registered as `tradexyz`). trade.xyz is a Hyperliquid *front end*: its perpetuals are builder-deployed HIP-3 markets under the perp dex `xyz` (144 markets — US equities, ETFs, FX, commodities, indices), with their own universe, their own collateral and their own clearinghouse. Everything rides Hyperliquid's own `/info` + `/exchange` API, so the wrapper subclasses `HyperliquidFutureSdk` and overrides only the dex, the coin names and the per-market margin mode; `nexrade.TradexyzFuture` / `nexrade.tradexyz_future` / `future_exchange('tradexyz')` all resolve from the registry. Two builder-dex facts are pinned by the new `tests/test_tradexyz_regressions.py` (35 cases):
  - **Asset ids are not the universe index.** Main-dex perps number `0..N`; builder dexes start at **110000** and add 10000 per position in the live `perpDexs` listing (`perpDexs[0]` is the main dex), so `xyz` → 110000 and `xyz:NVDA` → **110002**. The official `hyperliquid-python-sdk` computes it the same way; the SDK derives it from the live listing rather than hardcoding a number.
  - **Coins are prefixed on the wire.** `l2Book`/`recentTrades`/`candleSnapshot`/`allMids`/`meta`/`metaAndAssetCtxs`/`clearinghouseState`/`frontendOpenOrders` all carry `dex: "xyz"`, and the market names come back as `xyz:NVDA`; the SDK maps callers' bare `NVDA` to `xyz:NVDA` and strips the prefix in normalized tickers/positions.
  - Also: `set_leverage` defaults to the market's own margin mode (many xyz markets are `onlyIsolated`/`marginMode: "noCross"`, so a hardcoded cross update fails); `userFills` has no `dex` parameter, so `get_historical_position` filters the wallet-wide feed to this dex's coins; `supports_testnet` is false because the testnet hosts no `xyz` dex; and the error taxonomy uses Hyperliquid's own message wording (insufficient margin, tick-size divisibility, post-only, open-interest cap) → skip, not retry.

- **The shared Hyperliquid client/SDK is now dex-aware.** `HyperliquidFutureApi(..., dex="")` attaches its dex to every read that accepts one, and `HyperliquidFutureSdk` gained `exchange_name` / `DEX` / `api_class` hooks plus `_native_symbol` / `_display_symbol` / `_asset_key` / `_dex_offset`. The main-dex path is unchanged (`dex=""`, identity reformat, asset ids `0..N`, `hyperliquid-FUTURE` cache namespace).

### Fixed

- **hyperliquid futures: three defects that would have broken every builder-dex port.** `cloid` was generated as a free-form string (`LIMITBTC10…`), which Hyperliquid rejects — it must be a 128-bit hex value, now `0x` + 32 hex chars. The timeframe map advertised **`6h`, which the venue rejects with a 422**, while omitting **`8h` and `1M`** (both live-verified); the map now carries the full verified set `1m/3m/5m/15m/30m/1h/2h/4h/8h/12h/1d/3d/1w/1M`. And `place_order`/`cancel_order` string-matched "insufficient"/"not found" by hand, bypassing `EXCHANGE_INFO['exceptions']` — they now route through `log_error`, so the taxonomy is the single source of truth and `last_error_class` is populated.

- **Extended `get_tickers` quoted delisted markets.** `/info/markets` carries a per-market `status` (`ACTIVE` / `DELISTED` / `PRELISTED` / `REDUCE_ONLY`) plus `active` and `visibleOnUi`, and the ticker board projected **every** perpetual regardless — 416 records where only 339 are live, 48 of them still carrying a non-zero bid. A delisted market's `marketStats` are frozen, so `STORJ-USD` was quoted at `0.0436161` while STORJ traded at `0.0164` everywhere else: a ~165% "spread" that could never be traded, and a symbol the venue's own UI does not list. `get_tickers` now keeps only `status == ACTIVE` (case-insensitively) and not `active: false`, the same contract `get_precision` already enforced. A record with no `status` field is still projected, so an older feed shape degrades to the previous behaviour instead of emptying the board. Regression test in `tests/test_extended_regressions.py` (DELISTED / PRELISTED / REDUCE_ONLY / inactive / spot records dropped, status-less record kept).

- **crypto.com futures tickers: the board was returning spot instruments and symbols that could not be matched against the unified form.** `/v1/public/get-tickers` is a *shared* public feed — it carries spot instruments (`ACH_USD`) and dated futures (`BTCUSD-270326`) next to the `-PERP` swaps, and the normalizer passed all of them through: 554 of the 969 records were not perps, and the spot `BTC_USDT` record collided with the perp key. Worse, perp symbols came out in the native shape (`ACHUSDPERP`), which neither matches every other venue's `ACHUSDT` nor the SDK's own `get_precision` keys. `get_tickers_normalize` now keeps only `-PERP` instruments and canonicalizes them via the new `_perp_symbol` (`ACHUSD-PERP` → `ACHUSDT`, taking the unified USDT form for USD-quoted perps). Result: 415 clean perps, no duplicate keys, ticker symbols matching the precision keys. Regression test extended in `tests/test_book_ticker_regressions.py` (spot record dropped, USD perp mapped, `vv` volume preserved).

- **okx futures `quoteVolume` reported CONTRACT counts instead of turnover.** OKX's SWAP ticker has two volumes: `vol24h` (contracts) and `volCcy24h` (the same volume in base-currency units, i.e. contracts × ctVal). The normalizer mapped `vol24h` into `quoteVolume`, so OURAUSDT read **1,028** where the venue shows **50.1K USDT**. `get_tickers_normalize` now computes `quoteVolume = volCcy24h × lastPrice` (verified live: 1,031 contracts → 50,105 USDT).

- **Deepcoin `get_funding_rate_normalize` falls back to the settled-rate history when the current-rate route is down.** The venue's funding backend has outage windows (2026-11-13: `trade/fund-rate/current-funding-rate` answered **502 after a ~10s upstream hang on every symbol** — bots saw a client-side `ReadTimeout (read timeout=10)` racing the venue's own 10s nginx timeout — and the alternate `trade/funding-rate` path returned code 50 with the backend timeout leaked in `msg`: `Get http://10.100.35.180:8100/funding/cfg: context deadline exceeded`). `trade/fund-rate/history` is served independently of that backend and stayed up through the outage (latest row = the last settled rate, at most one 8h period old by design; rows are latest-first with dash-less instrument ids, e.g. `SOPHUSDT`). On current-rate failure — exception, non-zero code, or an OK envelope with empty `current_fund_rates` — normalize now returns `{'funding_rate': <last settled>, 'next_funding_time': 0, 'mark_price': 0.0}` and only yields the error sentinel when history is down/empty too. Every bot consumer of `get_funding_rate_normalize` (funding-rate bots, grid bots) reads it, so deepcoin funding legs keep working through these outages; the raw `get_funding_rate` stays a sentinel-only pass-through. Offline regression tests in `tests/test_deepcoin_regressions.py` (6 cases: timeout fallback, degraded-envelope fallback, empty-`current_fund_rates` fallback, happy path never hits history, both-down sentinel, raw-method sentinel).

## [0.3.3] — 2026-11-10

### Added

- **Deepcoin SDKs — spot and USDT-M futures, a new CEX venue.** `api/deepcoin/v1/{spot,future}.py` (raw HTTP, OKX-style envelope, `(self, params)` everywhere) and `sdk/{spot,future}/deepcoin.py` (`DeepcoinSpotSdk` / `DeepcoinFutureSdk`, both `check_subclass`-validated, `create_symbol_details`-lazy). Both registered in their aggregator registries. Venue quirks carried in-code: OKX-style error envelope where the real code lives **per-item inside `data`** (`sCode`/`sMsg`, exact-match codes — `24` order-not-found, `31`/`36`/`100010` insufficient funds, `44`/`194`/`195` size/price violations, plus text fallbacks), a bar whitelist with **no 3m/2h/6h/8h** (the venue rejects them with a code-51 range error; lowercase minutes, uppercase H/D/W/M/Y), PascalCase keys on the cancel-all margin-mode body where everything else is camelCase, and USDT-linear products under group `SwapU`.

- **`Futures` aggregator gains `skip_exchanges` — same contract the Spot aggregator already has.** `exchanges='all'` now trims `_DEFAULT_SKIP_EXCHANGES = {'bitmart', 'coinex'}` (BitMart's `api-cloud-v2.bitmart.com` does not resolve from some networks; CoinEx's futures board returns nothing usable), while **a named exchange is never silently dropped**: `Futures({'exchanges': ['coinex']})` still loads coinex. An explicitly supplied `skip_exchanges` (or `skip_exchange` alias) is the caller's own instruction and always applies — including to named exchanges — and replaces the default set for `'all'`; presence of the key is what counts, so `skip_exchanges=None` means "skip nothing". Registered venue: `deepcoin`. Regression tests in `tests/test_nexrade_future.py` cover the default skip, the named-override, and the explicit-list-wins behaviour.

- **`nexrade.utils.parallel.run_parallel()` — a shared module-level thread pool for two-request merges inside one SDK method.** A 24h ticker feed and its companion bulk feed fire concurrently, so latency is the slower leg, not the sum. One lazily-created pool per process (per-call pools pay thread startup on every request); the auxiliary leg wraps its own `try/except` so a dead companion feed cannot blank the primary board, and nesting `run_parallel` inside pool tasks is forbidden (documented deadlock hazard). Used by the book-merging SDKs below.

### Fixed

- **Seven futures venues returned boards with `bidPrice`/`askPrice` pinned to 0 — every cross-venue top-of-book consumer was silently starved.** Per venue the root cause differed, and each fix is offline-regression-tested in `tests/test_book_ticker_regressions.py`:
  - **gate** — the feed *does* carry a book, under gate's own names (`highest_bid`/`lowest_ask`, plus `high_24h`/`low_24h`); the normalize call just never overrode the key candidates, so every field defaulted to 0.
  - **htx** — the batch feed carries the top of book as `[price, size]` **lists** (`bid: [38.03, 2]`), which the normalizer coerced to 0; flattened to the price element pre-normalize. Also: the docstring's "amount = quote volume" was wrong — live `amount` is base units, `trade_turnover` is the quote turnover, and the quote-volume key list now probes `trade_turnover` first.
  - **binance / toobit / weex** — the 24hr feed carries no book at all (venue limitation); `get_tickers_normalize` now merges the venue's separate symbol-less bulk `bookTicker` endpoint via `run_parallel` (one extra request; a book failure degrades to bid/ask 0 with the board intact).
  - **aster** — same Binance-compatible bulk form (`/fapi/v3/ticker/bookTicker`, symbol-less = whole board); the v3 API client gains `get_book_ticker` and the SDK merges it.
  - **xt** — the bulk book lives on `/future/market/v1/public/q/ticker/books` — **plural**; the singular `ticker/book` requires a symbol, which is why the original audit concluded xt had no bulk feed. 749/800 contracts get real bid/ask. The bulk feed still lists delisted contracts whose books stopped moving months ago, so **only books with a timestamp within 10 minutes are merged** — dead symbols keep 0 rather than phantom spreads.
  - **kucoin** — different failure: `allTickers` is a level-1 snapshot (real best bid/ask, but **no 24h volume or change fields**, so quoteVolume = 0 starved the liquidity filter). The bulk `/api/v1/contracts/active` feed (`volumeOf24h` base, `turnoverOf24h` quote) is merged in, and `allTickers`' **nanosecond** timestamps are converted (>1e17 → ÷1e6).
  - **phemex** — `volumeRq`/`turnoverRv` were **swapped**: the venue's suffixes lie — `volumeRq` is base coins and `turnoverRv` is quote USDT (`volumeRq × last == turnoverRv` across symbols), so BTC showed quoteVolume ≈ 606 instead of ≈ 47.4M. Timestamps are nanoseconds too; both fixed.
  - **cryptocom** — the `c` field is a 24h change **fraction** (0.0065 = +0.65%), pre-scaled by 100 so the unified `priceChangePercent` is in percent units; the feed genuinely has no open field, so `openPrice`/`priceChange` legitimately stay 0. The docstring said "percentage"; fixed.

- **grvt futures: the bulk ticker is gone and the book depth is now a whitelist.** `POST /full/v1/ticker` with an empty body used to serve the whole board; it now answers `{'code': 1004, 'status': 404}` and the docs list `instrument` as required. Per-instrument fan-out was tried and rejected (blocked for minutes at ~184 instruments), so `get_tickers`/`get_tickers_normalize` are declared `unsupported_methods` (the orangex pattern) — call them and you get the skip sentinel with `last_error_class = NotSupported`; per-symbol `get_price`/`get_bid_ask` remain. Separately, `/full/v1/book` now accepts only depth ∈ {10, 50, 100, 500} (verified live: any other value, including 1/2/5/20/150 which used to work, answers 3031 "Depth is invalid"); requests snap up to the nearest accepted level, and `get_price`/`get_bid_ask` request depth 10 — the shallowest accepted — reading only the first level.

- **bitrue futures: the hundreds-of-requests ticker fan-out is retired.** There is no bulk route (`/fapi/v1/ticker` needs a `contractName`), and the ~713-request thread-pool fan-out tripped Bitrue's CDN into transient `{'msg': 'failed'}` / 403 responses. `get_tickers`/`get_tickers_normalize` are declared `unsupported_methods` instead of silently degrading; per-symbol reads are untouched.

- **`pandas` dropped from the dependency set.** Nothing in the package imports it at module level or at runtime — the only remaining `import pandas` statements (22 files) all sit inside `if __name__ == "__main__":` legacy script blocks that never execute on import, and the test suite never touches it. Removed from `pyproject.toml` `dependencies`, `requirements.txt`, and the README's dependency table (the `numpy` entry now notes it serves the indicators package, which imports it at module level in `bb.py`/`rsi.py`).

## [0.3.2] — 2026-10-22

### Fixed

- **BingX error taxonomy: the futures `exceptions` dict went from 10 keys to 104, and the spot dict from 45 to 40 (correctly re-scoped).** Both SDKs' skip-vs-retry policy was cross-checked against three sources — the official docs-v3 error reference, the `bingx` exception map, and each SDK's own pre-migration `_default_handle_error` vocabulary — and reconciled with the rule "keep what the old handler had, add what is missing, remove nothing".

  The official reference is not one table. The docs-v3 SPA renders **five per-product tables** (`cat-http`, `cat-gateway`, `cat-futures`, `cat-spot`, `cat-account`, each duplicated zh-TW + en) inside its `app.js` bundle, and **they disagree on two codes**:
  - `100404` is "the order does not exist" in the **spot** table but "the requested API path does not exist" in the **gateway** table;
  - `100421` is a clock-skew error in the **gateway** table but "this pair is currently restricted from API trading" in the **spot** table.

  Futures follows the gateway reading of both; spot follows the spot reading. A single merged table — which is what a naive extraction of the bundle produces — maps both SDKs wrongly. Futures now covers 74 of its 90 official codes and spot 21 of its 27; the 16 futures codes and 6 spot codes left out are exactly the ones the venue documents as retryable ("retry later", rate limits, server busy, funding-fee settlement in progress, non-trading hours) — they stay out of the dict so the generic handler sleeps and retries instead of skipping. The legacy v2 `800xx` codes and  `100503 SERVER_BUSY` remain out for the same reason.

  The 10 pre-migration text keys survive verbatim in futures (`balance`, `insufficient`, `leverage`, `min `, `minimum`, `no position`, `not found`, `order does not exist`, `position`, `zero`) and the 3 in spot (`INSUFFICIENT_BALANCE`, `INVALID_PARAMETER`, `Order does not exist`), but they now sit **last**: the matcher returns the first key that matches, and spot's `'Order does not exist'` is a substring of several messages — left at the top of the dict it swallowed every numeric code below it.  two transfer-family text keys (`illegal transferType`, `Insufficient assets`) are added to futures; `'Insufficient assets'` is ordered ahead of the broad `'insufficient'` for the same reason.

  Three other SDKs shipped the same class of gap in the taxonomy migration — a bespoke handler's **numeric code set** (`NON_RETRYABLE_CODES`, `_NON_RETRYABLE_CODES`, `_SKIP_ERROR_CODES`) cannot be expressed as one dict key, so every member needs its own entry or the policy is silently lost: **Extended** (60 codes), **Bitunix** (27 of 32), and **Aster spot** (`-5050` plus 9 text fallbacks) are all restored. 53 offline regression cases in `tests/test_bingx_exceptions.py`.

- **Every API client now signs over a `pyureq.Session()` — 30 clients were signing over the wrong transport.** CLAUDE.md's contract ("Every API client uses `pyureq.Session()` for auth calls (mirrors Gate.io pattern). `self.scraping` is configurable for public reads") was enforced only in the Gate.io client. Everywhere else the signed path rode `self.scraping` (the *public* transport, which callers are explicitly allowed to swap for a scraper/proxy) or bare `requests.*` — so an authenticated call inherited a config the public-read path was never meant to carry, and the venue's signing layer was one transport swap away from breaking. The two clients named in the report (HTX V5 futures, BingX v2 futures) are fixed along with 28 others: Backpack, Binance v3 futures, Bitget (spot + futures), Bithumb, Bitmart (spot + v2 futures), Bitunix spot, Bybit v5 futures, CoinEx v2 futures, CoinMarketCap, CoinPaprika, CoinUp, DexScreener, DIA, Gate MCP agent, GeckoTerminal, GoPAX, HashKey, Kraken (spot + v3 futures), KuCoin v2 futures, LBank, MEXC (v2 + v3 spot), Phemex v1 futures, Probit, Upbit, WhiteBit v4 futures. KuCoin futures previously used a `requests.Session()` (or `None`, with a silent fallback to bare `requests`); it now uses `pyureq.Session()` like everything else.

  Moving a signed call between transports is only safe if the bytes on the wire stay identical to the bytes that were signed, and `pyureq` and `requests` do not encode alike:

  - **`json=` is not interchangeable.** `requests` emits `{"a": 1}`; `pyureq` emits compact `{"a":1}`. Kraken spot signs `json.dumps(params)` — with spaces — so its JSON branch now sends the signed string verbatim via `data=` instead of `json=`.
  - **`params=` cannot take a pre-encoded string.** `pyureq` unpacks a string character by character (`ValueError: not enough values to unpack`). Upbit's canonical query (a `urlencode(sorted(...))` string it hashes server-side) is now appended to the URL by hand.
  - **A query-space is `+` under `requests` and `%20` under `pyureq`.** Harmless where the signature is computed over the *decoded* value, fatal where it is computed over the *raw query string* — so every query-signed venue (BingX, Bybit, CoinEx, Bitmart, Bitget, Kraken futures, KuCoin) now hand-builds the URL from the exact string that was signed, and no transport re-encodes it.
  - **`data=<str>` goes out byte-for-byte**, so every body-signed venue (Bithumb, Bitmart POST, Bybit POST, CoinEx POST, KuCoin POST, Phemex POST, WhiteBit) sends the signed bytes rather than re-serializing the dict.

  Public reads keep riding `self.scraping` unchanged. 16 offline regression cases in `tests/test_pyureq_transport.py` pin the contract: an AST sweep asserting every `*Api` class creates a `pyureq.Session()` and that no signed method touches `self.scraping` or bare `requests`, plus per-venue tests that recompute each signature from the bytes the client actually put on the wire.

## [0.3.1] — 2026-10-17

### Added

- **`HTXSpotSdk.transfer_currency()`** — spot↔contract fund transfer (`POST /v2/account/transfer`, api.huobi.pro), matching the Bitget/Bybit `transfer_currency(currency, fromType, toType, amount)` call shape with an extra `margin_account='USDT'` kwarg (the endpoint marks `margin-account` **required**; e.g. `'btc-usdt'` for isolated contract margin). `fromType`/`toType` are HTX account-type NAMES (`spot`, `linear-swap`, `otc`, `futures`, `swap`), never a numeric enum. Served by the spot host, so the futures client on api.hbdm.com cannot make this call. New route in `api/htx/v1/spot.py`; failure routes through `handle_error` and returns the error sentinel without raising. 3 offline regression cases in `tests/test_htx_regressions.py`.

- **`HTXFutureSdk.get_funding_rates()`** — funding rate for **every** linear-swap contract in one request, keyed by unified symbol, via a new `GET /linear-swap-api/v1/swap_batch_funding_rate` route (`api/htx/v1/future.py`). Returns `{symbol: {"funding_rate", "next_funding_time", "mark_price"}}`, `{}` on failure. Live-verified: 378 contracts in a single response. Looping `get_funding_rate_normalize` over a ten-symbol sweep cost ten requests; this costs one. **Deliberately uncached**, and the only public read on this SDK that takes no `delay`: funding re-bases on a venue schedule so a stale rate is worse than a fresh request, the payload is public and identical for every account (a `_user_key`-scoped entry shards one shared map per user), and the whole-universe map is a single request regardless.

- **Extended futures SDK — a self-custody perps DEX settled on Starknet.** `api/extended/v1/future.py` (REST client + settlement signing) and `sdk/future/extended.py` (business logic), registered as `extended` in the futures aggregator. The venue is undocumented enough that most of the work was reverse-engineering, and every item below was live-probed:

  - **Neither API host is the one the docs imply.** The public docs page is conceptual only and names no host; the real reference lives on a separate SPA at `api.docs.extended.exchange`. The live hosts are `api.starknet.extended.exchange` (mainnet) and `api.starknet.sepolia.extended.exchange` (testnet), both under an `/api/v1` prefix.
  - **Auth is header-only for reads.** `X-Api-Key` and nothing else — there is no HMAC anywhere in this SDK, unlike every other one in the package. Reads need the key; writes need it *plus* a Starknet signature.
  - **The settlement signature is SNIP-12 rev-2 over a StarkEx `Order` struct, hashed with Poseidon.** Extended's official SDK (`x10xchange/python_sdk@starknet`) delegates to `fast-stark-crypto` → `rust-crypto-lib-base`; both publish known-answer vectors, which `tests/test_extended_regressions.py` replays verbatim. The envelope is `Poseidon("StarkNet Message", domainHash, publicKey, orderHash)` over `Poseidon(Order-selector, positionId, baseAssetId, baseAmount, quoteAssetId, quoteAmount, feeAssetId, feeAmount, expiration, salt)` — the prefix has a **space** in it, it enters as a raw short-string felt rather than the SNIP-12 v1 keccak selector, the type is `Order` (not `LimitOrder`), and the public key is folded in at the *message* level rather than the struct level. `revision` is typed as a short string but hashed as the **integer** 1. The hash is Poseidon, not Pedersen. Signed amounts are `i64` and reduce into the field, so the paid leg is a negative.
  - **Amount rounding is signed-side dependent, and float arithmetic gets it wrong.** A BUY rounds every leg UP and a SELL rounds them DOWN; the fee always rounds UP. The SDK uses `Decimal` throughout — a 0.001 BTC fill at 43445.1168 must settle 43_445_117 micro-units on a BUY and 43_445_116 on a SELL, and `0.001 * 43445.1168 * 1e6` in binary floating point is not exactly 43_445_116.8.
  - **327 of ~406 markets are RFQ and require `POST /user/order/rfq`.** Sending one to `/user/order` (or a plain market to `/rfq`) is `ActionNotAllowed`; the route is rate-limited to 1 req/s.
  - **43 active listings have no invertible symbol.** `IREN_24_5-USD` and `kNOT-USD` cannot be reconstructed from their unified form by any positional rule, and the venue's own casing is not the upper-cased unified base, so `reformat_symbol` resolves through an alias table built from the markets feed. Verified across all 329 active perps with zero collisions.
  - **Amend is native, not cancel-then-replace.** `POST /user/order` with `cancelId` set replaces an open order, matched on `externalId`.
  - Other quirks handled: no tickers route (`get_tickers` projects `marketStats` out of the markets feed); the order `id` is client-assigned and echoed as `externalId`, defaulting to the decimal settlement hash; there are no true market orders (a market order is a crossing limit, so one gets the UI's 1.5% buffer over the best bid/ask, capped at 5% past mark); `fee` is mandatory and is the *maximum* the client will pay, so post-only takes the 0% maker rate and everything else the 0.025% taker rate, read live from `GET /user/fees`; precision comes from `tradingConfig` rather than a filters array; candle intervals are ISO-8601 durations and the venue serves 12 of them.
  - `my_position_normalize()` maps positions into the unified schema (`Futures.all_positions_normalize()` silently drops any SDK without one — 29 of the other 32 have it). Position rows are net-per-market with `side` as `LONG`/`SHORT`, unlike orders' `BUY`/`SELL`, and `marginMode` is always `cross` since the venue has no isolated mode. Native `BTC-USD` is routed through the alias table to `BTCUSDT` rather than `clean_symbol`'s `BTCUSD`, so cross-exchange position tables join against the ticker/kline/precision symbols.
  - Signing needs `starknet-py`, imported lazily so public-data users never pay for it; it is a new optional extra, `pip install "nexrade[starknet]"`.
  - The settlement signing is cross-checked against an independent implementation, which vendors its own Starknet stack and shares no code with this one. Domain hash, order selector, settlement digest and every signed amount agree exactly; the signatures do not match byte-for-byte because RFC-6979's `seed` differs (starknet-py defaults to 32, the other stack's does not), so the tests assert what actually matters — that both signatures verify against the public key, with a tampered signature as a negative control.

- **Probit spot is registered in the `Spot` aggregator.** `nexrade/sdk/spot/probit.py` and
  `nexrade/api/probit/v1/spot.py` were already in the tree, but the registry entry was
  commented out, so `Spot(exchanges=['probit'])` could not reach the venue at all. The
  entry is live again — see the "Changed" note on the default skip set for why probit is
  still skipped by `exchanges='all'`.

### Changed

- **Aster defaults to `send_user='derive'` — the one-key path.** Both API clients now default `send_user=None` -> `'derive'`: the address is derived from the private key and sent as **both** `user` and `signer`, so a personal wallet needs no agent registration and the `-1000 "No agent found"` path disappears. `send_user=False` restores signer-only (agent mode); `True` sends the configured master address. **Derive must override `signer`, not just `user`** — a derived `user` beside a stale registered-agent `signer` authenticates as the *agent* and inherits its state (e.g. `-5050 DEPOSIT_REQUIRED` when that agent was never funded), which is exactly the failure the mode exists to avoid. The SDK wrappers pass `send_user=config.get('send_user', None)` so an absent key falls through to derive.

- **HTX futures: the whole trading/account surface migrated to the V5 platform (`/v5/...`).** HTX retired the v1/v3 linear-swap trading routes for live accounts (`err_code 6023`). V5 is at the **host root** of the same `api.hbdm.com` — *not* under `/linear-swap-api/` — and signing is byte-identical, so only the paths moved: `/v5/trade/{order,cancel_order,cancel_batch_orders,cancel_all_orders,order/opens,order,order/history,position/opens}`, `/v5/position/{lever,mode}`, `/v5/account/{balance,bills}`, plus new `cancel_batch_orders` and `get_position_mode`. Public market data did **not** move — V5 publishes no kline, so every `/linear-swap-api/v1` and `/linear-swap-ex/market` read is untouched. Four field changes would have failed **silently** rather than erroring: `position_side` names the POSITION, not the order side (a sell closing a long carries `long`; deriving it from `side` submits every close as an open on the opposite leg); `state` is a string where v1 sent a numeric `status` (the order loops read the missing key as "neither filled nor dead" and cancel/re-create forever); open orders carry `side`/`reduce_only` where v1 used `direction`/`offset` (so `cancel_side_orders` matched nothing); batch cancel takes **JSON arrays** (v1 took a comma-joined list, so 9 of every 10 cancels were dropped). Also: `direction`→`side`, `order_price_type` folded into a `type` enum with `price_match` for market orders, `margin_mode` now required, `volume` a quoted whole number, `get_account_wallet` sends no `margin_account` selector, `set_leverage` omits `position_side` in cross, `get_historical_position` moved off `/linear-swap-api/v3/swap_cross_position_history` (a path that never existed — V5 has no position-history route) to the close-long/close-short rows of `/v5/account/bills` (48 h window, 90 days back), and positions normalize `position_side` (not `direction`) into `positionSide`. Unfillable-as-submitted codes (`1066/1067/6015/6016/14610/14620`) now skip instead of retrying; liquidation/ADL stay retryable. 68 offline regression cases in `tests/test_htx_regressions.py`.

- **WEEX futures migrated from v2 to v3 — the v2 service was withdrawn by the venue, so the whole SDK was dead.** Every `/capi/v2/*` route now answers `{"code": "40018", "msg": "The v2 service has been discontinued. Please use the v3 service."}`, which every public method reported as a silent `error_message`. `api/weex/v2/` is deleted and `api/weex/v3/future.py` replaces it (16 public market + 10 trade + 10 account routes, all `(self, params)`); `sdk/future/weex.py` is rewritten against v3. Same host (`api-contract.weex.com`), same 31-method surface, but the v3 contract differs from v2 in ways that all fail **quietly** rather than erroring:

  - **Signing pre-image.** v3 signs `timestamp + METHOD + requestPath + "?" + queryString + body`, where `requestPath` already carries its leading slash — the v2 client inserted a second one, so the digest was computed over a string the server never builds. The query string is now serialised **once** and appended to the URL by hand, so the bytes we sign are byte-for-byte the bytes we send; handing `params` to the HTTP client and signing a separately-encoded copy risks a mismatch whenever two encoders disagree on ordering or escaping. `ACCESS-TIMESTAMP` is milliseconds with a 30 s skew tolerance.
  - **Symbols.** v3 takes plain uppercase `BTCUSDT`. The `cmt_btcusdt` form was a v2-only convention and is rejected by every v3 route.
  - **Orders take a mandatory `positionSide`, independent of `side`.** Closing a long is `side=SELL, positionSide=LONG`; v2 derived the leg from the side. Both `positionSide` and `newClientOrderId` are enforced pre-auth — a body missing either is rejected with `-1140` before the key is even checked — so both are now sent on every order, and both generated and caller-supplied client ids are sanitised to `^[.A-Z:/a-z0-9_-]{1,36}$` and capped at 36. Enum values are UPPERCASE: `side=buy` is a `400`, and post-only is a `timeInForce` **value** (`POST_ONLY`), not a separate flag. `timeInForce` is only sent on LIMIT orders, never on MARKET.
  - **Cancels changed verb and key.** `POST /capi/v2/order/cancel_order` → `DELETE /capi/v3/order`, and cancel-by-client-id is now spelled **`origClientOrderId`**, not `clientOrderId`. `cancel_all_orders` is a single symbol-less `DELETE /allOpenOrders` (v2 had to loop the open-orders list per symbol to achieve the same thing). New `cancel_batch_orders` (≤10) sends its ids as a **JSON body on a DELETE**, since arrays do not survive the query-string form cleanly.
  - **`modify_order` is cancel-then-replace.** v3 publishes no `PUT /capi/v3/order` and nothing replaced `amend_order`. The original is read back first so the replacement keeps its `side`, `positionSide` and `reduceOnly` — replacing an order whose direction is unknown would risk flipping the position. This is a real behavioural change, not a shim: the replacement **loses queue priority and gets a new order id**.
  - **`get_historical_position` moved to `/capi/v3/userTrades`.** v3 has no closed-position route at all; the fills feed is the closest live equivalent, and every row carries `realizedPnl` alongside symbol, leg and time.
  - **Klines split across two routes, and the windowed one was unreachable.** `/market/klines` accepts **no time parameter of any kind** (start, end, startTime, endTime, from, to, beginTime were each probed; all returned the newest N bars), so the v2 SDK's `start`/`end` were silently ignored and every windowed read quietly returned recent bars. `/market/historyKlines` does carry an inclusive window, but it caps at **100 bars per page**, rejects a **half-specified** window with `-1128` (both bounds are marked optional; sending one alone fails), and rejects a **future `endTime`** with `-1142`. The SDK now routes to `historyKlines` whenever a window is supplied, synthesizes the missing bound from the interval step, clamps a future `endTime` to now, pages backwards 100 bars at a time, and returns deduped **ascending** rows (the route answers newest-first, the opposite of the un-windowed one). Both paths clamp to 1000 bars total.
  - **Depth `limit` is an enum of two values.** `/market/depth` accepts only **15 or 200** — 20, 50 and 100 are `-1142`, not rounded — so a requested 20 levels is snapped to 200 and truncated client-side rather than rejected. `get_price`/`get_bid_ask` now read `/market/ticker/bookTicker` (weight 1) instead of pulling a full depth snapshot to look at the top of book.
  - **`is_hedge_mode` is configurable.** It was hardcoded `False`, which was correct for v2's one-way-only account but wrong for v3, which supports both `COMBINED` and `SEPARATED` per symbol (`POST /account/marginType`).
  - New: `get_history_orders`, `close_positions` (`POST /closePositions`), `set_margin_mode`. `set_leverage` sets each leg independently; v2 forced long+short as a pair.

- **WEEX spot migrated to the v3 surface on its own host — and two of its bugs were total, not partial.** Spot lives on `api-spot.weex.com` under `/api/v3/...` (the futures box is `api-contract.weex.com` under `/capi/v3/...`), and the signing rules are identical, so the same pre-image bugs the futures client carried were live here: the client signed `timestamp + METHOD + "/" + path + body` while every route it declared already began with a slash, so the digest was computed over `GET//api/v3/order` — a string the server never builds — and its `_sign` took no query argument at all, leaving the query string **outside the digest on every authenticated GET and DELETE**, which is every one of them. `api/weex/v3/spot.py` and `sdk/spot/weex.py` are rewritten. Two failures dominate the rest:

  - **`get_price` returned `0` and `get_bid_ask` returned `(0, 0)` on every call, for every symbol — permanently.** `/market/ticker/price` and `/market/ticker/bookTicker` answer a **bare object** when `symbol` is supplied (`{"symbol": ..., "price": ...}`) and an array only when it is omitted, but the old reader only understood lists. There is no error and no exception: the methods simply never had a value to return. A new `_first_record` handles both shapes, and the no-symbol array path still works.
  - **`get_precision` reported a `qtyPrecision` of 8 for nearly every pair, which the venue contradicts.** Precision lives on **flat** fields (`tickSize`/`stepSize`/`minTradeAmount`/`maxTradeAmount`) and there is **no `filters` array** — live-checked, 0 of 3543 symbols carry one. The old code iterated `info['filters']` for PRICE_FILTER/LOT_SIZE, found nothing, and fell through to `baseAssetPrecision`, which **disagrees with the real `stepSize` on 2338 of the 2352 tradeable pairs** (only 14 agree; WEEX reports 8 for nearly everything regardless of the actual grid). Verified against the trade tape: all 200 recent `CHILLGUYUSDT` prints are multiples of its `stepSize=0.1`, so the step strings are the source of truth and the decimal counts are derived from them. Entries are gated on `enableTrade` **and** `status == 'TRADING'` — 1191 pairs are `HALT` with `enableTrade: false`, and a precision entry for one invites an order that cannot be placed.

  The rest of the v3 contract differs in ways that also fail quietly: `side`/`type` are **UPPERCASE** enums (a lowercase value is rejected) and the client-order-id key is **`newClientOrderId`** on the request while the response still says `clientOrderId` — that asymmetry is the venue's; batch place takes `{symbol, orderList: [...]}` with `symbol` a **top-level sibling**, not a field per element (sending `{'orders': ...}` answers `400 "symbol must not be blank"`, and an empty list answers `400 "orderList must not be empty"`, both before the key is checked); batch cancel is `DELETE /api/v3/order/batch` with ids as **arrays** (the old code comma-joined them into a string on a *different* route, `DELETE /api/v3/openOrders`, which cancels by symbol rather than by id); `cancel_all_orders` is cancel-**by-symbol** and `symbol` is always sent — spot has no account-wide equivalent; and `/market/klines` takes **no time window at all** and validates `limit` (1-1000) before **ignoring** it, always answering the same 301 rows **newest-first** — the opposite of the futures box — so `_kline_rows` sorts and truncates and a windowed read routes to `/market/historyKlines` (100 rows/page, both bounds required together or `-1128`, `endTime` must not be future). The depth enum is `{15, 200}` as on futures, spot's interval set is 12 (`2h`/`6h`/`8h` are served here and `1M` is `-1142` — the reverse of the futures set), and there is no `POST_ONLY` and no `reduceOnly` on spot. WEEX publishes **no notional floor** anywhere in `exchangeInfo`, so `mintradeUSDT` is priced off the live bid from `minTradeAmount`, with `buyLimitPriceRatio` as the venue's real price bound. New: `get_currencies`, `get_commission_rate`, `get_bills`, `cancel_all_orders`, and `get_api_trading_symbols` (a whitelist of bare symbol **strings**, not metadata — 535 live against 2352 tradeable pairs).

- **The `Spot` aggregator's default skip set now only trims the `exchanges='all'` bulk
  request, and it covers three more venues.** `_DEFAULT_SKIP_EXCHANGES` was `{'ascendex'}`;
  it is now `{'probit', 'ascendex', 'coinex', 'bitmart'}`, each for a verified reason:
    - `coinex` — `api.coinex.com` answers `503 Service Temporarily Unavailable` on every
      path, including the site root, so no read can succeed.
    - `probit` — the API sits behind a Cloudflare interstitial ("Just a moment…", HTTP
      403) that a plain HTTP client cannot pass; every path is blocked, not just the
      market-data ones.
    - `bitmart` — `api-cloud-v2.bitmart.com` does not resolve from some networks. The
      host itself is alive (it resolves through public DNS), so this is a network-level
      resolution problem rather than a BitMart outage.
    - `ascendex` — spot is shut down.
  The set is deliberately a *default*, not a prohibition; see the "Fixed" note below for
  the change that stops it from hiding a venue the caller named explicitly.

- **Aster futures treats `-2029` as a permanent rejection.** It joins the non-retryable
  code set in `_default_handle_error`, so a bot loop does not sleep and re-place the
  same doomed order. The code is not in Aster's published V3 error table (that table runs
  `-2028 MIN_LEVERAGE_RATIO` → `-2031 INVALID_BUILDER_PARAMETER`), so it is a defensive entry. It is safe to keep: the check is a
  substring match on the error text, and `-2029` is not a substring of any documented
  code or of a price/quantity.

- **GateDEX futures treats `INCREASE_POSITION` and `REDUCE_ONLY_FAIL` as non-retryable.**
  `INCREASE_POSITION` is documented by the venue ("POC order will increase position")
  and it maps to `InvalidOrder` — an order that can never succeed on a retry, so a
  bot should skip it rather than sleep and re-send. `REDUCE_ONLY_FAIL` is Gate.io's
  spelling of the same condition; it is not in GateDEX's own published label table, but
  GateDEX is a Gate-lineage fork, so keeping it costs nothing.

- **The README capability matrix was rewritten.** The venue table is now split into a CEX
  section and a DEX section (on-chain perps: Aster, Aden, GateDEX Perps, GRVT, ApeX
  Omni, Extended, Hyperliquid), every status badge was re-derived from the aggregator
  registries, the "Public Only" state was retired in favour of an explicit "In Progress"
  definition, the counts now match the code (35 spot + 32 futures venues, 5 data
  providers, 1 coin-margined delivery venue), and the copyright line names the project
  rather than an individual.

- **`'supports_hedge': False` was dropped from every spot SDK's `EXCHANGE_INFO`**
  (40 files). Spot markets have no hedge/one-way position mode to declare, so the key
  was inert metadata — nothing in `Base`, the aggregators, or the tests ever read it
  (futures SDKs keep theirs, where `'supports_hedge': 'true'` documents a real
  capability).

### Fixed

- **BingX spot: every authenticated call failed signature verification, and ten routes pointed at paths the venue does not serve.** `api/bingx/v1/spot.py` signed `urlencode(params)` and then put the digest in an `X-BX-SIGNATURE` **header**. BingX carries the signature in the **query string** (`&signature=`) — its docs bundle never mentions such a header (0 occurrences against 24 for `signature=`), so every signed route answered `100401`. Signing now follows the documented rules end to end: parameters sorted ASCII by key, `timestamp` signed and sent, HMAC over the **raw** `key=value&...` text, and only the *values* percent-encoded on the wire (BingX's own `batchOrders` example puts `data=%5B%7B...` on the wire while the signature covers `data=[{...}]`). The URL is built by hand instead of via `params=`, so the HTTP client cannot re-encode or reorder the query out from under the signature. Corrected routes: trades `v1/market/trades` → `v2/quote/trades`, klines `v1/market/kline` → `v2/market/kline`, single-order query `v1/trade/order` → `v1/trade/query`, history `v1/trade/history` → `v1/trade/historyOrders`, fills `v1/trade/fills` → `v1/trade/myTrades`, balances `v1/account/balances` → `v1/account/balance`, batch cancel `v1/trade/batchCancel` → `v1/trade/cancelOrders`, plus the deposit-address, deposit/withdrawal-history and withdraw routes under `/openApi/wallets/v1/capital/...` and `/openApi/api/v3/capital/...`.

- **BingX spot: order and balance payloads were read one level too shallow.** `openOrders` and `historyOrders` nest rows under `data.orders`, so `all_order.get('data', [])` walked the *string* `'orders'` and then blew up on `row['symbol']` — `open_buy_skip_existing`, `open_sell_skip_existing` and `cancel_side_orders` all died on the first row; balances have the same shape (`data.balances`). Field names are venue-specific per route and were crossed too: place takes **`newClientOrderId`** while cancel/query take **`clientOrderID`** (the old code sent the place spelling to both, so every generated oid was dropped), `batchOrders` takes the array under **`data`**, `cancelOrders` requires `symbol` and takes its ids as ONE comma-joined string, and `historyOrders` paginates with `pageSize`/`pageIndex` — a `limit` key is ignored. Client ids also come back lower-cased by the venue while `create_client_oid` builds upper-case ones, so the side/oid prefix matching is now case-insensitive and mirrors the oid encoding (`common.convert_to_base64_short` strips what `newClientOrderId`'s "letters, numbers and _" rule rejects).

- **BingX spot `get_precision` reported 0 decimals and a stale minimum.** `tickSize`/`stepSize` arrive as JSON numbers, often in scientific notation (`1e-05`), and the old `str(float(value))` decimal count collapsed that to **0** — rounding BTC quantities to integers and every 1e-05-tick price to whole units; it now goes through `common.decimals_from_step`. Entries are gated on `status == 1` **and** `apiStateBuy`/`apiStateSell` (37 of the 649 online symbols have both API gates false) via a new `allowTradingAPI`, because status 0/10 answer `100204 symbol is not found` and only status 1 serves live data. `minQty` is documented as **deprecated** (`minQty = minNotional/price`) and its snapshot is stale — only 44 of 648 online symbols match, BTC still reporting 0.0001826 from a $5 notional at ~$27k — so `mintradingQty` is now derived from the live notional and rounded **up** to the step (rounding down lands just under `minNotional` and the venue rejects it), with the reported `minQty` used only for pairs that have no ticker.

- **BingX spot klines reported a timestamp as the quote volume.** Candle rows are `[openTime, open, high, low, close, volume, closeTime, quoteVolume]` — index 6 is the close **timestamp** and index 7 the quote volume, so `get_kline_normalize` was putting a 13-digit ms value in the quote-volume column. Depth also accepts **any** integer 1..1000 (live-probed 1/3/7/15/150/200/500/1000, only 2000 rejected with `limit must be between 0 and 1000`), so the discrete `{5,10,20,50,100,500,1000}` set is gone — it silently downgraded a request for 150 levels to 100. Shared mutable defaults (`orders_id=[]`, `all_order={}`) are now `None`, and `open_buy_skip_existing`'s `cancel_side_orders(symbol, "BUY", orders_id, 0, all_order)` — which bound `all_order` to `skip_text_id` and dropped the caller's cache — passes `"LOCKTR"` positionally, as the sell-side already did.

- **BingX futures: the default book depth of 150 was rejected on every read.** A live sweep of 1..60 plus 100/150/200/300/500/1000 shows swap depth accepts only **5, 10, 20, 50, 100, 500, 1000** — every other value answers `109400 Invalid parameters, err:limit` — so `get_orderbook` and `get_orderbook_normalize` returned the error sentinel unconditionally at their own default. Levels are now snapped to the largest allowed value (floored at 5); market-trade `limit` is capped at 1000 for the same reason.

- **BingX futures: the client-oid, post-only, batch-cancel and history fields were all wrong or dropped.** Swap place takes **`clientOrderId`** (spot's `newClientOrderId` is silently ignored, so every generated oid was lost), post-only is a **`timeInForce` value** rather than a `postOnly` parameter (so post-only orders went through as plain GTC), batch cancel takes **`clientOrderIdList`** (the old `ClientOrderIDList` spelling matched nothing, so cancelling by client oid cancelled nothing), and `trade/historyOrders` does not exist on swap v2 (it answers `100400 this api is not exist`) — history is `trade/allOrders`, which nests rows under `data.orders` like `openOrders`. Order-list extraction now understands `data.orders` / `data.order` / `data.success` (a single order is a dict, not a list), stored client ids are compared case-insensitively against the upper-case ids `place_order` generates, and `is_success` accepts a string `"0"` code as well as the integer form.

- **HTX `err_code 6023` ("API version has expired") stalled the caller instead of skipping.** Known-permanent conditions (`insufficient balance`, `no position`, `less than the minimum`, …) map to `skip_message` and bypass the retry back-off; 6023 fell through every branch, so it slept `random(10, 20)`s per symbol on an assignment change — on a condition no number of retries can fix. Now mapped to `skip_message` too, though since the migration above this only reappears if a route is retired out from under us again.

  > **Correction (same release).** An earlier draft of this entry concluded that "there is nothing to migrate to" and that 6023 "has to be resolved account-side with HTX". **That was wrong:** the sweep only probed `/linear-swap-api/v5/...`, which 404s. V5 sits at the **host root** (`api.hbdm.com/v5/...`, docs branch "U本位联合保证金") and every route answers on the live gateway. The fix was to migrate, not to wait on HTX.

- **HTX sent `volume` as a float, so every order failed with `err_code 1067`.** The order route takes an **integer** contract count and rejects a float with `"The volume field is invalid. Please re-enter."` — including `9.0` for a whole 9, because `json.dumps` preserves the float type. `place_order` built `float(size)`, so *all* HTX orders were refused, and it contradicted `get_precision`'s own `qtyPrecision: 0` ("HTX rejects a fractional volume") — the SDK had written down the rule it then broke. Now `str(int(float(size)))`: truncated (never rounding an open past the caller's intent) and quoted, since V5 types `volume` as a string. Verified through the real signing layer — HTX receives `{"contract_code": "PENG-USDT", "volume": "9", ...}`. No `tests/manual_htx_*` script existed for this venue, which is why it survived review.

- **HTX futures dropped the configured `scraping` transport on every signed call.** `session_unauth` was built with `scraping=self.scraping` but `session_auth` without it, so `HTXFutureApi` (which — unlike the pyureq-based clients where this is the documented convention — uses `scraping` for *both* public and signed requests) fell back to its `requests` default. A configured session's proxies/User-Agent were therefore applied to public reads and silently ignored for orders, cancels, positions and account calls. No change for callers that don't set `scraping`; the configured transport is now honoured end to end.

- **HTX present-but-null fields crashed four normalizers** — HTX returns keys that exist with a `null` value, and `dict.get(key, default)` only substitutes the default when the key is **missing**, so `int(data.get('next_funding_time', 0))` handed `int` a `None` and raised `TypeError`. This is **not contract-specific**: live-checked, `next_funding_time` is null on all 378 contracts in the batch funding feed and on BTC-USDT in the single-symbol feed, so `get_funding_rate_normalize` failed on *every* call. Fixed that method (the reported symptom — the lookup degraded to `error_message` and callers silently dropped the rate) plus three sites sharing the defect: `get_kline_normalize`, where **no per-row guard** meant one nulled OHLC field aborted the ENTIRE series, costing the caller every bar on the symbol rather than one; `get_market_trades_normalize`, where the row was dropped instead of zero-filled; and `get_precision`, whose per-row `except (TypeError, ValueError): continue` swallowed the error and dropped a **tradable contract** from the map entirely when `price_tick`/`contract_size` were null. Also `raw.get('data') or {}` — a null `data` raised `AttributeError` on `.get`. Regression tests in `tests/test_htx_regressions.py` (24 offline cases).

- **Documented dead end: the HTX ticker carries no funding rate.** `get_tickers()` reads `swap_detail/batch_merged`, whose payload has no funding key at all — live-checked, `funding_rate` is null on all 390 rows and absent from the payload. Any funding map scraped from it is empty by construction, which silently forces a per-symbol fallback for every symbol. The new `get_funding_rates()` is the correct source.

- **Bybit futures `get_symbol_details()` truncated at 500 instruments.** `category=linear` with no `limit` returns the venue default 500, out of a universe that is now **893** — so 393 tradable symbols were missing from every precision lookup (and from anything deriving notional floors from it). The request now asks for `limit=1000`, which the venue answers in one page: live-verified, `nextPageCursor` is absent, so nothing is left behind.

- **Kraken futures treated a refused order as a placed one.** The place route answers
  `result: "success"` with a per-order verdict in `sendStatus`, so a rejection is only
  visible there: `is_success()` now returns False for `sendStatus.status` of `invalidSize`
  (max-order-size) and `wouldNotReducePosition` (reduce-only with nothing left to close),
  both of which the error handler already routes to `skip_message` — previously a bot held
  the order open as if it were resting and re-sized against a position that was never there.

- **Gate futures: the `REDUCE_EXCEEDED` branch was dead code.** It tested the uppercase literal against an already-lowercased `err`, so it never matched and a reduce-only order exceeding the open position fell through to the retry sentinel — re-sending an order the venue refuses on a condition (position size) that no retry can clear. Now tested lowercase. Same defect class as the HTX `volume` float: the rule was known and written down, but not actually applied.

- **GateDEX `get_symbol_details()` could cache a poisoned payload for the full 9999 s TTL.** `is_success` only rejects GateDEX's own `label` errors, so a reverse-proxy/WAF JSON object — or an empty list — sailed through, was written to Redis, and surfaced downstream as a silent "no symbols" with nothing logged, blinding every caller for the cache window. The cached record is now shape-checked (a non-empty list, else refetch live) and the fresh payload must be a non-empty list before it is trusted at all; a contracts endpoint answering zero rows raises into `log_error` instead of being stored as data. The `aden.py` twin still carries the unhardened form.

- **Aster futures: client order ids broke on Han-character contracts.** The live `exchangeInfo` genuinely lists symbols such as `龙虾USDT` and `哈基米USDT`, and pasting one into the OID produced `LIMIT龙虾USDT…`, whose raw UTF-8 bytes Aster echoed back inside an error body that `resp.json()` could not parse (`Invalid \escape`). The decode error surfaced *as* a `place_order` failure with no order id, no code and no message. The new `create_client_oid()` strips to `[0-9a-zA-Z_-]` — the set `newClientOrderId` accepts, same as `gate.py` — and caps at 36 chars (`-4015 INVALID_CL_ORD_ID_LEN`); `place_order` sanitizes its inline builder the same way.

- **Aster futures: permanent rejections were retried indefinitely.** `_default_handle_error` now classifies the codes no retry can clear — `-4013` (price above the PRICE_FILTER ceiling), `-4014` (`PRICE_NOT_INCREASED_BY_TICK_SIZE`: what rounding to `pricePrecision` instead of `tickSize` produces on the ~92% of contracts where they disagree), `-4015`, `-2013`, `-5018` and `-5050 DEPOSIT_REQUIRED` (the account has never deposited; it needs a human, not another attempt) — so a bot loop re-arming every 180 s skips instead of re-placing the same doomed request forever.

- **Extended `get_precision` returned `{}` for every symbol — no precision, and no error to explain why.** The markets filter compared the lowercase literal `'active'` against `str(info['status']).upper()`, which is `'ACTIVE'`, so *every* market was dropped. `{}` is a perfectly valid-looking precision map, so the failure was silent; a bot sizing orders off it had no tick, no step and no leverage ceiling. All 329 active perps now resolve.

- **Extended sent off-tick prices, and the exchange rejects those as `INVALID_PRICE`.** Prices are integers in units of the market's `minPriceChange`, but the limit-price clamp and the market-order crossing buffer are binary floating point — `64267.38 * 0.95` is `61054.01099999999`, not a multiple of a 0.1 tick. Both `place_order` and `modify_order` now quantize to the tick.

- **Extended upper-cased native market names, breaking 43 active listings.** The alias table is now keyed case-insensitively but resolves back to the venue's own spelling: the feed really does list `kNOT-USD` with a lowercase k, and `KNOT-USD` is not a market the API recognises.

- **Extended's permanent-rejection handling never fired, so every rejected order paid the full 30-second error sleep.** Extended answers a business failure as `{"status":"ERROR","error":{"code":1140,"message":"...","debugInfo":"..."}}` — the code is a **nested int**, not a top-level enum string, so substring-matching the message for spellings like `invalid_qty` / `not_enough_funds` could never match anything. Rejections the exchange documents as permanent (bad size/price increments, post-only that would cross, a Stark key the chain rejects, insufficient funds) were retried with backoff like a network blip. The handler now reads `error.code` and skips on the documented permanent set, while `1006` (application error) and `1010` (maintenance mode) stay transient and keep backing off. Numeric sentinels are also routed *before* the skip check, so `get_price` / `get_bid_ask` / `get_balance` still return `0` / `(0, 0)` / `(0, 0)` rather than a dict a caller would try to subscript.

- **Extended klines silently served the wrong timeframe set.** `interval` is an ISO-8601 duration. The plain spelling is interchangeable for intraday (`1h` == `PT1H`) but HTTP 500s for weekly and monthly, which only resolve as `P7D` / `P30D` — so `1w` and `1M` were rejected outright despite the venue serving them. Worse in the other direction: `3m` and `6h` are served by **neither** spelling and answer HTTP 200 with an **empty list**, which a caller reads as a quiet market rather than an unsupported interval. The map now carries the venue's real set (12 intervals, ISO spelling), and `3m`/`6h` are refused explicitly instead of returning an empty series.

- **Hotcoin spot and Hyperliquid futures built a Redis connection even when the caller explicitly supplied a cache backend.** Both resolved the backend by hand:

  ```python
  self.redis_cache = config.get('redis_cache', RedisCacheManager.get_instance(self.redis_index))
  ```

  `dict.get` evaluates its default argument **eagerly**, so `RedisCacheManager.get_instance` ran on *every* construction — including when the caller had passed their own backend, and including `redis_cache=None` (which `resolve_cache` defines as "no cache"). A caller who deliberately avoided Redis still opened a connection and still hit the "redis package is not installed" failure, because the manager is built before `.get` decides whether to use it. The pattern also never consults `enable_cache`, so that flag was ignored. Both now route through `resolve_cache`, which is what the other 79 SDKs do — these were the last two bypasses in the package.

- **WEEX spot ignored `enable_cache: False`.** It resolved its backend with `config.get("redis_cache", RedisCacheManager.get_instance(...))`, bypassing `resolve_cache`, so every instance opened a Redis connection regardless of the flag. Switched to `resolve_cache`, matching the 26 SDKs that already do.

- **WEEX spot order-status guards never matched.** `_OPEN_STATUSES` / `_FILLED_STATUSES` / `_CANCELLED_STATUSES` were lowercase literals while `_order_status` normalises with `str(...).upper()`, so **no comparison against them could ever be true** — the terminal-state guards in `loop_cancel` and the stop conditions in `cancel_side_orders` were dead code. WEEX reports a **string** enum (`NEW` / `PARTIALLY_FILLED` / `FILLED` / `CANCELED` / `EXPIRED` / `REJECTED`); the sets are uppercase now. Same defect class as the futures box, where it had shipped in the same file.

- **WEEX spot `order_normalize` read a field the venue does not publish.** Spot orders carry no `avgPrice`; the fill average is `cummulativeQuoteQty / executedQty`. An untouched order has `executedQty == 0`, so the ratio is undefined and the limit price is the right answer there rather than a `ZeroDivisionError` or a silent 0.

- **WEEX spot klines ignored `limit` on the un-windowed route.** `/market/klines` validates `limit` (1-1000, `-1140` outside) and then **discards it** — every value from 2 to 1000 answers the same 301 rows — so a caller asking for 10 bars got 301. It also answers **newest-first**, the opposite of every other kline route in this SDK, which makes the obvious `rows[-limit:]` fix return the *oldest* bars instead of the newest. Rows are now sorted ascending by open time and truncated. Note the two WEEX hosts differ here: futures `/capi/v3/market/klines` does honour `limit` and already answers ascending (live-probed at 5/10/200), so that box's truncation is a no-op guard rather than a fix.

- **WEEX `get_precision` silently dropped 372 of the venue's 1036 contracts.** v3 publishes decimal **counts** (`pricePrecision` / `quantityPrecision`) rather than v2's step strings, so the steps are exactly `10 ** -precision` — but **`quantityPrecision` is NEGATIVE on 372 of the 1036 live contracts**: WEEX uses it to express a whole-unit step (DOGEUSDT is `-2`, meaning quantity must be a multiple of `10**2 == 100`). Routing that through `common.format_decimal_price` raises `ValueError` on a negative decimal count, and the per-entry `except (TypeError, ValueError): continue` swallowed it — so DOGE, ADA, XRP, TRX, SUI, 1000PEPE, 1MBABYDOGE and 367 others vanished from the precision map. Confirmed against the trade tape: all 200 recent DOGE prints are multiples of 100, and all 200 BTC prints multiples of 0.0001. Now computed with a plain power; the map is 1036/1036. `mintradeUSDT` is reported as 0 with a documented reason — WEEX publishes **no notional floor** anywhere in `exchangeInfo` (and no index price to convert `minOrderSize` with), so `mintradingQty` is the field to gate orders on, with `buyLimitPriceRatio` as the venue's real price bound.

- **WEEX futures ignored `enable_cache: False`.** It resolved its backend with `config.get("redis_cache", RedisCacheManager.get_instance(...))`, bypassing `resolve_cache`, so every instance opened a Redis connection regardless of the flag — the 26 SDKs that route through `resolve_cache` all honour it. Switched to `resolve_cache`, matching the majority.

- **WEEX futures order-status guards never matched.** `_OPEN_STATUSES` / `_FILLED_STATUSES` / `_CANCELLED_STATUSES` were lowercase literals while `_order_status` normalises with `str(...).upper()`, so **no comparison against them could ever be true**. The terminal-state check in `modify_order` was dead — it cancelled and re-placed an order that was already `FILLED` — the cancel polling loop never broke out early on a terminal state, and `loop_order_limit` could not tell a filled order from a live one. The sets are uppercase now. Same defect class as the HTX `volume` float: the rule was known and written down, but not applied.

- **WEEX spot `get_price` poisoned the shared `BEST_PRICE` cache, blanking every other price read for 30 s.** `/ticker/price` returns a single `price` with no spread, so the only pair available to write into the shared slot is `{bid: price, ask: price}`. Every reader of that slot rejects an entry where `bid >= ask` as a locked book — `get_bid_ask` and `get_price` both test exactly that — so one live `get_price` made the next `get_bid_ask` return `(0, 0)` and the next cached `get_price` return `0` for the whole TTL. Reproduced before the fix: `get_price('BTCUSDT')` → a live price, then `get_bid_ask('BTCUSDT', 5)` → `(0, 0)` against a live `(bid, ask)`. `get_price` no longer writes that slot at all; only a real spread may occupy it. (Futures was never affected — it sources a genuine bid/ask pair.)

- **WEEX `is_success` reported the failure sentinels as SUCCESS, disarming every failure guard in both SDKs.** `self.error_message` and `self.skip_message` are dicts with no `code` key, so they fell through to the "no envelope at all — the payload is the answer" branch and returned `True`. That made every `if not self.is_success(x)` guard dead on the failure path, and the consequences were not subtle: `open_sell_skip_existing` / `open_buy_skip_existing` placed a **duplicate order** when the preceding `get_open_orders` failed (a failed read left the guard passing and the id list empty), and futures `modify_order`'s read-back guard — the one that stops a cancel-then-replace from losing the original order's side — never fired, so a failed `get_order` on a reduce-only close could cancel the close and replace it as a position-*opening* order. Both sentinels are now rejected explicitly.

- **WEEX spot `cancel_side_orders` cancelled only the first 10 of an open side.** WEEX's batch-cancel quota is 10 ids per call, and the loop re-sent `orders_id[:10]` on every pass without advancing the list — so it sent one batch and gave up, leaving ids 11+ live. The slice now advances.

- **WEEX spot `total_assets` returned a dict where a 3-tuple is promised.** `return self.log_error(e) or (0, 0, {})` can never reach the fallback, because `log_error` returns the truthy `error_message`. A caller unpacking `total, free, assets = total_assets()` then got `ValueError: not enough values to unpack` — turning a handled error back into an exception at the call site. The tuple is returned directly.

- **WEEX spot `_kline_rows` sort fallback returned the oldest bars instead of the newest.** Both branches of the `try`/`except` around `rows.sort(...)` were `return rows[-want:]`, making the fallback a no-op — and since `/market/klines` answers newest-first, slicing the *unsorted* list from the end hands back the oldest `want` bars, the opposite of what every other normalizer in this SDK returns. The fallback now takes from the front.

- **GateDEX (`gateperpdex`) and Aden signed GET and DELETE requests with a JSON body.** `sign_request` defaulted `params_in='body'` for every verb, so a signed GET left with a JSON body and no query string at all — while the venue rebuilds its copy of the pre-image from an empty query and an empty body, so every authenticated read came back `INVALID_SIGNATURE`. The venue documents the convention it actually follows: *"All read endpoints use GET method. They accept only request parameters. No request body will be read. … DELETE methods remove resources (like orders) … as DELETE s don't read request body either."* The default is now derived from the verb (GET/DELETE → query, POST/PUT → body), with the explicit `params_in=` overrides on the leverage, margin and `dual_mode` POSTs left in place. Every call site was re-checked: the only behavioural change is the GET/DELETE routing, which is the fix itself.
- **GateDEX and Aden truncated the signing timestamp with `int()`.** The venue's own reference signer in the API docs uses `t = time.time()` and `'Timestamp': str(t)` — a raw float, in both the pre-image and the header. An integer renders as a different string than the float the server parses the header into and feeds back through its own `gen_sign`, so the two digests diverged even when everything else matched. Both clients now pass the raw float through, which round-trips identically whether the header is read verbatim or parsed and re-rendered.
- **Regression tests for the GateDEX/Aden signing path.** `tests/test_gateperpdex_signing.py` reproduces the documentation's `gen_sign` as an independent oracle and asserts both clients match it across 22 offline cases: the pre-image components, the `Timestamp` header carrying exactly one `.` (a float, not an int), the empty-body digest being `sha512(b'')`, and the wire form of each verb — GET/DELETE to the query string with no body, POST as a JSON body with an empty query, and the leverage POST back on the query string with no body. `tests/manual_gateperpdex_signature_diag.py` was a live counterpart for when the venue's behaviour is in question; it has been removed from the tree with the other `tests/manual_*.py` verification scripts (see *Removed* below), so this offline oracle is now the suite's only signing check.

- **The `Spot` aggregator silently dropped exchanges the caller named explicitly.**
  `_DEFAULT_SKIP_EXCHANGES` was applied to the resolved exchange list unconditionally,
  so `Spot(exchanges=['probit'])` produced an **empty** aggregator — `spot.probit` then
  raised `AttributeError: 'probit' not configured. Exchanges: []`, a message that points
  at the wrong thing entirely, and `spot['probit']` raised `KeyError`. The default set
  now applies only when `exchanges` is `'all'`; an explicitly named exchange is always
  loaded. An explicitly supplied `skip_exchanges` / `skip_exchange` still applies to
  everything, including an explicit request, and `skip_exchanges=None` still means "skip
  nothing" — the presence of the key is what counts, not its value. Four regression tests
  in `tests/test_nexrade_spot.py` pin all of this down.

### Removed

- **The `tests/manual_*.py` verification scripts have been deleted from the tree.** These were live-probe scripts deliberately placed outside the `test_*.py` collection pattern so pytest never ran them; they are not part of the shipped package and are not collected by any test command, so removing them does not change the offline or integration test counts (still 1013 passed / 286 skipped / 0 failed). The earlier release notes above that name `tests/manual_*` verification scripts refer to files that no longer exist; the offline regression suites (`tests/test_gateperpdex_signing.py`, the normalize matrices, and the aggregator tests) remain as the permanent checks.

## [0.3.0] — 2026-09-26

### Added

- **CoinW spot SDK** — new `Spot(exchanges=['coinw'])`, registered in `_REGISTRY` as `'coinw'`, so the venue is reachable from the spot aggregator alongside the futures SDK (same host, entirely separate API). `sdk/spot/coinw.py` + `api/coinw/v1/spot.py`, full 31-method `BaseSpot` surface plus `get_market_trades_normalize` / `order_normalize`. Spot is an **older-style command API** unrelated to the perpum one: every route is the same url with a `?command=` parameter (`returnTicker` / `returnOrderBook` / `returnTradeHistory` / `returnChartData` / `returnSymbol` / `returnCurrencies` on `/api/v1/public`; `doTrade` / `cancelOrder` / `cancelAllOrder` / `returnOpenOrders` / `returnOrderTrades` / `returnUTradeHistory` / `getUserTrades` / `returnBalances` / `returnCompleteBalances` on `/api/v1/private`). Signing is **MD5**, not the futures HMAC: `sign = md5("".join(sorted "k=v&") + "secret_key=" + secret).upper()`, with the API key in the **query string** (not a header), an **empty POST body** (every parameter rides in the url), and `command` excluded from the signed string. The envelope is `{"code":"200",...}` — `code` is the STRING "200", while auth failures arrive as `{"code":6000,"message":"api error"}` (an int). Live-probed quirks, all encoded in the SDK: order price is spelled **`prize`** (CoinW's typo, not `price`) and an order's base size is `total` while `startingAmount` is the quote size; order `status` is the **string** "1".."4" (uncompleted / partially completed / completely completed / user cancelled); public trade `time` is a `"YYYY-MM-DD HH:MM:SS"` string in **UTC+8** (verified: the newest print runs exactly +8.00h ahead of UTC) while kline `date` is plain UTC epoch-ms, so the two need different conversions; the book accepts only depth **5 or 20** (so `get_orderbook_normalize` clamps then slices); kline `period` is in **seconds** and 8h/1M are rejected with `code -3` (they return `error_message` rather than burning a request); `returnTicker` ignores a `symbol` param and always returns the whole 419-pair universe, so a single-symbol quote comes from the depth feed; there is no post-only/IOC time-in-force (`force` is accepted for signature parity and ignored) and no batch command, so `batch_place_orders` fans out over `doTrade`; `get_order` prefers the open-orders feed (the only one carrying `prize`) and falls back to `returnOrderTrades`, whose detail payload carries no price at all; `get_precision` derives step sizes from the published `pricePrecision`/`countPrecision` decimal counts (CoinW publishes no tick/step fields) and carries `mintradeAmount`/`mintradingQty` from `minBuyAmount`/`minBuyCount`. Public trade `type` is the **taker** side — confirmed by book-matching (SELL prints hit the bid 598:155) — unlike the futures feed's maker-side `direction` field. Registered in the `Spot` aggregator and the four spot normalize-test matrices. Verification scripts: `tests/manual_coinw_spot_public.py` (live public + stubbed order flows), `tests/manual_coinw_spot_auth.py`.

- **Aster spot SDK** — new `Spot(exchanges=['aster'])`, registered in `_REGISTRY` as `'aster'`, so the venue is finally reachable from the spot aggregator and no longer futures-only. `sdk/spot/aster.py` + `api/aster/v3/spot.py`, full 31-method `BaseSpot` surface plus `get_market_trades_normalize` / `order_normalize`. Spot lives on a **different host from futures** — `https://sapi.asterdex.com` (testnet `sapi.asterdex-testnet.com`) against the futures `fapi.asterdex.com` — but the signing scheme and the three-part credential are identical, so one `API_KEY` (user wallet) / `API_SECRET` (signer wallet) / `PASSPHRASE` (signer private key) env account drives both SDKs. The EIP-712 typed-data domain, microsecond nonce and `nonce`+`signer`+`signature` query-string signing are lifted verbatim from the futures client. Also lands the **perp↔spot transfer** route (`POST /api/v3/asset/wallet/transfer`, `kindType` `FUTURE_SPOT`/`SPOT_FUTURE`) that no Aster path had before, with `transfer` / `transfer_to_spot` / `transfer_to_perp` wrappers. Live-probed notes, all encoded in the SDK: the spot book is a small curated **71 pairs** versus 762 futures markets, and **`/api/v3/ticker/24hr` answers 240 rows** on it — the extras are prediction-market contracts (`BTC_UP_DOWN_5M_<ts>_NUSDT`) — so `get_ticker_normalize` filters to the pairs `exchangeInfo` lists, otherwise a scanner would surface symbols no spot order can touch; **`timeInForce=FOK` is enumerated but rejected with `-1115 INVALID_TIF` on spot order placement** for every order type, so a requested FOK is downgraded to GTC rather than being sent and refused (GTX is also downgraded off MARKET, where post-only is meaningless); the spot order enum has no `EXPIRED_IN_MATCH`; `DELETE /api/v3/allOpenOrders` takes a mandatory `symbol` and answers `{"code": 200, ...}` — not an order payload — so it is deliberately not fed to `order_normalize`; `POST /api/v3/batchOrders` is announced in the docs but **undocumented**, so `batch_place_orders` carries an explicit unverified caveat. Public reads need no credentials (the EIP-712 wallet is only built when a private key is present), and every unauthenticated private call degrades to the usual sentinels rather than raising.

- **CoinW USDT/USDC perpetual futures SDK** — new `Futures(exchanges=['coinw'])` (`sdk/future/coinw.py` + `api/coinw/v1/future.py`), lazy access `nexrade.CoinwFuture` / `nexrade.coinw_future`. The futures API shares the spot host `https://api.coinw.com` under `v1/perpum…` paths (public reads under `perpumPublic`); no testnet exists. Signing follows the docs' *RESTful Private Interface* snippet: headers `sign`/`api_key`/`timestamp` with `sign = base64(HMAC-SHA256(secret, ts + METHOD + path + ("?k=v&k2=v2" for GET | json.dumps(body) otherwise)))` — the body is sent byte-identical as `data=` (default separators), and DELETE params MUST ride in the body (a query-string DELETE falls through to an unauth'd empty-200 handler, live-verified). Envelope `{"code":0,"data":…,"msg":""}`; HTTP status is always 200. Venue quirks, all live-verified and encoded in the SDK: **closing a position is NOT a reduce-flagged order** — the docs are explicit that an opposite-direction order *opens* a new position, so `place_order(reduce=True)` resolves the matching open position and closes it via the dedicated `DELETE /v1/perpum/positions` endpoint; sizing is integer **contracts** (`quantityUnit=1`, `oneLotSize` exposed as `contractMultiplier` in `get_precision`); symbols are the base coin for USDT contracts (`BTCUSDT` → `BTC`) and the full pair for USDC (`BTCUSDC` → `BTC_USDC`); leverage is a per-ORDER parameter (no set-leverage endpoint — `set_leverage` stores the SDK-side value); the ticker feed carries no bid/ask and its `total_volume` is last-trade size (0.004 for BTC vs 25k on the 1d candle), so `get_ticker_normalize` derives open/change from last + `rise_fall_rate` (a ratio) and zeroes volume/bid/ask; kline rows are `[ts, open, high, low, close, volume]` (not the standard o/h/l/c layout — the C# reference client maps them wrong and OHLC bounds prove the order); TIF maps to `PostOnly`/`IOC`/`plan`(GTC); amend (`PUT`) mints a fresh `editId` that fill loops track; `get_precision` follows the canonical MEXC struct with `mintradeUSDT` priced off the ticker feed (all 387 live contracts online). Full 31-method `BaseFuture` surface + `my_position_normalize`/`order_normalize`. Registered in the `Futures` aggregator and the normalize-test matrices. Verification scripts: `tests/manual_coinw_future_public.py` (58 offline-stubbed + live checks), `tests/manual_coinw_future_auth.py`.

- **DexScreener data provider** — third built-in provider alongside CoinGecko/CoinMarketCap: `nexrade.DexScreener({})` standalone, `spot.dexscreener` / `spot['dexscreener_spot']` through the aggregator (registered in `_PROVIDERS`). Thin REST client `nexrade/api/dexscreener/v1/market.py` (public routes only, no auth, `MAINNET_URL`/`TESTNET_URL` pair with the testnet flag a no-op) over `https://api.dexscreener.com`; SDK wrapper `nexrade/sdk/spot/_dexscreener.py`. Provider-parity surface (`get_price`, `get_prices`, `get_market_data`, `get_markets`, `get_trending`, `search`) plus DEX-native address lookups (`get_pair`, `get_pairs`, `get_token_pairs`, `get_tokens`, `get_price_by_address`, `get_boosts`, `get_profiles`, `get_categories`, static `chains()`). Normalized rows keep the CoinGecko keys (symbol/name/price/market_cap/volume_24h/change_24h/rank/id) and add chain/dex/pair_address/token_address/base+quote token and address/liquidity_usd/fdv/price_native/txns_24h/url/created_at/boost_amount. Live-probed caveats, all documented on the class: pairs are keyed by chain + address, so symbol resolution goes through `/latest/dex/search` (≤30 pools per query) and ranks the candidates — pools with zero 24h volume are always dropped, then `min_liquidity`/`min_volume` floors (default $10,000 each, relaxed rather than returning 0 if nothing clears them) and finally market cap → liquidity → volume, because the deepest and largest forks are dead pools sitting on fabricated size (a PEPE pool with $60M liquidity and $0 volume, a WIF pool with $794M liquidity and $0.4, a LINK pool claiming $1.5B liquidity); `get_markets`/`get_trending` are synthesized from one shared cached `/token-boosts/top/v1` → batched `/tokens/v1` universe (~3–5 requests per refresh) since no chain-wide listing exists, so they are volume/boost-ordered, not market-cap ranked, and `rank` is always 0; there is no `get_global_market()` and no OHLCV because the API serves neither — `get_categories()` (trending metas with aggregate cap/liquidity/volume) is the nearest analogue. Every method caches (routes are limited to 60 rpm, 300 rpm on `/tokens/v1`; the constructor makes no network calls), and the client never raises on DexScreener's Cloudflare HTML bodies — an unknown route returns `{'error': <status>, 'html_error': …}`, which `is_success()` rejects so the SDK hands back the usual sentinels. Docs in `docs/spot.md` (§Data providers → DexScreener caveats), example in `examples/basic/02_data_providers.py`.

- **Aden DEX perpetual futures SDK** — new `Futures(exchanges=['aden'])` (`sdk/future/aden.py` + `api/aden/v1/future.py`), futures-only (no `nexrade.Aden` shorthand, like `grvt`). Gate.io-lineage gateway — same HMAC-SHA512 `KEY`/`Timestamp`/`SIGN` signing, bare-JSON responses, `{"label","message"}` errors — with 40 client routes over the documented 44 endpoints; `settle` is `usdt` only and there is no testnet. Handled: signed **contract-count** `size` (12 of the 919 live contracts are `enable_decimal`, read per contract — Aden treats `size == 0` as *close the position*, so truncating a fractional reduce would flatten the account); two-field order state (`status` + `finish_as`) via `order_state()`; market = `price "0"` + `tif ioc`; `leverage == 0` means cross (no margin-mode field on `Position`, so it is derived); the `/dual_comp` hedge family; query-signed POSTs with empty bodies vs JSON-array batch bodies; native `PUT` amend. `BTCUSDT` → `BTC_USDT`. **Signing is verified 14/14 request shapes byte-identical to the Gate client and 20/20 signed routes reaching `INVALID_KEY` live — Aden publishes no test credentials and its docs' example signatures are unreproducible from its own spec, so every authenticated path is documentation-derived and unverified.** Scripts: `tests/manual_aden_*.py` (140 checks).

- **CoinPaprika data provider** — `nexrade.CoinPaprika({})` standalone, `spot.coinpaprika` / `spot['coinpaprika_spot']` through the aggregator (registered in `_PROVIDERS`). Thin REST client `nexrade/api/coinpaprika/v1/market.py` over `https://api.coinpaprika.com/v1` (free host; a key switches to `api-pro.coinpaprika.com` and is sent as the WHOLE `Authorization` header — no `Bearer` prefix, per the docs) plus `MAINNET_URL`/`TESTNET_URL` with the testnet flag a no-op (no testnet exists). SDK wrapper `nexrade/sdk/spot/_coinpaprika.py`. Provider-parity surface (`get_price`, `get_prices`, `get_market_data`, `get_markets`, `get_trending`, `get_global_market`, `search`) plus CoinPaprika-native (`get_ticker`, `get_coin`, `get_coin_markets`, `get_coin_events`, `get_exchanges`, `get_exchange`, `get_exchange_markets`, `get_tags`, `get_tag`, `get_klines`, `get_ohlcv_latest`/`get_ohlcv_today`, `get_historical_ticks`, `convert_price`, `get_ticker_by_contract`, `get_key_info`, static `quotes()`/`intervals()`). Normalized rows keep the CoinGecko keys (symbol/name/price/market_cap/volume_24h/change_24h/rank/id — `rank` is a REAL market-cap rank here, unlike the DEX/oracle providers) and add quote/change_1h/6h/12h/7d/30d/1y/market_cap_change_24h/volume_24h_change_24h/total_supply/max_supply/beta_value/ath_price/percent_from_ath/last_updated; `get_klines` returns the repo's 8-column kline row `[ts_ms, o, h, l, c, volume, 0.0, 0]` — with no `start` it defaults to last-full-day + today (via `/ohlcv/latest` + `/ohlcv/today`), the only OHLCV the free plan serves without a date window. Live-probed quirks, all encoded in the client and documented on the class: coins are keyed by slug id (`btc-bitcoin`) not ticker, so symbols resolve via the cached ticker window then `/search/?modifier=symbol_search` (ids cached a day); `/tickers*` take UPPERCASE `quotes` while `/ohlcv/*` take lowercase `quote` (uppercase there returns `invalid parameters`); `/search` is canonical with a trailing slash, `/price-converter` without; `/tickers` honours an undocumented `limit` but no offset, so `get_markets` pages by slicing one cached window (cached per quote — `tickers:{quote}:{limit}` — so a `quote=` override returns that currency's numbers, not USD); the API answers HTTP 200 with `{"error": "id not found"}`/`{"error": "invalid parameters"}`, so `is_success` rejects error payloads rather than trusting the status; `percent_change_30d`/`1y` come back as literal `0` on the wire (mapped through, not a parse gap); `get_trending` is SYNTHESIZED as biggest-24h-movers (no trending endpoint), `get_global_market` zeroes `eth_dominance`/`markets` (`/global` publishes neither), and OHLCV is plan-gated (free: last 24h at `24h` granularity only — `get_historical_ticks` gives daily price/volume/market-cap back a year instead). The quota is MONTHLY (free 20k requests, no burst limit, no rate-limit header), so TTLs are long by design and the constructor makes no network calls. `get_key_info()` is pro-host only and returns `{}` without a key. Docs in `docs/spot.md` (§Data providers → CoinPaprika) + `docs/configuration.md`, example in `examples/basic/02_data_providers.py`.

- **DIA data provider** — `nexrade.DIA({})` standalone, `spot.dia` / `spot['dia_spot']` through the aggregator (registered in `_PROVIDERS`). Oracle-grade prices sourced from exchange trade data. Thin REST+GraphQL client `nexrade/api/dia/v1/market.py` over `https://api.diadata.org` (free tier, no API key, `MAINNET_URL`/`TESTNET_URL` with the testnet flag a no-op); SDK wrapper `nexrade/sdk/spot/_dia.py`. Provider-parity surface (`get_price`, `get_prices`, `get_market_data`, `get_markets`, `get_trending`, `search`) plus DIA-native (`get_quotation`, `get_quotation_by_address`, `get_price_by_address`, `get_supply`, `get_supplies`, `get_market_cap`, `get_change_24h`, `get_exchanges`, `symbols`, `blockchains`). Live-probed caveats, documented on the class: symbols are CASE-SENSITIVE and not unique (lowercase `btc` resolves to an unrelated $0.025 token — every lookup uppercases, and `get_price_by_address()` is the unambiguous path); there is no bulk quotation endpoint, so `get_markets`/`get_trending` are SYNTHESIZED from a bounded leading slice of `/v1/symbols` (one request per symbol, whole universe cached as a unit — `universe_size`, default 50) re-ranked by volume, with `rank` always 0; `volume_24h`/`change_24h` are DIA's *yesterday* figures (`PriceYesterday`/`VolumeYesterdayUSD` — no trailing-24h field exists), also exposed raw as `price_yesterday`/`volume_yesterday_usd`; `market_cap` is 0.0 in list rows (needs a per-symbol GraphQL `GetSupply`, so only `get_market_data`/`get_market_cap` pay it, as `Price × CirculatingSupply`); no OHLCV/history (`GetChart` panics server-side on free), no `get_global_market`, no pair/liquidity data. GraphQL HTTP-200 `errors` envelopes and the REST `errorcode`/`errormessage` shape are both rejected by `is_success`; supply timestamps carry nine fractional digits (truncated to microseconds before parsing). Constructor makes no network calls. Docs in `docs/spot.md` (§Data providers → DIA) + `docs/configuration.md`.

- **Bitunix USDT-M perpetual futures SDK** — new `Futures(exchanges=['bitunix'])` (`sdk/future/bitunix.py` + `api/bitunix/v1/future.py`), lazy access `nexrade.BitunixFuture` / `nexrade.bitunix_future`. Full 30-method surface over `https://fapi.bitunix.com` (differs from spot's `openapi.bitunix.com`): double SHA-256 signing (`sign = SHA256(SHA256(nonce+ts+key+query+body) + secret)`), strict depth enum clamping (1, 5, 15, 50), order placement (LIMIT/MARKET, TIF post_only/gtc/ioc/fok, reduceOnly), batch cancel (`orderList`), amend (price/qty), positions, leverage/margin settings, single/all-symbol precision with derived notional floors, normalized klines across 11 intervals (1m through 1M), funding rate, and 32 non-retryable error codes routed to `skip_message`. Verification script: `tests/manual_bitunix_future_public.py` (43 checks).

- **GateDEX (Gate Web3 perps) perpetual futures SDK** — new `Futures(exchanges=['gateperpdex'])` (`sdk/future/gateperpdex.py` + `api/gateperpdex/v1/future.py`), lazy access `nexrade.GateperpdexFuture` / `nexrade.gateperpdex_future`. Registered as `gateperpdex`, **not** `gate` — `gate` is the Gate.io CEX (`api.gateio.ws`, `/api/v4/futures/...`), a different product and host. Over `https://api.gatedex.com/api/v1/dex_futures/usdt/...`, the same Gate.io-lineage gateway as Aden (HMAC-SHA512 `KEY`/`Timestamp`/`SIGN`, bare-JSON responses, `{"label","message"}` errors). The two specs proved byte-identical — same 46 endpoints, same auth wording, and a contract feed returning the same 919 instruments — so this is a verified port of `aden.py` with only the host changed; the venue traps are therefore identical and were re-confirmed live: signed **contract-count** `size` (12 of 919 contracts are `enable_decimal` with `order_size_min: 0`, read per contract since `size == 0` means *close the position*), two-field order state (`status` + `finish_as`) via `order_state()`, market = `price "0"` + `tif ioc`, `leverage == 0` = cross (derived, no margin-mode field on `Position`), the `/dual_comp` hedge family, query-signed POSTs with empty bodies vs JSON-array batch bodies, native `PUT` amend, and `create_time_ms` that is actually seconds. `BTCUSDT` → `BTC_USDT`. Verification scripts: `tests/manual_gateperpdex_future_public.py` (140 checks), `tests/manual_gateperpdex_future_auth.py` (20/20 signed routes reach `INVALID_KEY`), `tests/manual_gateperpdex_vs_gate_signing.py` (14/14 shapes byte-identical to the Gate client). As with Aden, no test credentials are published, so authenticated paths remain documentation-derived and unexercised.

- **ApeX Omni perpetual futures SDK** — new `Futures(exchanges=['apex'])` (`sdk/future/apex.py` + `api/apex/v3/future.py`). Omni-chain USDT-margined DEX perps over `https://omni.apex.exchange/api/v1` with dual-signature auth (API key HMAC-SHA256 headers + zkLink L2 contract signatures on order bodies). Unique venue traits: `instId` uses hyphenated native symbols (`BTC-USDT` → canonical `BTCUSDT`), spot vs swap routing via the same client paths with `market_id` dispatch, and balances returned as `{token, balance, available}` dicts rather than flat envelopes. Order types include `LIMIT`, `MARKET`, `STOP_LIMIT`, `TAKE_PROFIT_LIMIT`, `TAKE_PROFIT_MARKET`; time-in-force accepts `GOOD_TIL_CANCEL`, `POST_ONLY`, `IOC`, `FOK`. 31-method `BaseFuture` interface fully satisfied; `reformat_symbol` uppercases and strips hyphens. Verification script: `tests/manual_apex_future_public.py`.

- **OrangeX perpetual futures SDK** — new `Futures(exchanges=['orangex'])` (`sdk/future/orangex.py` + `api/orangex/v1/future.py`). JSON-RPC 2.0 gateway at `https://api.orangex.com/api/v1` with OAuth2 bearer auth; every request is a POST body `{"jsonrpc":"2.0","id":N,"method":"...","params":{...}}`. Dual-symbol format: futures instrument names are `BTC-USDT-PERPETUAL` (used on the wire) while canonical API fields are `BTCUSDT` via `reformat_symbol`. Position mode is `BOTH`/`LONG`/`SHORT` via `position_side`. 31-method `BaseFuture` interface fully satisfied. Klines require authentication. Verification script: `tests/manual_orangex_future_public.py`.

- **OrangeX perpetual spot SDK** — new `Spot(exchanges=['orangex'])` (`sdk/spot/orangex.py` + `api/orangex/v1/spot.py`). Spot instrument names use `BTC-USDT-SPOT`; market data is served as a JSON-RPC 2.0 public interface, signed trades use `tick_direction` for `is_buyer_maker`. 31-method `BaseSpot` interface fully satisfied plus `get_market_trades_normalize`.

- **Blofin perpetual futures SDK** — new `Futures(exchanges=['blofin'])` (`sdk/future/blofin.py` + `api/blofin/v1/future.py`), lazy access `nexrade.BlofinFuture` / `nexrade.blofin_future`. OKX-lineage venue (spun out of OKX): REST at `https://openapi.blofin.com/api/v1/...` (demo tenant `demo-trading-openapi.blofin.com` via `testnet`), `ACCESS-KEY`/`ACCESS-PASSPHRASE`/`ACCESS-TIMESTAMP`/`ACCESS-NONCE`/`ACCESS-SIGN` headers where `sign = Base64(HMAC-SHA256(secret, requestPath + method + timestamp + timestamp + body))`, and the `{"code":"0","msg":"success","data":[...]}` envelope (code is a STRING on the wire). Symbol instIds are quote-currency perps (`BTC-USDT`, `BTC-USDC`, `BTC-USD` — no `-SWAP` suffix), canonical `BTCUSDT` ↔ native `BTC-USDT` via separator normalization; sizing is in CONTRACTS with `sizeMultiplier` = `contractValue × lotSize` in the canonical `get_precision`. OKX-shaped market data (9-field candles returned descending, books nested in `data[0]`, ticks with `side`/`ts`, `vol24h` in contracts vs `volCurrency24h` base). Order params mirror the live-validated `blofin` (orderType limit/market/trigger, `marginMode`, `positionSide` for hedged mode, `type`=post_only, `reduceOnly`, per-instId leverage); no native amend (cancel+recreate) and no cancel-all route (batch-cancel across the pending list). Verification: `tests/manual_blofin_future_public.py` — 46 live public and stubbed checks incl. a byte-level ACCESS-SIGN recomputation. Private endpoints remain unexercised (no test credentials published).

- **Gate spot order-queue transport** — new `order_transport='queue'` mode on `GateSpotSdk` (`sdk/queue/gate.py`, a `GateSpotQueueMixin`), off by default. `place_order`, `batch_place_orders`, `cancel_order` and `cancel_orders` then push a JSON envelope onto a per-account Redis list (`gate:spot:order_queue:<sha256-of-api_key>`, TTL `queue_expire`, default 60 s) instead of hitting the exchange, and return `{'queued': True, 'id': ..., 'queue_size': n}`; the 12-char uuid doubles as the client order id through the new `common.convert_to_base64_short()`. `process_queue(batch_size=20)` drains it with at-most-once semantics (rpoplpush into an inflight list, requeued if the drain dies mid-flight), grouping by currency pair and chunking at Gate's hard caps of 20 orders and 4 distinct pairs per batch, retrying `TOO_MANY_CURRENCY_PAIRS` and HTTP 429 with backoff. A per-symbol buy cap (`queue_max_buy_per_symbol`, default 6) keeps a flood of buy intents from eating a pair's whole batch allowance. Cancel results are cached 100 minutes (`gate:spot:cancel_result:<user-key>`) keyed on client order id, with `ORDER_NOT_FOUND` / `ORDER_ALREADY_CANCELLED` / `ORDER_FULLY_FILLED` treated as terminal, so a restart does not re-cancel orders that are already gone. `queue_size()` / `clear_queue()` inspect and drain the list; `order_transport='agent'` (the hosted MCP path) and the default `'rest'` are unchanged. Example: `examples/basic/14_gate_queue_transport.py`.

### Fixed

- **CoinW futures SDK — second audit against the official API docs** ([futures-trading](https://www.coinw.com/api-doc/en/futures-trading)). All 21 doc pages were walked against the implementation; four defects found, all in required methods:
  - **`get_market_trades_normalize` inverted `is_buyer_maker`.** The public trade `direction` field is the **maker** side, not the taker's — live-verified over 393 ETH prints: the direction-vs-next-move association is *negative* (up-moves follow `short` prints 44:34, down-moves follow `long` prints 53:23, chi²=13.12, p≈0.0003), which is the maker-fill signature; a taker-side field would show the opposite. A `long` print means the resting buyer was filled, so `is_buyer_maker` is `True` for `direction == 'long'`. The previous mapping handed strategy code the exact inverse of the true maker flag on every public trade. The docs label the field only "Trade direction: long, short" and give no taker/maker hint, so the finding rests on the live test — the reasoning is recorded in the method docstring to stop a future "fix" back to the intuitive reading.
  - **`modify_order` omitted the mandatory `id`.** The *Modify an Order* docs mark `id` (order id) as **true** (mandatory) alongside instrument/direction/quantity/quantityUnit/positionModel/positionType; the C# reference client never sends it. The amend body now carries it. The same docs' warning — a failed amend (insufficient size, leverage change 9081, margin-mode change 9050) **cancels** the order rather than leaving it resting — is documented on the method, and codes 9050/9081 are now classified non-retryable so the fill loops don't spin on rejections that also cancel the order.
  - **`my_position_normalize` emitted a bare `BTC` symbol.** Position rows carry no `quote` field, so the old `base + quote` reconstruction produced `BTC` instead of the unified `BTCUSDT`. The settlement currency is now parsed off `instrument` (bare base coin ⇒ USDT, `BASE_QUOTE` ⇒ that quote), yielding `BTCUSDT` / `BTCUSDC` correctly.
  - **Batch cancel exceeded the documented id cap.** `cancel_orders` / `cancel_side_orders` chunked at 50; the docs state "the list cannot contain more than 20 order IDs". Chunks are now 20.

- **Aster futures SDK order-safety audit** (`sdk/future/aster.py`) — a re-audit against the Binance-futures reference found several defects, two of which could leave duplicate live orders:
  - **`cancel_all_orders` never cancelled entry orders on flat symbols.** It built its symbol list from `my_position()` rather than open orders, so a resting order on a symbol with no position was skipped entirely — the common case — while `cancelAllOrders` was fired at every held position regardless. Now fans out over `get_open_orders({})` symbols, and returns the raw result list like `binance.py` (was a `{'status': 'ok', 'results': [...]}` wrapper).
  - **`modify_order` could place a second order when the cancel failed.** `is_success()` saw `error_message` (`{'msg': 'failed'}`) — a dict with no `error`/`code` key — and reported success, so a failed cancel fell straight through to `place_order`. `is_success` now rejects both sentinels, the cancel result is checked explicitly, and the original order is fetched **before** the cancel (it was fetched after, so the recreate raced the cancel).
  - **Reduce intent was lost in hedge mode, in two places.** `place_order` deliberately omits `reduceOnly` in dual mode and encodes the leg in `positionSide`, but `modify_order` read `order.get('reduceOnly', False)` off the response — always `False` — so a reduce order was recreated as an **increase**; `cancel_side_orders` had the same blind spot and could not match reduce orders in hedge mode at all. Both now decode the leg per position mode via a shared `_order_reduces` helper (mirroring `binance.py`).
  - **`timeInForce` was sent on MARKET orders.** It was set unconditionally in the params dict and only `price` was made conditional, so every market fill rode along with `timeInForce` — rejected outright by the Binance-lineage engine with `-1106`, and not in the error table, so `loop_order_fill` retried forever. Now nested under the LIMIT branch, matching `binance.py`.
  - **Permanent order rejections were misclassified as retryable.** `_default_handle_error` matched only two English substrings (`insufficient`, `position size`); messages get reworded across API versions, and anything unmatched came back as `error_message` so `loop_order_limit` / `loop_order_fill` spun indefinitely. Now matches the stable numeric codes (`-1013`, `-1106`, `-1111`, `-2018`, `-2019`, `-2022`, `-4061`, `-4062`, `-4131`, `-4164`, plus `-2011`/`-2013` on cancel) with the text checks kept as fallbacks. `place_order` also had its own inline `except` that bypassed the handler entirely, so none of it applied — it now routes through `log_error`.
  - **`get_precision` conflated `minQty` with `stepSize`.** Both `minStepQty` and `sizeMultiplier` were set from the LOT_SIZE `minQty` floor, so quantities were rounded on the wrong grid; `minQty` is now read separately (also exposed as `minQty`/`mintradingQty`), `maxtradingQty` comes from LOT_SIZE `maxQty` instead of always `None`, and non-`PERPETUAL` / non-`TRADING` contracts are filtered out of the contract list.
  - **`get_klines` required four positional arguments** — `get_klines('BTCUSDT')` raised `TypeError`, breaking the "public methods never raise" contract. `timeframe`/`start_time`/`end_time` now default, `limit` is clamped to 1500, and `get_kline_normalize` delegates instead of re-implementing the request.
  - **Order status lists omitted `EXPIRED_IN_MATCH`** at all five call sites, and each was spelled out inline. A status matching neither the active nor the terminal list falls through every branch, so `open_position_limit` and the fill loops would poll forever. Replaced with module-level `_ACTIVE_STATUSES` / `_TERMINAL_STATUSES` matching `binance.py`.
  - **`get_order` read the ORDER_DETAIL cache but never wrote it**, so the cache was permanently cold; it now saves with a 300 s TTL.
  - **`get_historical_position` had no `incomeType`**, so `/fapi/v3/income` returned funding fees, commissions and transfers mixed into the PnL rows. Now pins `incomeType=REALIZED_PNL` and clamps `limit` to 1000.
  - `get_price` accepted a locked book (`bid > ask`); now `bid >= ask`, consistent with `get_bid_ask` and `binance.py`.
  - `cancel_side_orders` used mutable `[]`/`{}` defaults (harmless only because both were reassigned) — now `None`, as in `binance.py`.
  - Added `get_funding_rate` / `get_funding_rate_normalize` (the API client already exposed the route), made `get_ticker_normalize` use the shared `unwrap_tickers_response`, and added `8h`/`3d` to the timeframe map.

- **WEEX `place_order` leaked `is_hedge` into the signed request body** — the signature ended in `**kwargs` while the body did `params.update(kwargs)`, shipping a nexrade-local flag on the wire. Now a named, ignored parameter matching the other ten futures SDKs.

- **WEEX `test_weex_orderbook_limit_clamps_to_15` could never pass** — its fake took `(url, params=None)` but is patched onto `get_orderbook(self, params)`, so it captured `None` for every limit value. The SDK's clamp to 15 was correct all along.

- **MEXC / Bybit futures** — more non-retryable rejections routed to `skip_message`; stray debug prints removed from the MEXC position-fill loops.

- **MEXC futures resting reduce-only order side decoding** (`sdk/future/mexc.py`) — in one-way mode, resting reduce-only orders report fill direction (e.g. side=3 with `reduceOnly=True` for a close-long order originally placed with side=4) rather than the close enum. Leg decoding now accounts for reduce intent first, preventing `cancel_side_orders(reduce=True, 'BUY')` from failing to match and leaving live orders behind.

- **Poloniex futures reported contract counts where the unified schema promises coins** (`sdk/future/poloniex.py`) — the v3 perp API reports every size in CONTRACTS (trade `qty`, candle index 5, ticker `qty`, book level sizes) while the unified schema promises base coin, and the error is not a constant factor: `ctVal` spans 0.001 (BTC) to 1000 (1000PEPE), so 24h volume was wrong by 10x-1000x in both directions. Live-verified on the wire: `qty x ctVal x px == amt` to the last decimal on trades (BCH print of 18 contracts -> 0.18 BCH -> $55.2654) and `qty x ctVal x close == amt` on candles, and a BCH top-of-book level of 322 is 3.22 BCH. `get_market_trades_normalize`, `get_kline_normalize`, `get_ticker_normalize` and `get_orderbook_normalize` now scale through a shared `_ct_val()`, which returns 1.0 for an unknown symbol (or when `create_symbol_details` was never set) rather than failing the call. `get_precision` had the same mismatch: `sizeMultiplier` carried the LOT_SIZE `lotSz` step (1 on every live contract), which claims 1 contract == 1 coin and holds only where `ctVal == 1` (UNI/APT/FIL/SUI); it now carries `ctVal`, the repo-wide "base coin per contract" meaning (Gate's `quanto_multiplier`, Bybit's contract size), so callers dividing a coin budget by it to reach `sz` stop under-sizing LTC/BCH/ETH 100x and over-sizing XRP/DOGE/TRX 100x. `maxQty` is marked (Abandoned) in the v3 docs and mirrors `limitMaxQty` live, while the caps actually enforced diverge by up to 250x (APT 4,000 market vs 1,000,000 limit), so `maxtradingQty` keeps the limit cap and a new `maxMarketQty` carries the market one for market-order sizing. A `_unified_key()` helper collapses `BTC_USDT_PERP` / `btc_usdt` / `BTCUSDT` in one place, used by both the `get_precision` lookup and every ctVal lookup.

- **`common.calculate_contract_quantity()`** — new helper turning a quote budget into a whole contract count, the inverse of `calculate_close_position_quantity`. It rounds in CONTRACT space, never in coin space: 10 USDT at 307.17 is 0.0325 BCH, which a coin-space `round(..., 0)` flattens to 0 even though it covers 3 contracts of 0.01 BCH. Decimal arithmetic avoids the float artifact where `int(0.7 / 0.1)` lands on 6 instead of 7 (SOL/AVAX/BNB/LINK all have a 0.1 contract size, so that is a real one-contract miss). `round_down=False` ceils, which is what a full close needs.

### Known issues

- **WEEX futures market data is broken live** (pre-existing, not fixed here): `is_success()` requires a `code == 0` envelope but the v2 book returns a bare `{asks, bids, timestamp}`, so `get_price` → `0`, `get_bid_ask` → `(0, 0)` and `get_orderbook[_normalize]` → `error_message`; `/capi/v2/market/deals` now answers 404. The suite misses both because its fixture returns the stale enveloped shape.

## [0.2.9] — 2026-09-15

### Added

- **Toobit USDT-M futures SDK** — new `Futures(exchanges=['toobit'])`. Full 31-method surface (`nexrade/sdk/future/toobit.py` + thin REST client `nexrade/api/toobit/v1/future.py`): market data (orderbook `b`/`a`, trades, Binance-shaped klines, 24hr/price/book tickers, funding rate, risk limits), orders (place/query/amend/cancel, batch cancel via `batchOrders` + `cancelOrderByIds`, open/history orders, user trades), positions and wallet, leverage/margin type, flash close, commission rate, today PnL. Auth is Binance-Futures-style HMAC-SHA256 over the URL-encoded query string with `X-BB-APIKEY`; signing verified wire-correct against the live API. Audit-confirmed quirks handled: the order `type` enum is only `LIMIT|STOP` — market fills travel as `type=LIMIT, priceType=MARKET`; `quantity` is an integer contract count (`contractMultiplier` exposed via `get_precision`); futures metadata lives under `exchangeInfo.contracts`, not `symbols`. Unified symbol format `BTCUSDT` → `BTC-SWAP-USDT`; `get_ticker_normalize`/`my_position_normalize`/`order_normalize` on the standard schemas.
- **Hotcoin spot SDK** — new `Spot(exchanges=['hotcoin'])`. Full method surface (`nexrade/sdk/spot/hotcoin.py` + thin REST client `nexrade/api/hotcoin/v1/spot.py`) over `https://api.hotcoinfin.com`: market data (tickers — including the double-nested single-symbol shape, candles, depth, trades), v3 balance, v1/v2 orders (place/batch/cancel/get, open + history via the exchange's own `entruts*` misspelling), match results, wallet + withdrawal endpoints. Auth is Huobi-style query signing with a Hotcoin quirk: the doc's own worked POST-order example signs the payload with `GET\n` and carries every param in the query string, so all signed requests are query-signed/query-sent; withdrawals additionally send the fund password in `XH-PASSPHRASE`. Unified symbol format `BTCUSDT` → lowercase `btcusdt`.
- **Hotcoin USDT-M perpetual futures SDK** — new `Futures(exchanges=['hotcoin'])`. Full 31-method surface (`nexrade/sdk/future/hotcoin.py` + thin REST client `nexrade/api/hotcoin/v1/future.py`) over `https://api-ct.hotcoin.fit` (live-probed: the only host that serves perpetual traffic; no separate testnet host — the flag is a no-op): market data (nav list + CoinGecko-style ticker feeds merged in `get_ticker_normalize`, depth, fills, candles, premium index, risk-limit gears — public despite the docs), orders (place/batch/cancel/batch-cancel, condition cancels, per-symbol open + history lists, order detail with per-fill records), positions (per-contract + list-all), wallet, deal record, flash close, per-side leverage, margin adjust, auto-margin setting. Auth reuses the spot Huobi-style query signing with two contract-platform divergences: the signature payload canonicalizes `api.hotcoin.top` (NOT the request host — it doesn't even resolve; kept as the `SIGN_HOST` class constant) and business params ride in an UNSIGNED JSON body. Platform quirks handled: intent is folded into the `detailSide` enum (`open_long`/`close_short`/… — no `reduceOnly`); `amount` is integer contracts (`unitAmount`/`contractMultiplier` in `get_precision`, derived `mintradeUSDT`); candle rows are `[ts, LOW, HIGH, OPEN, CLOSE, vol, quoteVol]` (non-standard l/h/o/c order — remapped); fills carry the TAKER side (verified against the book) → `is_buyer_maker`; int order statuses (0/1/2/-1); no client order ids, no amend endpoint (`modify_order` = cancel + recreate, and the fill loops track the new id), no all-symbol open-orders endpoint (`cancel_all_orders` is best-effort over position ∪ recent-deal symbols); `set_leverage` is per-side and margin-type-bound (reads `configs.type`, posts both sides). `is_success` rejects the gateway's bare `{"message": …}` 401 shape. Authenticated sign-host/sign-verb verification script: `tests/manual_hotcoin_future_auth.py`.

### Fixed — MEXC futures (full endpoint audit, live-verified)

- **`reformat_symbol()` applied at every call site** — `place_order` (and `get_funding_rate`, `set_leverage`, `modify_order`, `get_historical_position`, `get_market_trades`, `reformat_symbol` itself) sent the unified `BTCUSDT` and died on code 1001 "Contract does not exist"; MEXC contract API needs native `BTC_USDT`. `reformat_symbol` is now idempotent (already-underscored symbols pass through instead of becoming `BTC__USDT`).
- **Private POSTs 403 "Access Denied"** — MEXC's edge WAF blocks the default `python-requests` User-Agent on private *POST* endpoints only (signed GETs pass, which is why wallet reads worked while order placement mysteriously returned `None`/JSONDecodeError). Signed requests now always send `Mozilla/5.0`.
- **Numeric order `state`** — wire `state` is an int (1 pending, 2 unfilled, 3 filled, 4 canceled, 5 invalid); string comparisons in `open_position_*`/`close_position_*`/`loop_cancel`/`order_normalize` never matched, so the loops spun forever on filled orders. A single `_state_str()` map now translates once.
- **Signature desync on signed GETs** — `None` params were signed as the literal `"None"` while the wire strips them, guaranteeing a 401 for `transfer_record`/`history_positions`/`get_order_list`; the signer now drops Nones symmetrically. `get_pending_orders` rebuilt per docs (query params, explicit `page_size`, cache write, no implicit-`None` fall-through).
- **`cancel_with_external`** — docs wire format is an array of `{symbol, externalOid}` objects even for a single cancel; a bare dict is rejected. Now auto-wrapped.
- **`get_precision()` field mapping** — `pricePrecision` read `amountScale` (constant 4 — the quote-amount scale) instead of `priceScale`, so low-price contracts rounded to `0.0` (SHIB step is 1e-09). `minStepPrice` fed `priceUnit` into `format_decimal_price()` (which expects a decimals *count*), returning `10**-0.1 = 0.794` for BTC — now the raw tick size. `maxtradingQty` mapped from `maxVol × contractSize` (was always `None`). New **`allowTradingAPI`** flag from `apiAllowed` (44 contracts currently reject API orders).
- **`get_funding_rate_normalize`** — live payload key is `nextSettleTime`, not `nextCalculateTime` (next funding time was pinned to 0).
- **`is_success`** accepts int `0` as well as string `'0'` for `code` (both shapes occur on the wire). `get_order` no longer falls through to an implicit `None` on failure; `place_order` honours `config['leverage']` (fallback: last `set_leverage()`, then 4).
- **`risk_reverse`** raised `NameError` without a symbol param; **`get_historical_position`** sent non-wire params (`limit`, `productType`) — now paginates via `page_size`. All 23 client routes/verbs cross-checked against MEXC docs (cancel body = bare JSON array of ids — the only way to send).
- **`place_order` one-way side mapping (shipped v0.2.9 wrong — live-proven this run)** — MEXC's numeric `side` is *mode-independent*: `1 open-long, 2 close-short, 3 open-short, 4 close-long`. The old mapping treated one-way as `1=buy / 4=sell`, so every open-short went out as `side=4` ("close long") and was rejected with code 2009 "Position is nonexistent or closed". Opens now use `1`/`3` and closes `4`/`2` in both modes; the leg-identity caller convention (`'buy'` = long leg, `'sell'` = short leg) is unchanged.
- **Hedge-mode support** — new `config['is_hedge_mode']` (default `False` = one-way, the exchange default) plus per-call `place_order(..., is_hedge=...)` override. Hedge mode omits `reduceOnly` (documented one-way-only) and sends `positionMode: 1` explicitly. `cancel_side_orders` decodes order records by *leg* (`1/4` = long, `2/3` = short), so close-order cancels actually match the own-leg side callers pass; `modify_order` re-places close-side-aware (`reduceOnly` defaults from sides 2/4 instead of the dead `tradeSide` field).
- **`cancel_all_orders`** — `symbol` is a *required* wire key on `/private/order/cancel_all`; omitting it returns code 600 "Parameter error" (live-verified). The documented cancel-everything token is the empty string `""` — both layers now always send the key, defaulting to `''`.
- **`externalOid` 32-char cap** — the default client order ID embedded the full native symbol; contracts with names longer than 14 chars (e.g. `MEMEROBINHOOD_USDT`) overflowed the 32-char wire limit → code 2030 (live-verified). Symbol segment now capped at 14 chars: generated IDs are ≤ 32 for all 1192 live contracts (uniqueness rides on the 10-digit random suffix).

### Added — MEXC futures (live-run follow-ups)

- **Position-mode API** — `get_position_mode()` / `set_position_mode(one_way=True)` on the SDK over the new `position_mode` / `change_position_mode` client routes (`GET/POST /private/position/…`). `get_position_mode` reads the ACCOUNT's live mode (1 hedge / 2 one-way) — what MEXC actually routes orders under — instead of trusting the caller's `is_hedge_mode` config flag; `set_position_mode` documents the wire preconditions (no active orders/planned orders/unfinished positions; switching to one-way resets the risk-limit level to 1).
- **`get_precision()` rework** — `mintradeUSDT` was `minVol × contractSize`, a BASE quantity masquerading as a quote notional (callers compare `notional >= mintradeUSDT`); it is now that quantity priced in the quote coin off the ticker's `bid1` (a bare float on contract tickers — the detail payload carries no price field at all), with `0.0` staying permissive when unpriced. New `mintradingQty` (the min order in base units) and `maxPositionUSDT` (the `maxtradingQty` cap valued in quote — the old division-by-`sizeMultiplier` conversion was off by `contractSize` in both directions). Gains the spot-SDK signature: `get_precision(symbol=None, delay=999)` — a single symbol returns just that entry (unified `BTCUSDT` matched against native `BTC_USDT` keys, PRECISIONS-cache fallback), `None` returns the full map. **Output keys are the unified form with no underscore** (`BTCUSDT`, not the native `BTC_USDT`) — matching the spot SDK and every other futures SDK; callers that indexed `symbol_details['BTC_USDT']` directly must drop the underscore. Covered by three new offline tests with live-shaped payloads.
- **Four new non-retryable `place_order` skip patterns** — "exceeded the maximum number of contracts", "position is nonexistent or closed", "no position to close", "insufficient number of positions can be closed" now return `skip_message` instead of spinning in the order loops.

### Changed — futures `get_precision()` canonical struct (all 24 SDKs)

- **The MEXC-futures rework is now the futures-wide template.** Every futures SDK's `get_precision()` was ported to the canonical struct: signature `(self, symbol=None, delay=999)` (was `(self, symbol_details=None)` — the legacy pre-fetched-dict first arg is dropped; no internal or example call site used it), map keys are the **unified symbol with no separators** (`BTCUSDT`, never `BTC_USDT`/`XBTUSDTM`/`cmt_btcusdt`/`PF_XBTUSD`-only), `symbol=None` returns the full map, a single symbol returns just `{wanted: entry}`, a miss falls back to the cached PRECISIONS record and then `{}` — public methods never raise, and per-item parse failures skip instead of poisoning the map. Entry field spellings (Gate `minTradeUSDT`/`maxTradingQty`, Bybit `tickSize`/`qtyStep`, …) are preserved verbatim; only the map keys and access pattern unified. Side effects kept: Phemex `price_scale`/`qty_scale` refresh, Bitrue multiplier registry, Hyperliquid `asset_id`. Kraken double-keys linear perps (native + canonical); crypto.com/Whitebit gained an inverse-derivation fallback tail (`TAIL_REFMT`) so native-form lookups still resolve. New public `KuCoinFutureSdk.unformat_symbol()` (`XBTUSDTM` → `BTCUSDT`). `examples/basic/arbitrage_future.py` (`get_precision(delay=…)`) and `examples/basic/03_place_order.py` (single-symbol lookup) work as written for the first time.
- **Live fixes found while verifying the port keys** (all three were latent in the pre-port code too):
  - **WEEX** — the `forwardContractFlag` skip dropped every contract (live listings set the flag on all 1000, perpetuals included), so `get_precision()` always returned `{}`. Skip removed; 1000 unified `BTCUSDT`-style keys now.
  - **Phemex** — linear USDT/USDC perps moved server-side into `perpProductsV2` (type `PerpetualV2`); the old code only consulted it when `products` was empty, so `BTCUSDT` was missing entirely. Now both lists are merged with per-version field mapping (`minOrderValueRv`, decimal steps, zero scales). 159 → 1044 contracts.
  - **Whitebit** — perp market names carry only the base asset (`BTC_PERP`); derived keys are now base + `USDT` (`BTC_PERP` → `BTCUSDT`) instead of the bare `BTC`.
- **Verification**: 24/24 futures exchanges live-probed — full maps separator-free, single-symbol lookups exact (`'BTCUSDT'`, `'btc_usdt'`, and native forms all resolve), no key collisions (rows == unique keys after each exchange's own filter), offline futures suite at baseline (only the two pre-existing WEEX position-mode/orderbook failures).

## [0.2.8] — 2026-09-04



### Added

- **`order_normalize(raw)`** — every futures SDK now exposes a static method that converts exchange-specific raw order responses (from `get_order` / `open_position_fill` / `close_position_limit`) into a unified `{"orderId", "avgPrice", "status"}` dict (or `None` for non-order inputs). Each SDK maps its own key names/nesting in isolation (Bybit `result.list[0]`, OKX `data[0].ordId`, Gate flat `id`, HTX numeric status codes, GRVT `legs[0].limit_price`, …), so cross-exchange order handling no longer branches on exchange name.
- **Bybit `enable_time_sync` option** — spot/futures SDKs accept `config['enable_time_sync']=True` (default `False` = original behavior). Signed timestamps are corrected by an offset measured against the public `/v5/market/time` endpoint (`server − roundtrip_midpoint`, re-synced at most every 60 s — the `loadTimeDifference` / pybit `enable_time_sync` approach), so a drifting OS clock no longer trips retCode 10002 ("check your server timestamp or recv_window").
- **Kraken spot + futures `enable_time_sync` option** — same opt-in flag (`config['enable_time_sync']`, default `False` = original behavior). The nonce time-base is corrected by an offset measured against server time (spot: public `/0/public/Time`; futures: the `serverTime` field on a public `/derivatives/api/v3/tickers` response, since the futures host has no time endpoint), re-synced at most every 60 s, so a drifting OS clock no longer emits nonces below the last value Kraken saw (`EAPI:Invalid nonce` / `nonceBelowThreshold`). The monotonic nonce base is now computed outside the shared lock — a sync HTTP call can't serialize concurrent signed traffic; the in-lock `max()` still guarantees strict monotonicity.

### Changed

- **Symbol precision loading** — 51 SDKs now call the inherited `Base.load_symbols()` instead of assigning `self.symbol_details = self.get_precision()` inline. Idempotent, `force_reload=True` to re-fetch, failed fetches stay retryable, error sentinels coerced to `{}`. `Base.__init__` seeds `symbol_details = {}` so it's always a dict.
- **`delivery/gate` honours `create_symbol_details`** — was the only SDK without the flag. **Behaviour change:** no longer fetches contracts on construction; pass `create_symbol_details=True` or call `load_symbols()`.
- **`future/bybit.get_precision`** — requests `limit=1000` instruments so precision maps cover the full symbol set, not just the default page.
- **`future/bybit.get_positions`** — requests `limit=200` (Bybit's max page size) instead of relying on the endpoint default.

### Fixed

- **Bitfinex `10114 nonce: small` across instances** — the strictly-increasing nonce counter is now class-level shared per `api_key` (the Kraken registry pattern) instead of per-instance, so multiple SDK instances with the same credentials can no longer interleave wall-clock nonces under the last value Bitfinex accepted.
- **`future/gate.reformat_symbol`** — symbols already containing `_` are returned verbatim (preserving the caller's casing) instead of being upper-cased and stripped to canonical form.
- **Gate 401 handling** — `future/gate` and `spot/gate` now return `skip_message` (not retry) on HTTP 401 for cancel flows instead of sleeping and erroring.

## [0.2.7] — 2026-08-27

### Fixed

- **MEXC futures** — full API/SDK rebuild (host, order wire params, batch cancel, modify).
- **Hyperliquid EIP-712 auth** — proper L1-action signing with vendored msgpack; live-verified.
- **Cache-key credential leak** — raw `api_key` removed from Redis keys across 12 SDKs (32 sites); now uses sha256 `_user_key()` fingerprints.
- **Gate.io futures/delivery** — order id field, delivery modify_order, historical position kwargs fixes.
- **Bitunix spot** — authenticated calls reshaped to single-params dict contract.
- **Balance tuples** — WEEX / Backpack / Bitfinex `get_balance` returns `(total, available)`.
- **Cancel flows** — kucoin/mexc-spot/probit per-order loops; TOOBIT batched; bitget productType + clientOid routing.
- **Bid/ask guard** — `bid >= ask` rejection across 14 futures + gate delivery (was `>`).
- **Kraken** — spot reformat_symbol anchored; OHLC quote volume derived; futures orderIds comma-joined; nonce fix (class-level counter + retry on Invalid nonce).
- **Phemex spot** — per-symbol `_price_scale()` resolver replaces hardcoded scale=8.
- **Upbit spot** — market orders send volume XOR price; ticker change fraction → percent.
- **Bitmart spot** — array-ticker base/quote volume un-swapped.
- **CoinEx futures** — kline volume/value slots corrected.
- **Bybit** — spot klines use `start`/`end` ms; futures ticker pct + high/low mapping.
- **HTX** — spot klines pass `from`/`to` seconds; futures quote volume from `trade_turnover`.
- **Coinbase spot** — `get_klines` sends Unix-second integers; symbol reformat dash guard.
- **Gate** — base volume from `volume_24h_base`; delivery change_percentage no longer ×100; spot ticker keys aligned.
- **Poloniex futures** — priceChange absolute delta; percent from fraction.
- **MEXC futures** — ticker real field names; base volume = quote/last; riseFallRate fraction → percent.
- **Crypto.com spot** — ticker last/ask key mapping corrected; reformat_symbol underscore guard.
- **Order-sizing math** (`common.py`) — `qty_from_tick_size` Decimal-based; `string_leter_to_number` strips non-alpha; `insert_price_non_precision` dead branch fixed.

### Added

- **Futures `order_normalize(raw)`** — static method on all 22 futures SDKs converting exchange-specific order responses to unified `{orderId, avgPrice, status}` dict.

## [0.2.6] — 2026-08-25

### Added

- **Poloniex futures SDK** — full 3-layer integration:
  `nexrade/api/poloniex/v3/future.py` (`PoloniexFutureApi`, v3 HMAC-SHA256
  base64 signing — GET sorts query params + `signTimestamp`, POST/DELETE sign
  `requestBody={json}&signTimestamp`), `nexrade/sdk/future/poloniex.py`
  (`PoloniexFutureSdk(Base)`, ~800 lines, 31 required methods), registered in
  the Futures aggregator `_REGISTRY`. Symbols map `BTCUSDT` ↔
  `BTC_USDT_PERP`; hedge mode is config-driven
  (`is_hedge_mode`, default False) with per-order posSide derivation from
  side+reduce. Kline/trades layouts live-verified (candles are
  `[l,h,o,c,amt,qty,tC,sT,cT]`; trades carry taker `side`). Batch cancel caps
  at 10/request; modify = cancel-only (no amend endpoint).
- **Gate.io hosted-MCP order transport** (experimental) —
  `nexrade/api/gate/v4/agent.py`: minimal Streamable-HTTP MCP client for
  Gate's hosted CEX proxy (`api.gatemcp.ai/mcp/exchange`) to route order
  mutations through a separate rate-limit bucket. Order wrappers mirror
  GateSpotApi's `(self, params)` contract; NOT yet wired into the SDK.
- **Gate.io spot SDK** — `order_transport` config option (`'rest'` default,
  `'agent'` + `agent_token` to route place/cancel/batch through the hosted
  MCP transport; market-data reads always stay on REST). Replaces the
  removed Redis order-queue path (`queue_orders`, `get_queued_orders_count`,
  `process_queued_orders`, `clear_queued_orders`). `is_success` now accepts
  Gate's `batch_order_results` / `batch_cancel_results` envelopes.
- **examples/utilities/gate_mcp_rate_probe.py** — empirical probe for the MCP
  transport: `probe` mode lists order tools without placing orders; `burst`
  fires N place/cancel pairs (requires `--yes`) and A/B-compares rate-limit
  headers against raw REST.

### Fixed

- **Coinbase spot API client** — host migration: `api.coinbase.com` no longer
  serves the legacy `/products`, `/orders`, `/accounts` paths; both public
  market data and authenticated trading now live on
  `api.exchange.coinbase.com` (new `MAINNET_URL`/`TESTNET_URL`; the
  redundant `/exchange/` prefix routing is dropped). Signing fixed to match
  the wire: GET signs the urlencoded query (was manual concat), POST/DELETE
  sign compact-JSON bytes (was `str(dict)`), so signatures no longer diverge
  whenever params contain reserved characters or non-default separators.
- **Coinbase spot SDK** — `get_orders` / `get_history_orders` send repeated
  query keys correctly (`status=open&status=pending`); a dict with a list
  value was stringified as `"['open', 'pending']"` and matched no orders.
- **WEEX spot SDK** — `is_success` rejects `{'error': ...}` transport-level
  failure payloads from the API layer before the `{code, msg}` check.

### Tests

- Poloniex futures added to the parametrized live suites: kline/orderbook/
  trades/ticker normalize `_SDKS`, symbol-reformat round-trip unit tests
  (+ live canonical-symbol guard), and section 21 in `test_nexrade_future.py`
  (factory, registry, aggregator, `is_success` envelope, hedge-mode config,
  live price/tickers/instruments/orderbook). 14 poloniex tests green.

## [0.2.5] — 2026-08-21

### Added

- **Binance spot SDK** — `get_currencies` (signed
  `/sapi/v1/capital/config/getall`), cached under `STATE_CURRENCIES` with the
  `_user_key` fingerprint; wires up the previously declared-but-unimplemented
  `delays['get_currencies']` entry.
- **Bitfinex spot SDK** — `get_currencies` now joins the public
  `/v2/conf/pub:map:tx:method` and `/v2/conf/pub:info:tx:status` endpoints and
  returns `{CURRENCY: [{'method', 'deposit_enabled', 'withdraw_enabled'}, ...]}`
  — per-withdrawal-method status (note USDT is listed as `UST`). New API-client
  methods `get_tx_methods` / `get_tx_status`.
- **Coinbase spot SDK** — `get_currencies` via the public Exchange-host
  endpoint (`api.exchange.coinbase.com/currencies`) with per-network
  `supported_networks[].status`. New `EXCHANGE_MAINNET_URL` /
  `EXCHANGE_TESTNET_URL` constants and `/exchange/` path routing in
  `public_request`.
- **BingX spot SDK** — `get_currencies` (wraps `get_symbols`; BingX spot
  exposes no public coin/withdraw-status endpoint, so the symbol list is the
  currency info — same idiom as Bitrue wrapping `get_exchange_info`).
- **LBank spot SDK** — `get_currencies` via `/v2/withdrawConfigs.do`
  (per-chain `canWithDraw` flags); the API-client method previously pointed
  at the dead `/v2/supplement/currency_list.do` endpoint (404).
- **Indicators** — 8 new: `bayes_direction`, `book_trust`,
  `diminishing_returns`, `goodhart_index`, `newton_momentum`, `power_law`,
  `spoof_filter`, `zipf_law`.
- **examples/utilities/check_withdraw_enabled.py** — standalone CLI and
  importable function checking per-chain withdrawal status across 17 exchanges
  (htx, bybit, binance, mexc, okx, bitget, kucoin, coinex, gate, bitfinex,
  coinbase, bitrue, lbank, bingx, poloniex, xt, cryptocom) with fail-open
  semantics.

### Fixed

- **BingX spot SDK** — `is_success` no longer rejects enveloped dict-`data`
  responses: the orderbook unwrap turned `{code: 0, data: {symbols: [...]}}`
  into `{symbols: [...]}`, which matched no success branch, so
  `get_symbol_details` and other dict-`data` reads failed. The validator now
  checks the `code` envelope first while preserving empty-book rejection.

## [0.2.4] — 2026-08-13

### Fixed

- **All exchange SDKs** — `Base.__init_subclass__` now wraps every concrete
  `is_success` override to reject the four documented `nexrade_req` gateway
  payloads (`{"error": "timeout"}`, `{"error": "all proxy attempts failed"}`,
  `{"error": "upstream response body could not be read"}`,
  `{"error": "upstream response body exceeded limits"}`). Previously a
  handful of permissive predicates (`_coingecko`, `toobit`, `weex`, `whitebit`,
  `gate` spot/future/delivery) returned `True` for those relay failures.
  Valid exchange envelopes with non-string `error` values (e.g. Kraken's
  `{"error": [], "result": ...}` and Phemex's `{"error": null, "result": ...}`)
  are preserved.

## [0.2.3] — 2026-08-08

### Fixed

- **BingX spot SDK** — 11 fixes: idempotent `reformat_symbol`,
  `is_success` rejects error envelopes + unwraps `data`, market-trades
  limit clamped to 100, orderbook limit clamped to allowed levels
  (5/10/20/50/100/500/1000), bulk cancel slice raised to 50,
  `get_klines` / `get_history_orders` use `_to_ms`, `place_order` drops
  `price` / `timeInForce` for MARKET, retry-loop `sleep` → `sleep_custom`,
  `__init__` aligned with mexc/poloniex (create_symbol_details + eager
  get_precision).
- **Bithumb spot SDK** — HMAC-SHA512 signature rewrite, `is_success`
  rejects error envelopes, idempotent `reformat_symbol`, history-orders
  payload normalization, `__init__` aligned with mexc/poloniex.
- **Upbit spot SDK** — JWT signature rewrite (POST/DELETE bodies now
  hashed), `is_success` rejects error envelopes, idempotent
  `reformat_symbol`, market-trades limit clamped to 500, orderbook
  markets count clamped to 15, `get_kline_normalize` uses
  `datetime.fromtimestamp(..., tz=timezone.utc)`, `cancel_side_orders`
  honors `is_stop` via `sleep_custom`.
- **WEEX SDK** — removed lingering third-party references from
  docstrings; cleaned up redundant inline comments.

## [0.2.2] — 2026-08-06

### Added

- **XT.com USDⓈ-M futures SDK** ([nexrade/sdk/future/xt.py](nexrade/sdk/future/xt.py),
  [nexrade/api/xt/v4/future.py](nexrade/api/xt/v4/future.py)) — registered as
  `xt`. Two XT traits shape the implementation: order quantities are **integer
  contract counts** (one contract is `contractSize` of the base coin), and
  every order carries a mandatory `positionSide` (`LONG`/`SHORT`) with no
  `reduceOnly` flag — closing rides on the leg. XT exposes no position-mode
  switch, so `is_hedge_mode` is hardcoded `True`; `place_order` accepts
  `is_hedge` for signature parity but cannot act on it.
- **Bitrue USDⓈ-M futures SDK** ([nexrade/sdk/future/bitrue.py](nexrade/sdk/future/bitrue.py),
  [nexrade/api/bitrue/v1/future.py](nexrade/api/bitrue/v1/future.py)) —
  registered as `bitrue`. Contracts are named `E-BTC-USDT`, quantities are
  integer contract counts, and reduce-only rides on `open=CLOSE` rather than a
  flag. Bitrue's futures auth (`X-CH-APIKEY`/`X-CH-TS`/`X-CH-SIGN` over
  `ts + METHOD + path + body`) is unrelated to the existing Bitrue *spot*
  client, so it does not share signing code.

  Two API gaps are worth knowing at the call site: there is **no public
  market-trades endpoint** (`get_market_trades` falls back to the account's
  own fills and therefore needs credentials), and **no bulk ticker** — 
  `get_tickers` fans out one request per contract over a pooled session.

  The futures registry is now 20 exchanges.

### Fixed

- **Kraken futures signed every request over the wrong string**
  ([nexrade/api/kraken/v3/future.py](nexrade/api/kraken/v3/future.py)) — the
  `Authent` payload included the `/derivatives` prefix, but the signed
  `endpointPath` must not (Kraken's own reference client strips it; the docs'
  example path is `/api/v3/orderbook`). The request URL still carries the
  prefix — only the signature drops it. **Every authenticated call failed**:
  orders, cancels, positions, balances. Hard to diagnose, because Kraken
  answers a bad signature and a bad key with an identical generic
  `authenticationError`.
- **Kraken position and ticker fields silently defaulted to 0**
  ([nexrade/sdk/future/kraken.py](nexrade/sdk/future/kraken.py)):
  - `fillTime` / `lastTime` are ISO-8601 **strings**, so every position and
    ticker `timestamp` was `0`.
  - `/openpositions` returns **lowercase** symbols (`pf_xbtusd`) unlike every
    other endpoint, and `unformat_symbol` was uppercase-anchored — positions
    reported `PFXBTUSD` instead of `BTCUSDT`, matching nothing cross-exchange.
  - Ticker `high`/`low` were never mapped (Kraken uses `high24h`/`low24h`).
  - `unrealizedFunding` (accrued funding) was being reported as unrealized
    PnL; the real field is `unrealizedPnl`.
  - `notional` is now derived from `|size| * price` — Kraken publishes none.
- **WhiteBit sent an unsupported `reduceOnly` order parameter**
  ([nexrade/sdk/future/whitebit.py](nexrade/sdk/future/whitebit.py)) — the
  field appears nowhere in WhiteBit's API docs. One-way mode is the documented
  default, where a SELL simply reduces an existing long, so the closing intent
  rides on the side. `positionSide` is still sent in hedge mode, where it is
  required (error 114 otherwise).
- **WhiteBit `cancel_side_orders(reduce=True)` silently cancelled nothing** —
  the reduce filter tested `positionSide` for `LONG`/`SHORT`, but one-way mode
  reports `BOTH` on every order, so nothing ever matched and a caller closing a
  position left its resting orders in place. The filter now applies only in
  hedge mode, where the leg is actually distinguishable.
- **WhiteBit reported posted collateral as position notional** — `margin` is
  collateral, not position value (4.2 vs a real 82.50 on WhiteBit's own
  documented sample, a ~20x understatement that corrupts cross-exchange
  exposure sizing). Now derived from `|amount| * basePrice`. Position
  `timestamp` was also always `0`: `openDate`/`modifyDate` are float **seconds**
  under non-default key names.
- **KuCoin `BTCUSDT` mapped to a non-existent contract**
  ([nexrade/sdk/future/kucoin.py](nexrade/sdk/future/kucoin.py)) — KuCoin lists
  Bitcoin as **XBT**, so canonical `BTCUSDT` must become `XBTUSDTM`;
  `reformat_symbol` only appended the `M`, yielding `BTCUSDTM`. Every public
  BTC read returned nothing, silently. The mapping is anchored to the base
  asset so `AIXBTUSDT` (already XBT) and `ETHBTCUSDT` (BTC is the quote) — both
  real contracts — pass through unchanged.
- **Order states that were neither open nor terminal caused infinite polling**
  on `xt` and `bitrue` — the position-lifecycle loops neither break nor
  re-place on an unrecognised state, so a settled order was polled forever. XT
  gained `UNFINISHED` / `NOT_TRIGGERED` / `TRIGGERING` /
  `USER_REVOCATION` / `PLATFORM_REVOCATION` / `HISTORY`; Bitrue gained
  `PENDING_CREATE` / `PENDING_CANCEL`.
- **XT hourly klines returned no data** — `1h` is documented and accepted, but
  answers HTTP 200 with an empty body; `2h`/`6h`/`8h`/`3d`/`1M` are documented
  as spot-only yet work on futures. Verified live and mapped accordingly.
- **Bitrue orders omitted the required `amount` field** on `/fapi/v2/order`,
  and **`is_success` accepted the SDK's own `error_message` sentinel** as a
  success — a bare `{'msg': 'failed'}` passed the envelope-less-payload
  fallback, so `modify_order` reported success after a failed cancel and the
  lifecycle loops would spin on a dead order.

### Testing

- Test suite grows to **695 collected** (from 622). New coverage includes
  `xt` and `bitrue` across the shared kline / orderbook / trades / ticker /
  position normalize suites, symbol round-trip guards, cache-key security
  (`api_key` must never appear in a Redis key), and regression tests pinning
  each fix above to the evidence that justified it.
- **Note:** authenticated paths (order placement, cancellation, live position
  reads) are covered for request construction and sentinel behaviour only —
  they have not been exercised against a funded account. The Kraken signing
  fix in particular is verified against Kraken's published algorithm rather
  than a real authenticated round-trip.

## [0.2.1] — 2026-08-03

### Added

- **`get_close_order_side(is_long)` on `bitget`, `mexc`, and `phemex` futures
  SDKs** — returns the `side` (`'BUY'`/`'SELL'`) that a reduce-only order for
  an `is_long` position is actually stored with on that exchange. Pass the
  position's own side, the same convention `close_position_limit` /
  `close_position_market` already use.
- **`cancel_side_orders(..., reduce=True, side=...)` now accepts the position's
  leg on those three SDKs** and translates it internally, so cancel-then-close
  no longer needs per-exchange side knowledge at the call site:

  ```python
  side = "BUY" if is_long else "SELL"          # the position's own leg
  client.cancel_side_orders(symbol, True, side, [], 0, {})
  client.close_position_limit(symbol, qty, price_precision, price, is_long)
  ```

  The translation is gated on `reduce=True`, so the `reduce=False`
  (open-order) path is unchanged.

  **Scope:** these three exchanges only. They are the ones that don't follow
  the usual convention — `bitget` keeps leg identity in hedge mode
  (`tradeSide=close` carries the close intent) and flips in one-way mode;
  `mexc` keeps leg identity via `tradeSide`; `phemex` passes the leg straight
  through to `place_order`. Every other futures SDK matches `side` literally,
  so closing a long there still means passing `'SELL'`.
- **Test coverage** ([tests/test_close_order_side_future.py](tests/test_close_order_side_future.py))
  — 40 offline tests: the helper agrees with the side `close_position_limit`
  actually sends, `bitget` hedge/one-way both cancel the correct leg through
  the real matching logic, `reduce=False` never translates, and guards that
  the other 15 futures SDKs have not gained the translation while their
  callers still pass a literal close side.

### Fixed

- **`RedisCache.get_data` rejected every key stored without a TTL**
  ([nexrade/utils/redis_cache.py](nexrade/utils/redis_cache.py)) — the guard
  tested `ttl <= 0`, but Redis returns `-1` for "key exists, no expiry" and
  `-2` for "key does not exist". Any key written via
  `save_data(..., expire=None)` was stored correctly and then permanently
  unreadable, so callers saw a cache miss on every read and fell through to
  the live API. Now guards on `ttl == -2` and normalizes the reported ttl to
  `None` when there is no expiry, matching `get_all_data` and `get_ttl`.
- **Three `save_profit` tests asserted against a stale implementation** —
  `save_profit` was refactored to batch `hset`+`expire` into one pipeline, so
  spies on `redis_client.expire`/`hset` never fired: the explicit-expire and
  connection-error tests failed against correct code, and the `expire=None`
  test passed vacuously. A shared `_spy_pipeline_expire` helper now wraps the
  pipeline factory so all three assert on what is actually issued.

## [0.2.0] — 2026-07-22

### Added

- **GRVT futures SDK** — full 31-method futures implementation for
  [grvt.io](https://grvt.io) (zkSync L2 hybrid-DEX), registered in the
  `Futures` aggregator as `'grvt'`:
  - API client ([nexrade/api/grvt/v1/future.py](nexrade/api/grvt/v1/future.py)) —
    dual-host REST (market-data / trade-data / edge), session-cookie auth
    (`POST /auth/api_key/login` → `gravity` cookie + `X-Grvt-Account-Id`
    header, auto-refreshed 5 s before expiry), and **full EIP-712 order
    signing** via `eth_account` (lazy-imported, same pattern as Hyperliquid /
    Aster). Domain: `name="GRVT Exchange"`, `version="0"`,
    `chainId=325` (mainnet) / `326` (testnet).
  - SDK wrapper ([nexrade/sdk/future/grvt.py](nexrade/sdk/future/grvt.py)) —
    all `BaseFuture.REQUIRED_METHODS` plus `my_position_normalize` and
    singular `cancel_order`. Symbol mapping `BTCUSDT` ↔ `BTC_USDT_Perp`
    via `reformat_symbol` / `unformat_symbol`. One-way positions only
    (`is_hedge_mode=False`). Config credentials reuse the standard
    3-field layout: `api_key` (session login), `secret` (sub-account
    id), `passphrase` (EVM private key for EIP-712).
  - All endpoints are `POST /full/v1/*` with a JSON body; market-data
    host `market-data.grvt.io`, trade-data host `trades.grvt.io`, edge
    host `edge.grvt.io` (testnet inserts `.testnet.`).
- **GRVT coverage in every futures test suite** —
  `test_position_normalize_future`, `test_ticker_normalize_future`,
  `test_kline_normalize_future`, `test_orderbook_normalize_future`,
  `test_trades_normalize_future`, and a full §11 GRVT section in
  `test_nexrade_future` (lazy class loading, factory, registry entry,
  aggregator listing/has, symbol reformat round-trip, hedge-mode-off
  check, plus integration smoke for price/tickers/orderbook).
- **BingX restored to the remaining normalize `_SDKS` lists**
  (`test_ticker` / `test_kline` / `test_orderbook` / `test_trades`
  normalize futures) — previously only present in the position-normalize
  suite and the registry. Native symbol form is `BTC-USDT`.

## [0.1.9] — 2026-07-17

### Added

- **Unified position schema + normalization helpers**
  ([nexrade/utils/normalize.py](nexrade/utils/normalize.py)) —
  `normalize_position_record()` converts one raw exchange position dict into the
  canonical `_UNIFIED_POSITION_KEYS` shape (`symbol`, `side`, `positionSide`,
  `contracts`, `entryPrice`, `markPrice`, `leverage`, `unrealizedPnl`,
  `liquidationPrice`, `notional`, `marginMode`, `timestamp`). Side is canonical
  `long`/`short` — derived from an explicit side field or the sign of the size,
  with `contracts` always the unsigned magnitude. `unwrap_positions_response()`
  pulls the positions list out of a wrapped envelope (mirrors
  `unwrap_tickers_response`). Both are exposed as `Base` staticmethods.
- **`my_position_normalize(delay=-1)` on all 17 futures SDKs** (`aster`,
  `binance`, `bingx`, `bitget`, `bitmart`, `bybit`, `coinex`, `cryptocom`,
  `gate`, `htx`, `hyperliquid`, `kraken`, `kucoin`, `mexc`, `okx`, `phemex`,
  `whitebit`) — returns open positions in the unified schema, empty list on
  error or no positions. Each SDK maps its exchange-specific field names,
  side encodings, and margin-mode values through the shared helper.
- **`Futures.all_positions_normalize(candidates=None)` aggregator**
  ([nexrade/sdk/future/nexrade.py](nexrade/sdk/future/nexrade.py)) — returns
  `{exchange: [normalized_position, ...]}` in parallel across authenticated
  exchanges that expose `my_position_normalize`.
- **Position-normalization test suite**
  ([tests/test_position_normalize_future.py](tests/test_position_normalize_future.py)).

## [0.1.8] — 2026-07-16

### Fixed

- **`cancel_all_orders` corrected across 6 futures SDKs** where the raw call
  either errored or silently cancelled nothing:
  - `binance` — `DELETE /fapi/v1/allOpenOrders` requires a `symbol`; now fans
    out across every symbol that has an open order so the call still cancels
    account-wide.
  - `bybit` — V5 `category=linear` requires one of `symbol`/`baseCoin`/
    `settleCoin`; now sends `settleCoin='USDT'` (was erroring 10001).
  - `okx` — replaced the empty `batch_cancel_order({})` (a no-op) with a real
    fan-out over pending orders, chunked at 20 per request per the docs.
  - `phemex` — dropped the bogus `{'symbol': 'all'}` param.
  - `whitebit` — now calls the new `cancel_all_orders` endpoint with
    `type=['futures']` instead of `cancel_order({})`.
  - `kraken` — `cancel_orders(symbol, orderId, clientOid)` now cancels only the
    listed orders individually instead of wiping every order on the symbol; the
    account-wide behavior moved to `cancel_all_orders()`.
- **New API endpoint** `WhiteBitFutureApi.cancel_all_orders`
  (`POST /api/v4/order/cancel/all`).
- **Cancel-by-client-id used the wrong field on 3 exchanges** — `bitget`
  (`clientOid`, not `orderId`), `cryptocom` (`orig_client_oid`), and `whitebit`
  `get_order` now resolves by scanning open orders then executed history.
- **Hyperliquid**:
  - `get_positions` / `get_wallet_balance` now use `clearinghouseState`
    (the deprecated `userState` alias was returning stale/empty summaries).
  - `get_open_orders` uses `frontendOpenOrders` so `reduceOnly`/`cloid` are
    present for `get_order`/`cancel_side_orders`.
  - `modify_order` preserves the existing order's side and `reduceOnly` instead
    of hardcoding `is_buy=True`/`reduce_only=False` (which flipped a reduce-only
    SELL close into an opening BUY).
  - `cancel_side_orders` maps Hyperliquid's `B`/`A` side codes to `BUY`/`SELL`.
  - precision derived as `MAX_DECIMALS(6) - szDecimals` since `universe` entries
    expose no `tickSize`/`minSize`.
- **Kline / interval fixes**:
  - `bingx` API kline path corrected to `/openApi/swap/v2/quote/klines`.
  - `gate` futures klines now send named intervals (`1h`,`4h`,`8h`,`1d`,`1w`)
    instead of rejected minute strings like `120m`/`240m`.
  - `htx` `_TIMEFRAME_MAP` pruned to periods HTX actually supports (removed
    `3m`/`2h`/`6h`/`12h`); `loop_cancel` terminal states fixed to `{5,6,7}`
    (status 4 is partial-filled and still open).
  - `whitebit` klines convert `start`/`end` to seconds and omit them when unset.
- **Ticker / OHLCV normalization fixes** — `gate` change-percent no longer
  double-scaled; `coinex`, `cryptocom`, `kraken`, `okx` volume/price field
  mappings corrected (base vs quote volume, bid/ask/last single-letter fields,
  OKX `volCcy` base-volume convention).
- **`gate` futures trades** derive taker side from the sign of `size` (public
  trades carry no `side` field).
- **`bitget` `modify_order`** auto-generates `newClientOid` when omitted (Bitget
  requires it on every call).
- **`binance` `set_leverage`** no longer special-cases `-4046`.
- **`aster`** reads the futures `NOTIONAL`/`notional` min-notional field.
- **`coinex`** finished-position query now forwards `end_time`.
- **`kucoin`** position-history `from`/`to` sent in milliseconds.
- **`phemex`** orderbook/trade price scale defaults to `0` (PerpetualV2
  USDT-margined contracts report plain decimals, not legacy Ep-scaling).

## [0.1.7] — 2026-07-15

### Added

- **Configurable `is_hedge_mode` across 13 futures SDKs** (`aster`, `binance`, `bingx`, `bitget`, `bybit`, `coinex`, `cryptocom`, `gate`, `htx`, `kucoin`, `okx`, `phemex`, `whitebit`) — previously hardcoded per-exchange (some defaulted `True`, some `False`, inconsistently), now reads `config.get('is_hedge_mode', False)` so callers can opt in per-instance. `hyperliquid` stays hardcoded `False` — the exchange has no hedge mode (`clearinghouseState` always reports `{"type": "oneWay"}`).
- **`place_order(..., is_hedge=None)` per-call override** — every affected SDK now accepts an explicit `is_hedge` argument that falls back to `self.is_hedge_mode` when omitted, so hedge/one-way can be mixed per-call without reconstructing the client.
- **`CoinexFutureApi.close_position`** ([nexrade/api/coinex/v2/future.py](nexrade/api/coinex/v2/future.py)) — new `POST /v2/futures/close-position` endpoint wrapper.

### Fixed

- **Hedge-mode position-side params were missing or wrong on 9 exchanges.** Each futures SDK now builds the exchange-correct field for its hedge-mode API instead of relying on `reduceOnly` alone (which several exchanges reject once hedge mode is active):
  - `bitget` — `side` no longer conflated with `tradeSide`; hedge mode now sends leg-identity `side` + `tradeSide=open/close`, one-way mode flips `side` to the literal closing action instead.
  - `bybit` — `positionIdx` (1=long, 2=short) computed from `side`/`reduce` instead of hardcoded `0`; `reduceOnly` is now only sent in one-way mode.
  - `htx` — `offset` is `open`/`close` in hedge mode, `both` + `reduce_only` in one-way mode (previously always sent `offset` regardless of mode).
  - `kucoin` — `positionSide` (LONG/SHORT) added for hedge mode per KuCoin's `positionSide/dual` docs; removed unconditional `closeOrder` field that had no effect in one-way mode.
  - `whitebit` — `positionSide` added for hedge mode (WhiteBit error 114 without it); `reduceOnly` moved to the one-way-only branch.
  - `aster`, `binance`, `bingx` — same `positionSide` LONG/SHORT derivation as bitget/bybit, gated on the new configurable `is_hedge_mode`.
  - `okx`, `phemex` — `is_hedge` call-site override wired to `self.is_hedge_mode` instead of being hardcoded to check both flags redundantly.
- **crypto.com `POST_ONLY`/`REDUCE_ONLY` now sent as `exec_inst` array entries** ([nexrade/sdk/future/cryptocom.py](nexrade/sdk/future/cryptocom.py)) — previously `reduce_only`/`post_only` were sent as separate top-level fields, which crypto.com's futures order endpoint does not recognize; both belong inside `exec_inst`.

## [0.1.6] — 2026-07-13

### Added

- **`Base.gc_collect(force=False)` classmethod** ([nexrade/sdk/base.py](/nexrade/sdk/base.py)) — rate-limited `gc.collect()` helper with a 60 s cooldown. Walking the full object graph on a multi-GB worker process can take 50-300 ms, so a per-call `gc.collect()` on a hot path (per-message, per-tick) would stall the process. This helper lets low-frequency callers (UI `QTimer` ticks, periodic worker-loop calls) reclaim the heap without paying collection cost on every message. Pass `force=True` to bypass the cooldown. Returns `True` when a collection actually ran, `False` when skipped.
- **`Spot` aggregator `skip_exchanges` / `skip_exchange` config** ([nexrade/sdk/spot/nexrade.py](/nexrade/sdk/spot/nexrade.py)) — exclude specific exchanges after resolution. Accepts a list or a single string (`skip_exchange` is the singular alias). Default skip list is `['ascendex']` because AscendEX spot is shut down; loading it via `exchanges='all'` only produced noisy init/API failures. Pass `skip_exchanges=[]` to opt back in explicitly. Normalizes scalars, lists, and `'gate_spot'`-style aliases through `_as_list` + `_resolve` before filtering.

### Fixed

- **Tests for skip-exchanges behavior** ([tests/test_nexrade_spot.py](/tests/test_nexrade_spot.py)) — coverage for the default AscendEX skip, the list-form `skip_exchanges`, and the singular `skip_exchange` alias + opt-in (`skip_exchanges=[]`) path.

## [0.1.5] — 2026-07-05

### Added

- **`testnet` config parameter across all 50 SDKs** (18 future + 32 spot) — single `testnet=True` config flag routes both `session_auth` and `session_unauth` to the exchange's testnet endpoint. Exchanges without a real testnet accept the flag as a no-op for config consistency.
  - Spot + Futures aggregator both support it: `nexrade.Spot({"testnet": True})` / `nexrade.Futures({"testnet": True})`
  - 8 exchanges have real testnets (Binance, Bybit, Coinbase, Gate, KuCoin, Phemex, Kraken, Hyperliquid); remaining 42 use the same URL.
- **Hyperliquid futures SDK** (`nexrade.Hyperliquid` / `nexrade.hyperliquid`) — decentralized perpetuals, EIP-712 signing with Ethereum wallet, numeric asset IDs, 231 perpetual contracts, public recent-trades via `{"type": "recentTrades", "coin": <symbol>}`.
- **Aster futures SDK** (`nexrade.Aster` / `nexrade.aster`) — decentralized perpetuals, EIP-712 signing with 3-part auth (user address + signer address + private key), microsecond-precision monotonic nonces, thread-safe nonce generation, 518 contracts.
- **`eth_account>=0.13.0`** as a required dependency in `pyproject.toml` (needed by Hyperliquid and Aster for signing).

### Changed

- **`docs/configuration.md`** — "Where's the testnet config?" section rewritten. New `testnet=True` config pattern documented with exchange support matrix; legacy URL-override approach kept for edge cases.
- **`README.md`** — `Supported exchanges` table updated. Hyperliquid and Aster added as `Futures In Progress`.

### Security

- **Hyperliquid kline fixed** — SDK now defaults to `start = now - limit × tf_ms, end = now` when no `startTime`/`endTime` is passed. Previously the API rejected the request with 422 "Failed to deserialize" because Hyperliquid requires `startTime`/`endTime` as integers (sentinel value `0` is treated as open-ended).
- **`pyureq.Session()` for authenticated requests** — Hyperliquid and Aster API clients now mirror the Gate.io pattern: `self.scraping` is the configurable session for public endpoints; `self.session` (a `pyureq.Session`) is the dedicated session for authenticated endpoints. Keeps TLS fingerprint / connection-pool behaviour consistent across the SDK.
- **Lazy `eth_account` imports** in Hyperliquid and Aster — `from eth_account import …` moved inside `__init__` and the `_sign_*` methods. The modules import cleanly even on systems that don't have `eth_account` installed (it's still a required install, but the import doesn't fail at module load).

### Fixed

- **Hyperliquid `get_trades`** — original code requested `type: "trades"` which the API rejects with 422. Fix uses the undocumented-but-real `type: "recentTrades"` request type, which returns up to ~10 recent trades per call with full fields (`coin`, `side`, `px`, `sz`, `time`, `hash`, `tid`, `users`).
- **Spot testnet forwarding in `bingx.py`, `bithumb.py`, `coinbase.py`** — these SDK wrappers were already passing `testnet=self.testnet` to their API clients but never defined `self.testnet` itself, causing `NameError` whenever anyone instantiated them. Added `self.testnet = config.get('testnet', False)` to each.
- **Missing testnet on legacy + niche clients** — `bitget/v1/future.py`, `whitebit/v4/spot.py`, and `xt/v4/spot.py` brought up to par with the rest.

## [0.1.3] — 2026-07-04

### Fixed (Coinbase spot SDK)

- **`get_price` / `get_bid_ask` duplicated order-book fetch** — `get_price` now delegates to `get_bid_ask` with a stale-cache fallback.

## [0.1.2] — 2026-07-03

### Security (0.1.2 release — cache-key hardening)

- **ORDER_DETAIL cache-key collision across accounts** — 12 future SDKs (`binance`, `bitget`, `bitmart`, `bybit`, `coinex`, `cryptocom`, `htx`, `kucoin`, `mexc`, `okx`, `phemex`, `whitebit`) cached order lookups using `self._cache_key(), orderId or clientOid` as the suffix, so two users querying the same order ID shared the cache entry — leaking order details (price, qty, status) across accounts. Wrapped each call with `self._user_key(...)` to scope by API-key fingerprint. `bingx` and `gate` were already correct.
- **ORDER_DETAIL cache writes were never persisted** — same 12 SDKs read from `ORDER_DETAIL` cache but never wrote back, so `delay` caching was effectively a no-op for `get_order` (every call hit the API). Added `save_data(...)` (TTL 300, same account-scoped key) inside the `is_success` branch in each SDK. `coinex` correctly gets two writes — one per branch (`orderId` and `clientOid` paths).
- **`_user_key` hash widened from 48 to 64 bits** ([nexrade/sdk/base.py:61](/nexrade/sdk/base.py)). `SHA256(api_key)[:12]` (hex) gave a 48-bit tag where a birthday attack reaches ~50% collision odds near 16M API keys — sufficient to mount a cache-poisoning attack against a shared Redis. Widened to `[:16]` (16 hex chars, 64 bits). Tests in [tests/test_cache_isolation.py](/tests/test_cache_isolation.py) and [tests/test_cache_isolation_integration.py](/tests/test_cache_isolation_integration.py) updated to match.

### Added

- **VWMA (Volume Weighted Moving Average)** — rolling volume-weighted price average that gives more weight to high-volume periods. Unlike VWAP which resets per session, VWMA is a continuous rolling window (like SMA/EMA but volume-weighted). Useful for identifying institutional accumulation/distribution zones.
- **EMV (Ease of Movement)** — relates price change to volume, showing how easily price moves up or down. High positive values indicate price rising easily (low volume needed), negative values indicate selling pressure. Includes 14-period SMA smoothing and signal interpretation (bullish/bearish/neutral with strength classification).

### Security

- **M3 fix — `RedisCache.get_dict` silent read failures** ([nexrade/utils/redis_cache.py:502](/nexrade/utils/redis_cache.py)): the read path used to call `json.loads(v)` on raw `bytes` returned by redis-py, returning `{bytes: dict}` instead of `{str: dict}`. Three silent failure modes were masked: `result.get('STR_KEY')` returned `None`, the symbol filter compared `b'SYM' == 'SYM'` (always False), and `in` for str keys returned False. Fix decodes both keys and values to str before `json.loads`. **Breaking** for any caller that was relying on bytes keys (none in the test suite).

- **`_safe_dumps` now coerces `Decimal` and `datetime`** in addition to overflowing integers. orjson natively rejects both types; the fallback path previously only handled int64 overflow. Decimal→float (precision preserved for small values), datetime→ISO-8601 string. Custom unsupported types still raise TypeError (no silent corruption).

### Changed

- **Test default flipped** ([tests/conftest.py](/tests/conftest.py), [pyproject.toml:53-62](/pyproject.toml)). Integration tests now run **by default** against live exchanges; pass `--skip-integration` for offline-only runs. A fresh `pytest` is now the strongest possible smoke test for the multi-exchange SDK.

### Fixed

- Typo `cance_orders` → `cancel_orders` in `MexcFutureSdk`, `KuCoinFutureSdk`, `PhemexFutureSdk`, and `GateDeliverySdk`. All call sites + error-message strings updated.
- Typo `muilt_place_order` → `multi_place_order` and `get_all_order` → `get_all_orders` in legacy `nexrade/api/mexc/v2/spot.py` (call site in `test.py` updated).
- StochasticRSI O(n²) inner scan replaced with O(1) `ts_to_idx` dict lookup ([nexrade/indicators/stochastic_rsi.py:167-174](/nexrade/indicators/stochastic_rsi.py)).
- Removed unused `lru_cache` import from [nexrade/utils/config_reader.py:6](/nexrade/utils/config_reader.py).
- `nexrade.utils.req.client` renamed to `nexrade.utils.req.http` (cleaner factory name). `client` kept as an alias for backward compatibility. Both `http` and `Client` exposed on `nexrade.*` top level.
- Indicator count corrected across README, CHANGELOG, docs/indicators.md: was 52 in some places, 49 in others. Real count is **57** (BollingerBandsDerived, ConnorsRSI, and ZScore were missing from earlier docs; VWMA and EMV added in this release).

## [0.1.1] — 2026-06-27

### Security

- **Defense-in-depth redaction** added in `Base.log_error` ([nexrade/sdk/base.py:79-108](/nexrade/sdk/base.py)): `Base.redact_sensitive(obj)` recursively replaces values of any key matching `secret|signature|api_key|access_key|token|passphrase|password` (case-insensitive) with `'***'`. Applied inside `Base.log_error` *before* `params` reach `handle_error`. The default `is_show_error=True` still prints a message, but the redacted `params` are now safe to display.
- **`is_show_error` default remains `True`** — the CHANGELOG originally claimed this was flipped to `False`, but the codebase still defaults to `True`. The redaction above is the mitigation; noisy-by-default logs are still gated by passing `is_show_error=False` explicitly. (No behaviour change in this release.)
- **Cache-key API-key leak** — every `print(f"...: {e}")` call in `nexrade/utils/redis_cache.py` previously emitted the full Redis key on failure, and SDKs build keys like `f"{token}-{self.api_key}"`. The `_user_key` sha256-fingerprint helper addresses this for cache keys built via the SDK path; redis-py error logging is unchanged.

### Changed

- **`Spot` / `Futures` aggregators now hoist a single `ThreadPoolExecutor`** ([nexrade/sdk/spot/nexrade.py](/nexrade/sdk/spot/nexrade.py), [nexrade/sdk/future/nexrade.py](/nexrade/sdk/future/nexrade.py)). Previously every call to `all_prices`, `best_ask`, `best_bid`, `all_balances`, `total_usdt`, `all_positions` allocated and tore down a thread pool (60+ creations per minute for a hot bot). The new executor is created once in `__init__`, sized from the new `max_workers` config knob (default `min(32, (os.cpu_count() or 4) * 4)`), shut down via `atexit`, and explicitly closeable via `Spot.close()` / `Futures.close()`.

### Documentation

- **README split into four navigable docs.** The single 756-line `README.md` has been broken up by surface area:
  - `README.md` (239 lines) — pitch, feature comparison, requirements, install, verify-it-works, single-exchange + multi-exchange spot + multi-exchange futures quick start, architecture diagram, and the full 24-exchange × 3-market-type supported-exchanges matrix.
  - `docs/spot.md` — spot trading surface: single exchange + `Spot` aggregator, symbol format, per-method reference tables (market data / account / orders / utilities / extended), data providers (CoinGecko, CoinMarketCap), WebSocket recipe, spot examples (DCA, arbitrage, grid).
  - `docs/future.md` — futures trading surface: single future exchange + `Futures` aggregator, position lifecycle helpers (`set_leverage`, `open_position_limit/fill`, `close_position_limit/fill`, `loop_order_limit/fill`, `cancel_side_orders`), `all_positions` cross-exchange helper, delivery SDK note, futures example (arbitrage).
  - `docs/indicators.md` — 57-indicator TA library reference: import pattern, uniform `calculate` / `calculate_single` API, kline/orderbook/trade input examples, full class list across all three input families.
  - `docs/configuration.md` — shared cross-cutting concerns: `BOT_ACCOUNT` env loading, `nexrade_req` rate-limit bypass, error handling (`handle_error` callback), Redis caching (TTLs, `delays`, `delay=0`), development & tests, shared troubleshooting (Redis silent-disable, testnet URL override, rate limits, error silencing).
- **Supported-exchanges matrix moved into `README.md`** (where it was originally) as the single source of truth. `docs/spot.md` and `docs/future.md` now reference it via cross-doc anchor instead of duplicating it.
- **Removed `docs/NEW_INDICATORS.md`** — a 424-line legacy indicator draft superseded by `docs/indicators.md`.

### Housekeeping

- Build-time-only documentation (release checklists, contributor notes) moved under `docs/internal/` and excluded from the sdist.
- `.gitignore` expanded to exclude build artifacts (`build/`, `dist/`, `*.egg-info/`) and local tooling state.
- `MANIFEST.in` now ships only `README.md` and `LICENSE` at the package root; all other root-level `.md` files are excluded.
- `pyproject.toml` adds `[tool.pytest.ini_options]` markers config (`integration`) and `testpaths = ["tests"]`.
- `tests/conftest.py` added — integration tests are skipped by default and only run when `--run-integration` is passed to `pytest`.

  **Note**: in v0.1.1 the default was flipped — integration tests now **run by default** (verifying live connectivity is the library's core value), and offline-only runs opt out with `--skip-integration`. The `--run-integration` flag was removed.

## [0.1.0] — 2026-06-21

### Added
- Initial public release.
- Spot aggregator covering 27 exchanges (Binance, Bybit, MEXC, Gate, KuCoin, OKX, Bitget, HTX, Kraken, BingX, Bitrue, Poloniex, Coinbase, Crypto.com, WhiteBIT, AscendEX, Phemex, Bithumb, Upbit, Backpack, Bitfinex, XT, Bitunix, LBank, Pionex, Toobit, CoinEx).
- Futures aggregator covering 14 exchanges (Binance, Bybit, Gate, MEXC, OKX, Bitget, HTX, KuCoin, Kraken, Bitmart, CoinEx, Crypto.com, Phemex, WhiteBIT) — beta.
- Data providers: CoinGecko, CoinMarketCap.
- 49 technical indicators (EMA, RSI, MACD, BB, ATR, ADX, Ichimoku, VWAP, …).
- Redis-backed caching with orjson serialization (with `_safe_dumps` fallback for `>2**63` integers from HTX-class exchanges).
- Lazy-loaded exchange registry via `__getattr__`.
- Configurable error handling via `handle_error` callback.

## [0.0.1] — 2025-06-06

### Added
- **First versioned release of `nexrade`, extracted from the in-house trading tool.** Internal trading scripts were cloned out and refactored into a reusable, installable Python library — the same code that powers the in-house bots is now usable from any third-party project via `pip install nexrade`.
- **Multi-exchange spot architecture.** Per-exchange SDKs in `sdk/spot/` (one file per exchange) implementing a common, normalized interface. New exchanges can be added by dropping a single file into the directory.
- **`Spot` aggregator for one-config-multi-exchange trading.** Loads multiple exchanges from a single dict, resolves credentials automatically from the `BOT_ACCOUNT` env var (with `account_map` for per-exchange overrides and a configurable prefix), and exposes cross-exchange helpers (`all_prices`, `best_ask`, `best_bid`, `all_balances`, `total_usdt`) that fan out in parallel via a shared thread pool.
- **Unified `BTCUSDT` symbol format.** Each SDK has an internal `reformat_symbol()` so callers always pass `BTCUSDT` regardless of the exchange's native convention (`BTC_USDT`, `BTC-USDT`, `btcusdt`, `XBTUSDT`, …). Auto-conversion supports `USDT`, `USDC`, `BTC`, `ETH`, `USD`, `TRY` quote assets.
- **Initial technical-indicator library.** Plain Python list/dict inputs (no pandas required), uniform `calculate()` / `calculate_single()` API, never raises on bad input. Initial kline-based set covers the common ground: moving averages (EMA, SMA, WMA, Hull), momentum oscillators (RSI, Stochastic, MACD, CCI, WilliamsR, ADX), volatility bands (BollingerBands, KeltnerChannels, DonchianChannels, ATR), volume (OBV, VWAP, AccumulationDistribution, ChaikinMoneyFlow), and trend (IchimokuCloud, Supertrend, ParabolicSAR, Aroon, VortexIndicator).
- **Redis-backed caching.** Orderbooks, tickers, balances, open orders, and klines are cached with per-method TTLs. Keys are namespaced per-exchange and per-account (`{type}:{exchange-market}:{rest}`), so multiple bots share one Redis without collision. Cache is optional — nexrade silently falls back to live calls if Redis is unreachable.
- **`nexrade_req` rate-limit bypass for public endpoints.** All public HTTP calls route through `nexrade_req.Client` (when passed via the `scraping` config key), so high-frequency bots don't get throttled or banned by exchange public endpoints.
- **`handle_error` callback for centralized, safe error recovery.** Every SDK method returns a safe sentinel value (`0`, `(0, 0)`, `{"msg": "skip"}`, …) on failure instead of raising. The callback is overridable per-instance and accepts the failing method name, exception, and call params. Default handler also logs the error (with `is_show_error` toggle) and applies a randomized backoff sleep (`error_waiting`) to avoid hot-looping on transient failures.
- **Data providers as first-class citizens.** `nexrade.Coingecko` and `nexrade.CoinMarketCap` ship alongside the exchange SDKs and are also accessible via `spot.coingecko` / `spot.coinmarketcap` — useful for cross-checking prices or aggregating market data without touching trading endpoints.
- **Lazy exchange registry via `__getattr__`.** `nexrade.Binance`, `nexrade.binance`, and the factory `nexrade.exchange("binance", …)` all work without paying import cost for every exchange's API module. Once resolved, the class is cached in `globals()`.
- **MIT license** — open-sourced under the same terms used for the rest of the public `nexrade` project.