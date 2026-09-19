# Changelog

All notable changes to **nexrade** are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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