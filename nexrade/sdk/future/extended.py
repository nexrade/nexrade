"""Extended Exchange perpetual-futures SDK.

Extended (``https://extended.exchange``) is a self-custody perps DEX built by
an ex-Revolut team and settled **on-chain on Starknet**. REST lives at
``https://api.starknet.extended.exchange/api/v1`` (Sepolia host for testnet) and
uses one envelope everywhere::

    {"status": "OK",    "data": ...}
    {"status": "ERROR", "error": {"code": "NOT_FOUND", "message": "..."}}

Things that bite, all read off the live API:

* **Symbols are ``BASE-USD``, not ``BASE-USDT``.** Every perpetual is quoted in
  USDC collateral (``collateralAssetName`` is ``USD`` on every one of them) and
  carries a dash: ``BTC-USD``, ``ETH-USD``. :meth:`reformat_symbol` maps the
  caller's ``BTCUSDT`` onto ``BTC-USD``. There is no ``-SWAP``/``M`` suffix.
  Spot markets (``BTCSPOT-USD``/``ETHSPOT-USD``/``USDTSPOT-USD``) share
  the namespace and are filtered out of precision/tickers.
* **Many listings have names that no regex can invert** (82 of 417 perpetuals
  at time of writing) — the equity rows ``IREN_24_5-USD`` / ``AAPL_24_5-USD``
  and the lowercase k-prefixes ``kNOT-USD``. Stripping separators
  gives a *unified* key (``IREN245USDT``) that no positional rule maps back, so
  :meth:`reformat_symbol` resolves through an alias table built from the
  markets feed and only falls back to the ``BASE-USDT -> BASE-USD`` rule.
* **Auth is header-only for reads.** ``X-Api-Key`` and nothing else — there is
  no HMAC anywhere in this SDK. Writes additionally need a Starknet SNIP-12
  signature over a StarkEx ``Order`` settlement (SNIP-12 rev-2, Poseidon-
  hashed), produced by ``starknet-py`` (lazy-imported; see
  :mod:`nexrade.api.extended.v1.future`). Without a Stark key configured,
  order methods log and return ``skip_message`` rather than raising.
* **The order ``id`` is client-assigned and echoed as ``externalId``.** The
  default is the decimal StarkEx settlement hash, which is what the reference
  SDK sends; it is NOT part of the signed payload, so any stable string works.
  ``data.id`` on the response is the exchange's own numeric id — that is what
  ``DELETE /user/order/{id}`` wants.
* **There are no real market orders.** ``type: "MARKET"`` still needs a
  ``price``, and the exchange runs it as a limit IOC that must cross. Prices
  are bounded by the mark price: limits by ``tradingConfig.limitPriceCap`` /
  ``limitPriceFloor`` (5-10%), market orders by a flat 5%. The UI's own choice
  is a 1.5% crossing buffer, which is what :meth:`place_order` uses.
* **Fee and expiry are mandatory** on every order. Fee is the max rate in
  decimal (``"0.00025"``), read from ``GET /user/fees``; use the maker rate
  for post-only and the taker rate otherwise. ``expiryEpochMillis`` caps at 90
  days (28 on testnet) and the *signed* settlement expiry is that plus 14 days.
* **Most markets are RFQ** (339 of 422 at time of writing) and RFQ markets
  MUST be sent to ``POST /user/order/rfq``, not ``/user/order`` — mixing them
  is rejected with ``ActionNotAllowed``. :meth:`place_order` routes on the
  ``isRfq`` flag for you. RFQ orders are also rate-limited to 1 req/s.
* **Amend is native.** ``POST /user/order`` with ``cancelId`` set replaces an
  open order (matched on ``externalId``, not the numeric id).
* **Candle intervals are ISO-8601 durations** (``PT1M``, ``PT4H``, ``PT24H``,
  ``P7D``, ``P30D``); ``interval`` AND ``limit`` are both mandatory or the route
  400s. ``3m`` and ``6h`` return 200 with an empty list and are refused here.
  Candles come back DESCENDING as dicts ``{o,l,h,c,v,T}``; only the ``trades``
  type carries ``v``.
* **Trades use single-letter keys**: ``i`` id, ``m`` market, ``S`` taker side,
  ``tT`` trade type, ``T`` ts, ``p`` price, ``q`` qty.
* **Orderbook sides are ``bid``/``ask``** (singular) as objects of
  ``{price, qty}`` — not ``bids``/``asks`` as ``[price, qty]`` pairs.
* **No tickers route.** 24h stats ride along on ``GET /info/markets`` inside
  each market's ``marketStats``; :meth:`get_tickers` projects them out.
* **Precision comes from ``tradingConfig``**: ``minPriceChange`` is the price
  tick, ``minOrderSizeChange`` the qty step, ``minOrderSize`` the minimum.
  ``assetPrecision`` duplicates the qty step's decimal count but is NOT the
  price precision (BTC ticks in whole dollars at ``assetPrecision`` 5).
* ``GET /user/balance`` 404s when the account holds nothing — treated as an
  empty wallet, not an error.
"""

import os
import sys
import random
import re
from pathlib import Path
from time import sleep
from typing import Any, Dict
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from math import isfinite

import requests

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.extended import ExtendedFutureApi
from nexrade.api.extended.v1.future import (
    STARK_DOMAIN_MAINNET,
    STARK_DOMAIN_TESTNET,
    build_order_settlement,
    generate_nonce,
)
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> Extended candle ``interval``. The parameter is
# an ISO-8601 duration, and the ISO spelling is the only one that works for
# every interval: `1h`/`PT1H`, `1m`/`PT1M` and `1d`/`PT24H` are interchangeable
# (verified live), but the weekly and monthly bars answer HTTP 500 in the plain
# spelling and only resolve as `P7D`/`P30D`.
#
# `3m` and `6h` are absent deliberately. The venue accepts neither spelling and
# returns HTTP 200 with an EMPTY list — a silent "no bars" a bot would read as
# a quiet market rather than an unsupported interval, so the guard in get_klines
# refuses them outright instead.
_TIMEFRAME_MAP = {
    '1m': 'PT1M', '5m': 'PT5M', '15m': 'PT15M', '30m': 'PT30M',
    '1h': 'PT1H', '2h': 'PT2H', '4h': 'PT4H', '8h': 'PT8H', '12h': 'PT12H',
    '1d': 'PT24H', '1w': 'P7D', '1M': 'P30D',
}

# Order states (raw). ``UNTRIGGERED``/``TRIGGERED`` are the conditional/TPSL
# states; only the three working states plus the terminal ones matter to the
# chasing loops.
_OPEN_STATES = ('new', 'partially_filled', 'untriggered', 'triggered')
_DONE_STATES = ('filled',)
# The feed spells the terminal cancel ``CANCELLED`` (two L's); ``canceled`` is
# accepted alongside it because a miss here is not a cosmetic bug — loop_cancel
# polls until the state leaves these tuples and would never break.
_GONE_STATES = ('cancelled', 'canceled', 'rejected', 'expired')

# Statuses that are tradable now (compared upper-cased). ``DELISTED``/
# ``PRELISTED`` markets are excluded, and the two reduce-only states
# ``REDUCE_ONLY`` / ``REDUCE_ONLY_OI`` with them. Only ``ACTIVE`` passes, so
# a status the feed adds later is excluded too.
# (Observed 2026-12-20: a ``REDUCE_ONLY`` market is hidden from the venue's
# UI with zero volume, while a ``REDUCE_ONLY_OI`` one is still visible and
# trades. Both are excluded here because, by their name, an order that
# opens a position is not intended to be accepted on them.)
_LIVE_STATUS = 'ACTIVE'

# Fee fallback when ``GET /user/fees`` is unavailable — the published flat
# schedule. Decimal RATE, not a percentage.
_MAKER_FEE = 0.0
_TAKER_FEE = 0.00025

# Crossing buffer for market orders (the Extended UI's own choice); the hard
# cap the exchange enforces is 5%.
_MARKET_CROSS_BUFFER = 0.015
_MARKET_PRICE_CAP = 0.05

# Default order lifetime. Comfortably inside both the 90-day (mainnet) and
# 28-day (testnet) ceilings, and the signed settlement adds its own 14 days.
_ORDER_TTL_MS = 24 * 60 * 60 * 1000

# Documented permanent rejections, by numeric code. Extended is emphatic that
# these never become valid on retry — bad size/price increments, a post-only
# that would cross, a Stark key the chain rejects — so the handler skips rather
# than burning the error sleep on them.
#
# 1006 (application error) and 1010 (maintenance mode) are deliberately absent:
# those ARE transient and should back off and retry like any other blip.
NON_RETRYABLE_CODES = frozenset(
    list(range(1000, 1006))            # asset/market/account not found, market
                                       # disabled, unsupported interval
    + [1008, 1009]                     # client not found, action not allowed
    + [1011, 1012, 1013, 1014]         # post-only / reduce-only refused
    + [1049, 1050, 1051, 1052, 1053]   # leverage out of bounds or imprecise
    + [1100, 1101, 1102]               # bad Starknet key / signature / vault
    + list(range(1120, 1150))          # size & price increments, max order
                                       # value, TP/SL, IOC, insufficient funds,
                                       # market-is-reduce-only, loss > equity
    + [1500]                           # account not selected
    + [1600, 1601, 1602, 1604, 1605, 1607, 1608]   # withdrawal refusals
    + [1650]                           # vault transfer amount incorrect
    + [1700, 1701, 1703, 1704]         # referral refusals
)


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    'supports_hedge': 'true',
    # Testnet is implemented: `testnet=True` switches to the Sepolia host and
    # the SN_SEPOLIA Starknet settlement domain. (Was 'false', which hid a
    # working option from anything that reads this flag.)
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        # Numeric codes from NON_RETRYABLE_CODES (see above). Extended nests the
        # code inside {"status":"ERROR","error":{"code":N}}, so the digits never
        # reach the message text — the token-anchored numeric keys are the only
        # thing that can match them. Range keys are spelled out individually:
        # Base._classify_error matches one key at a time.
        '1000': (OPERATION_FAILED, TRADE_ERROR),  # asset not found
        '1001': (OPERATION_FAILED, TRADE_ERROR),  # market not found
        '1002': (BAD_SYMBOL, GENERAL_ERROR),  # market disabled
        '1003': (NOT_SUPPORTED, GENERAL_ERROR),  # market group not found
        '1004': (OPERATION_FAILED, GENERAL_ERROR),  # account not found
        '1005': (OPERATION_FAILED, GENERAL_ERROR),  # unsupported interval
        '1008': (OPERATION_FAILED, GENERAL_ERROR),  # client not found
        '1009': (OPERATION_FAILED, TRADE_ERROR),  # action not allowed
        '1011': (POST_ONLY_REJECTED, TRADE_ERROR), # post-only refused
        '1012': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # reduce-only refused
        '1013': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # invalid percentage
        '1014': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # reduce-only refused
        '1049': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage out of bounds
        '1050': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage out of bounds
        '1051': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage imprecise
        '1052': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage imprecise
        '1053': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage imprecise
        '1100': (AUTHENTICATION, GENERAL_ERROR),   # bad Starknet key
        '1101': (AUTHENTICATION, GENERAL_ERROR),   # Starknet signature rejected
        '1102': (AUTHENTICATION, GENERAL_ERROR),   # bad vault
        # 1120-1149: order checks — size and price increments, order and
        # position value limits, open-order count, fees, TP/SL, order type,
        # expiration, reduce-only, IOC, balance, loss > equity. The meaning
        # of each code is in the comment on its line (from the API docs).
        # NOTE: the CLASS of several rules below was assigned before those
        # meanings were known and does not match them — e.g. 1122 is
        # "order value exceeds max order value" but is classed
        # INVALID_SIZE, and 1139 is "market order must be IOC" but is classed
        # INSUFFICIENT_FUNDS. Every one of them still skips (never retried);
        # only `last_error_class` is affected. Left as is for now because
        # changing it alters what callers see.
        '1120': (INVALID_SIZE, TRADE_ERROR),
        '1121': (INVALID_SIZE, TRADE_ERROR),
        '1122': (INVALID_SIZE, TRADE_ERROR),  # order value exceeds max order value
        '1123': (INVALID_PRICE, TRADE_ERROR),
        '1124': (INVALID_PRICE, TRADE_ERROR),      # invalid price for the market's movement
        '1125': (INVALID_PRICE, TRADE_ERROR),
        '1126': (INVALID_PRICE, TRADE_ERROR),
        '1127': (INVALID_COST, TRADE_ERROR),  # max position value exceeded
        '1128': (INVALID_PRICE, TRADE_ERROR),  # invalid trading fees
        '1129': (INVALID_PRICE, TRADE_ERROR),  # invalid TP/SL quantity
        '1130': (INVALID_PRICE, TRADE_ERROR),
        '1131': (INVALID_PRICE, TRADE_ERROR),
        '1132': (INVALID_ORDER, TRADE_ERROR),  # order type not allowed
        '1133': (INVALID_ORDER, TRADE_ERROR),
        '1134': (INVALID_ORDER, TRADE_ERROR),
        '1135': (INVALID_ORDER, TRADE_ERROR),
        '1136': (INVALID_ORDER, TRADE_ERROR),
        '1137': (INVALID_ORDER, TRADE_ERROR),
        '1138': (INVALID_ORDER, TRADE_ERROR),
        '1139': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # market order must be IOC
        '1140': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # insufficient funds
        '1141': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # invalid price amount
        '1142': (INVALID_ORDER, TRADE_ERROR),
        '1143': (INVALID_ORDER, TRADE_ERROR),
        '1144': (INVALID_ORDER, TRADE_ERROR),
        '1145': (INVALID_ORDER, TRADE_ERROR),
        '1146': (INVALID_ORDER, TRADE_ERROR),
        '1147': (INVALID_ORDER, TRADE_ERROR),
        '1148': (INVALID_ORDER, TRADE_ERROR),
        '1149': (INVALID_ORDER, TRADE_ERROR),
        '1500': (OPERATION_FAILED, GENERAL_ERROR),  # account not selected
        # Withdrawal refusals
        '1600': (OPERATION_FAILED, GENERAL_ERROR),
        '1601': (OPERATION_FAILED, GENERAL_ERROR),
        '1602': (OPERATION_FAILED, GENERAL_ERROR),
        '1604': (OPERATION_FAILED, GENERAL_ERROR),
        '1605': (OPERATION_FAILED, GENERAL_ERROR),
        '1607': (OPERATION_FAILED, GENERAL_ERROR),
        '1608': (OPERATION_FAILED, GENERAL_ERROR),
        '1650': (OPERATION_FAILED, GENERAL_ERROR),  # vault transfer amount incorrect
        # Referral refusals
        '1700': (OPERATION_FAILED, GENERAL_ERROR),
        '1701': (OPERATION_FAILED, GENERAL_ERROR),
        '1703': (OPERATION_FAILED, GENERAL_ERROR),
        '1704': (OPERATION_FAILED, GENERAL_ERROR),
        # The API client synthesises `{'status': 'ERROR', 'error': 'HTTP <n>',
        # 'statusCode': <n>}` when a response has no JSON body. Extended
        # answers a bad or missing API key with HTTP 401 and an EMPTY body, so
        # the number only ever reaches the handler as this text. Without these
        # keys it matched nothing, slept `error_waiting` and came back as a
        # transient error a caller would retry forever.
        'http 401': (AUTHENTICATION, GENERAL_ERROR),  # bad or missing API key
        'http 403': (AUTHENTICATION, GENERAL_ERROR),  # key lacks permission
        # Text keys (message spellings) — broad ones stay LAST.
        'actionnotallowed': (OPERATION_FAILED, TRADE_ERROR),
        'disabled_market': (NOT_SUPPORTED, TRADE_ERROR),
        'expired': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid_fee': (OPERATION_FAILED, TRADE_ERROR),
        'invalid_leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'invalid_price': (INVALID_PRICE, TRADE_ERROR),
        'invalid_qty': (OPERATION_FAILED, TRADE_ERROR),
        'invalid_value': (OPERATION_FAILED, TRADE_ERROR),
        'market not found': (OPERATION_FAILED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'not_enough_funds': (OPERATION_FAILED, TRADE_ERROR),
        'post_only_failed': (POST_ONLY_REJECTED, TRADE_ERROR),
        'reduce_only_failed': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        'self_trade_protection': (OPERATION_FAILED, TRADE_ERROR),
        'unknown_market': (OPERATION_FAILED, TRADE_ERROR),
    },
    # Deliberately omitted -> retry: 1006 (application error) and 1010
    # (maintenance mode) are transient by the venue's own documentation.
}

class ExtendedFutureSdk(Base):
    """Extended USD-collateral perpetual futures.

    Config keys follow the repo-wide futures convention. Extended needs
    ``api_key`` for every account read and additionally ``stark_key`` /
    ``stark_public_key`` / ``vault_id`` to place or cancel orders (those are
    the Starknet keys from the API management page — NOT an EVM key).
    ``testnet`` switches to the Sepolia host.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')          # Stark private key
        self.public_key = config.get('stark_public_key')
        self.vault_id = config.get('vault_id')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.testnet = config.get('testnet', False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self._delays = {
            'get_bid_ask': 1,
            'get_orderbook': 1,
            'get_price': 1,
            'get_market_trades': 10,
            'get_my_trades': 10,
            'get_symbol_details': 10,
            'get_tickers': 10,
            'get_precision': 10000,
            'get_account_wallet': 100,
            'get_balance': 100,
            'get_all_orders': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = ExtendedFutureApi(
            "", "", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = ExtendedFutureApi(
            self.api_key, self.secret, self.public_key, self.vault_id,
            self.timeout, proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet)
        # Extended is net-per-market: one position per market, side carried on
        # the position itself. There is no hedge-mode position side on orders.
        self.is_hedge_mode = False
        self.stark_domain = (STARK_DOMAIN_TESTNET if self.testnet
                             else STARK_DOMAIN_MAINNET)

        # native market name -> raw /info/markets record, and the inverse
        # unified-key -> native alias used by reformat_symbol.
        self._market_index = {}
        self._symbol_alias = {}
        self._alias_loaded = False

        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    @staticmethod
    def _unified_key(symbol):
        """``BTC-USD`` / ``BTCUSDT`` / ``btc_usdt`` -> ``BTCUSDT``.

        Splits on the quote dash when present, then strips every non-alphanumeric
        so ``IREN_24_5-USD`` and ``kNOT-USD`` land on ``IREN245USDT`` /
        ``KNOTUSDT``.
        """
        s = str(symbol or '').upper().strip()
        if '-' in s:
            s = s.split('-')[0]
        s = re.sub(r'[^A-Z0-9]', '', s)
        for tail in ('USDT', 'USDC', 'USD'):
            if s.endswith(tail) and len(s) > len(tail):
                s = s[:-len(tail)]
                break
        return f"{s}USDT" if s else ''

    def _load_market_index(self, force=False):
        """Index the perpetual markets feed (cached via get_symbol_details).

        Keys are UPPER-cased so lookups are case-insensitive, but the alias
        table maps back to the **feed's own** spelling — the venue really does
        list ``kNOT-USD`` with a lowercase k, and upper-casing it would send a
        market name the API does not recognise.
        """
        if self._market_index and not force:
            return self._market_index
        response = self.get_symbol_details(9999)
        markets = response.get('data') if isinstance(response, dict) else None
        index = {}
        native = {}
        if isinstance(markets, list):
            for info in markets:
                if not isinstance(info, dict):
                    continue
                if str(info.get('type') or '').upper() != 'PERPETUAL':
                    continue
                name = str(info.get('name') or '')
                if name:
                    index[name.upper()] = info
                    native[name.upper()] = name
        self._market_index = index
        self._symbol_alias = {
            self._unified_key(name): native[name] for name in index}
        self._alias_loaded = True
        return index

    def reformat_symbol(self, symbol):
        """Unified ``BTCUSDT`` -> native ``BTC-USD``.

        Resolved through the markets alias table when available because ~42
        listings (``IREN_24_5-USD``, ``kNOT-USD``) cannot be reconstructed from
        their unified form by any positional rule — and because their native
        spelling is not simply the upper-cased unified base. The table is
        loaded once from the cached markets feed; if that fails we fall back to
        the ``BASE-USDT -> BASE-USD`` rule, which is right for the plain
        listings.
        """
        if not symbol:
            return symbol
        key = self._unified_key(symbol)
        if not key:
            return symbol
        if not self._symbol_alias and not self._alias_loaded:
            self._load_market_index()
        native = self._symbol_alias.get(key)
        if native:
            return native
        return f"{key[:-4]}-USD"

    def _market_record(self, symbol):
        """Raw /info/markets record for a unified or native symbol."""
        native = self.reformat_symbol(symbol)
        self._load_market_index()
        return self._market_index.get(str(native or '').upper())

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        """Extended envelope ``{"status": "OK", ...}`` / ``{"status": "ERROR"}``.

        ``OK`` alone is authoritative — some account routes (cancels) answer
        ``{"status": "OK"}`` with no ``data`` key at all.
        """
        if not isinstance(response, dict):
            return False
        if str(response.get('status') or '').upper() != 'OK':
            return False
        return 'error' not in response

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    @staticmethod
    def _error_code(error):
        """Numeric code out of an Extended error envelope, else ``None``.

        The documented shape nests the code one level down::

            {"status": "ERROR",
             "error": {"code": 1140,
                       "message": "New order cost exceeds available balance",
                       "debugInfo": "..."}}

        The empty-body HTTP failures (401 on a bad key, 404 on a bad route)
        never reach the JSON parser, so the API client synthesises
        ``{'status': 'ERROR', 'error': 'HTTP 401', 'statusCode': 401}`` for
        those — accept that spelling too.
        """
        if not isinstance(error, dict):
            return None
        nested = error.get('error')
        if isinstance(nested, dict) and nested.get('code') is not None:
            try:
                return int(nested['code'])
            except (TypeError, ValueError):
                return None
        for key in ('statusCode', 'errorCode', 'code'):
            if error.get(key) is not None:
                try:
                    return int(error[key])
                except (TypeError, ValueError):
                    return None
        return None

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#
#         # Numeric sentinels are routed FIRST. Callers parse these positions
#         # directly, so a market-data route that hits a permanent rejection
#         # must still read as "no data" — a dict here would blow up the caller
#         # instead of degrading quietly.
#         if func == 'get_price':
#             return 0
#         elif func in ('get_bid_ask', 'get_balance'):
#             return 0, 0
#
#         # Permanent, non-retryable rejections — skip rather than back off and
#         # hammer. Keyed on the documented numeric code: Extended answers a
#         # business failure as {"status":"ERROR","error":{"code":1140,...}}, so
#         # the code is a *nested int*. Substring matching on the message text
#         # never sees it.
#         code = self._error_code(error)
#         err_str = str(error).lower()
#         if code is not None and code in NON_RETRYABLE_CODES:
#             return self.skip_message
#         if any(k in err_str for k in (
#             'not_enough_funds', 'invalid_qty', 'invalid_price', 'invalid_value',
#             'invalid_fee', 'unknown_market', 'disabled_market',
#             'post_only_failed', 'reduce_only_failed', 'actionnotallowed',
#             'invalid_leverage', 'self_trade_protection', 'market not found',
#         )):
#             return self.skip_message
#
#         if func == 'place_order':
#             if any(k in err_str for k in (
#                 'insufficient', 'not_enough_funds', 'minimum', 'expired',
#             )):
#                 return self.skip_message
#
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'market': re_symbol})
            if self.is_success(response):
                data = response.get('data') or {}
                bids = data.get('bid') or []
                asks = data.get('ask') or []
                if not bids or not asks:
                    return 0
                bid = float(bids[0]['price'])
                ask = float(asks[0]['price'])
                if bid <= 0 or ask <= 0 or bid > ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'], val['bid']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'market': re_symbol})
            if self.is_success(response):
                data = response.get('data') or {}
                bids = data.get('bid') or []
                asks = data.get('ask') or []
                if not bids or not asks:
                    return 0, 0
                ask = float(asks[0]['price'])
                bid = float(bids[0]['price'])
                if bid <= 0 or ask <= 0 or bid > ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask, bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'market': re_symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """``{"bids": [[price, qty], ...], "asks": [[price, qty], ...]}``.

        Extended nests the sides as ``bid``/``ask`` (singular) objects of
        ``{price, qty}`` inside ``data``.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'market': re_symbol})
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') or {}
            raw_bids = data.get('bid') or []
            raw_asks = data.get('ask') or []
            if not raw_bids or not raw_asks:
                return {"bids": [], "asks": []}
            bids = sorted([[float(e['price']), float(e['qty'])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e['price']), float(e['qty'])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_trades({'market': re_symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """``[{'price','quantity','timestamp','is_buyer_maker'}, ...]``.

        Extended uses single-letter trade keys — ``p`` price, ``q`` qty,
        ``T`` ts (ms), ``S`` taker side. A taker SELL means the resting buyer
        was the maker, so ``is_buyer_maker`` is True for SELL.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            trades = response.get('data') if self.is_success(response) else []
            if not isinstance(trades, list):
                return []
            normalized = []
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    side = str(t.get('S') or '').upper()
                    normalized.append({
                        'price': float(t.get('p') or 0),
                        'quantity': float(t.get('q') or 0),
                        'timestamp': int(t.get('T') or 0),
                        'is_buyer_maker': side == 'SELL',
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        """Raw candles — dicts ``{o,l,h,c,v,T}``, DESCENDING."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'candleType': 'trades',
                      'interval': _TIMEFRAME_MAP[timeframe]}
            # `interval` and `limit` are BOTH mandatory — the route 400s
            # without either. Every interval in _TIMEFRAME_MAP is one the venue
            # actually serves (see the note on the map).
            params['limit'] = min(int(limit) or 200, 10000)
            end_ms = self._to_ms(end_time)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_unauth.get_candles(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field ``[ts_ms, o, h, l, c, base_vol, quote_vol, trades]`` ASC.

        Bypasses :meth:`get_klines` and builds the params directly. ``start_time``
        has no counterpart on this route (it only takes ``endTime``) and is
        accepted-but-ignored so the signature stays uniform across SDKs.
        ``quote_vol`` is derived as ``close * base_vol`` — only the ``trades``
        candle type carries a volume, and only in base units.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'candleType': 'trades',
                      'interval': _TIMEFRAME_MAP[timeframe],
                      'limit': min(int(limit) or 200, 10000)}
            end_ms = self._to_ms(end_time)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_unauth.get_candles(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data') or []
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                try:
                    close = float(c.get('c') or 0)
                    base_vol = float(c.get('v') or 0)
                    normalized.append([
                        int(c.get('T') or 0),
                        float(c.get('o') or 0),
                        float(c.get('h') or 0),
                        float(c.get('l') or 0),
                        close,
                        base_vol,
                        round(close * base_vol, 8),
                        0,
                    ])
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_mark_prices(self, symbol, timeframe='1m', limit=200):
        """Mark-price candles (same envelope, no volume field)."""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            response = self.session_unauth.get_candles({
                'market': self.reformat_symbol(symbol),
                'candleType': 'mark-prices',
                'interval': _TIMEFRAME_MAP[timeframe],
                'limit': min(int(limit) or 200, 10000),
            })
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_markets({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """No tickers route exists — 24h stats ride on ``/info/markets``.

        Projects each perpetual's ``marketStats`` out into a flat ticker record
        so callers get the usual list-of-dicts shape.

        Only LIVE markets are projected. The feed also carries DELISTED /
        PRELISTED / REDUCE_ONLY / REDUCE_ONLY_OI entries (82 of 417 perpetuals
        at time of writing) whose ``marketStats`` are frozen and which are
        mostly hidden from the venue's own UI (``visibleOnUi: false``):
        ``STORJ-USD`` is delisted at ``0.0436161`` with zero 24h volume while
        STORJ trades at ``0.0164`` elsewhere, and quoting that against live
        books invents a ~165% "spread" that nothing can be traded on. The
        exclusion is a whitelist on ``status == ACTIVE``, so a status the
        venue adds later is still left out. Records with no ``status`` field
        are kept, so an older feed shape degrades to the old behaviour
        instead of an empty board.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.get_symbol_details(delay)
            if not self.is_success(response):
                raise Exception(response)
            records = []
            for info in (response.get('data') or []):
                if not isinstance(info, dict):
                    continue
                if str(info.get('type') or '').upper() != 'PERPETUAL':
                    continue
                status = str(info.get('status') or '').upper()
                if status and status != 'ACTIVE':
                    continue  # DELISTED / PRELISTED / REDUCE_ONLY
                if info.get('active') is False:
                    continue
                stats = info.get('marketStats') or {}
                # An absent or invalid rate is not an explicit zero.
                funding_rate = stats.get('fundingRate')
                try:
                    funding_rate = None if isinstance(funding_rate, bool) else float(funding_rate)
                except (TypeError, ValueError, OverflowError):
                    funding_rate = None
                if funding_rate is not None and not isfinite(funding_rate):
                    funding_rate = None
                try:
                    last = float(stats.get('lastPrice') or 0)
                    change = float(stats.get('dailyPriceChange') or 0)
                    records.append({
                        'symbol': self._unified_key(info.get('name')),
                        'market': info.get('name'),
                        'lastPrice': last,
                        'bidPrice': float(stats.get('bidPrice') or 0),
                        'askPrice': float(stats.get('askPrice') or 0),
                        'openPrice': round(last - change, 12),
                        'highPrice': float(stats.get('dailyHigh') or 0),
                        'lowPrice': float(stats.get('dailyLow') or 0),
                        'volume': float(stats.get('dailyVolumeBase') or 0),
                        'quoteVolume': float(stats.get('dailyVolume') or 0),
                        'priceChange': change,
                        'priceChangePercent':
                            float(stats.get('dailyPriceChangePercentage') or 0),
                        'markPrice': float(stats.get('markPrice') or 0),
                        'indexPrice': float(stats.get('indexPrice') or 0),
                        'fundingRate': funding_rate,
                        # The venue's `nextFundingRate` is misnamed: on the
                        # live feed it is the next funding TIME in epoch ms
                        # (or 0), not a rate. Kept under the venue's name for
                        # compatibility and repeated under an honest one.
                        'nextFundingRate': stats.get('nextFundingRate'),
                        'nextFundingTime': stats.get('nextFundingRate'),
                    })
                except (TypeError, ValueError):
                    continue
            payload = {'status': 'OK', 'data': records}
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", payload, 30)
            return payload
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All perpetual tickers in the unified nexrade schema."""
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol',),
                    last_keys=('lastPrice',),
                    bid_keys=('bidPrice',),
                    ask_keys=('askPrice',),
                    open_keys=('openPrice',),
                    high_keys=('highPrice',),
                    low_keys=('lowPrice',),
                    vol_keys=('volume',),
                    quote_vol_keys=('quoteVolume',),
                    change_keys=('priceChange',),
                    change_pct_keys=('priceChangePercent',),
                    ts_keys=('timestamp',),
                )
                if rec:
                    self._attach_ticker_funding(
                        rec, r.get('fundingRate'),
                        r.get('nextFundingTime'), r.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map, canonical struct (MEXC template).

        Keys are UNIFIED symbols (``BTCUSDT``). ``tradingConfig`` carries the
        tick (``minPriceChange``), the qty step (``minOrderSizeChange``) and
        the floor (``minOrderSize``); ``maxLeverage`` is the leverage ceiling.
        There is no min-notional field, so ``mintradeUSDT`` is priced off each
        market's own ``marketStats.lastPrice`` — no extra ticker call.

        Only ``type == PERPETUAL`` and ``status == ACTIVE`` markets are emitted:
        that drops the three spot markets and every delisted/prelisted row.
        """
        def _precision_key(native):
            return self._unified_key(native)

        def _process_symbol_info(info):
            cfg = info.get('tradingConfig') or {}
            stats = info.get('marketStats') or {}
            tick = str(cfg.get('minPriceChange') or '0')
            step = str(cfg.get('minOrderSizeChange') or '0')
            min_qty = str(cfg.get('minOrderSize') or '0')
            try:
                tick_f = float(tick)
            except (TypeError, ValueError):
                tick_f = 0.0
            try:
                step_f = float(step)
            except (TypeError, ValueError):
                step_f = 0.0
            try:
                min_qty_f = float(min_qty)
            except (TypeError, ValueError):
                min_qty_f = 0.0
            try:
                last = float(stats.get('lastPrice') or 0)
            except (TypeError, ValueError):
                last = 0.0
            try:
                max_lev = float(cfg.get('maxLeverage') or 1)
            except (TypeError, ValueError):
                max_lev = 1.0
            try:
                max_value = float(cfg.get('maxPositionValue') or 0)
            except (TypeError, ValueError):
                max_value = 0.0
            return {
                'nativeSymbol': info.get('name') or '',
                'pricePrecision': common.decimals_from_step(tick) if tick_f > 0 else 0,
                'qtyPrecision': common.decimals_from_step(step) if step_f > 0 else 0,
                'minStepPrice': tick_f,
                'minStepQty': step_f,
                'sizeMultiplier': step_f,
                'mintradeUSDT': round(min_qty_f * last, 8) if last else 0.0,
                'minLever': 1,
                'maxLever': int(max_lev) if max_lev >= 1 else 1,
                # Position ceiling is a NOTIONAL, expressed back in base units.
                'maxtradingQty': round(max_value / last, 8)
                if max_value and last else None,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if str(info.get('type') or '').upper() != 'PERPETUAL':
                    continue
                if str(info.get('status') or '').upper() != _LIVE_STATUS:
                    continue
                native = info.get('name') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('data') or []
        if not isinstance(items, list):
            return config

        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config

        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config

        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    def get_funding_rate(self, symbol):
        """Current funding rate from the market stats feed.

        ``nextFundingRate`` is the venue's own (misnamed) field: it holds the
        next funding time in epoch milliseconds, not a rate. The same value
        is also returned as ``nextFundingTime``.
        """
        try:
            # Cache the alias only: _market_record's stats never refresh.
            market = self.reformat_symbol(symbol)
            response = self.session_unauth.get_market_stats({'market': market})
            if not self.is_success(response):
                raise ValueError(response)
            stats = response['data']
            rate = float(stats['fundingRate'])
            if not isfinite(rate):
                return self.error_message
            return {
                'status': 'OK',
                'data': {
                    'symbol': self._unified_key(symbol),
                    'market': market,
                    'fundingRate': rate,
                    'nextFundingRate': stats.get('nextFundingRate'),
                    'nextFundingTime': stats.get('nextFundingRate'),
                    'markPrice': self._as_float(stats.get('markPrice')),
                    'indexPrice': self._as_float(stats.get('indexPrice')),
                },
            }
        except Exception as e:
            self.log_error(e)
            return self.error_message

    def get_funding_rate_normalize(self, symbol):
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw['data']
            return {
                'funding_rate': data['fundingRate'],
                'next_funding_time': self._next_funding_ms(data.get('nextFundingTime')),
                'mark_price': data['markPrice'],
            }
        except Exception as e:
            self.log_error(e)
            return self.error_message

    def get_funding_rate_history(self, symbol, startTime=None, endTime=None,
                                 limit=100):
        """Applied hourly funding rates for one market.

        The route requires both boundaries, so each defaults when omitted:
        ``startTime`` to seven days ago and ``endTime`` to now.

        ``limit`` is accepted for signature compatibility but not sent. The
        API documentation lists ``limit`` and a ``cursor`` for pagination on
        this route, but on 2026-12-20 the live endpoint honoured neither: a
        7-day window returned 168 rows for a ``limit`` of 5, 200 and 5000
        alike, a 400-day window returned all 9,599 rows with ``limit=5``, and
        no response carried a ``pagination`` object. The whole window is
        therefore returned; narrow it with ``startTime`` / ``endTime``.
        """
        try:
            params = {'market': self.reformat_symbol(symbol)}
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            # The route requires BOTH boundaries: each one on its own is
            # rejected with code 1006 "Request parameter <name> is missing"
            # (verified live). `endTime` therefore defaults to now, mirroring
            # the seven-day default on `startTime`; without it the default
            # call always failed.
            now_ms = self._to_ms(datetime.now())
            params['startTime'] = int(start_ms) if start_ms else now_ms - 7 * 86400_000
            params['endTime'] = int(end_ms) if end_ms else now_ms
            # `limit` is NOT sent: the route ignores it (verified live — the
            # same rows come back for 5, 200 and 5000). It stays in the
            # signature for compatibility with the other SDKs.
            response = self.session_unauth.get_funding_history(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 9999)
                return response
            # A brand-new account holds nothing and the route 404s — report an
            # empty wallet instead of an error.
            error = response.get('error') if isinstance(response, dict) else None
            if isinstance(error, dict) and str(error.get('code')) == 'NOT_FOUND':
                empty = {'status': 'OK', 'data': {'balance': '0', 'equity': '0'}}
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), empty, 100)
                return empty
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USDC', delay=-1):
        """Alias of :meth:`get_account_wallet` — collateral is always USDC.

        A failed wallet read yields THIS method's sentinel ``(0, 0)``.
        Forwarding directly returned whatever the wallet call produced
        (``error_message`` / ``skip_message``), because the error was
        attributed to ``get_account_wallet``, which has no sentinel — an
        error dict where callers unpack a pair.
        """
        response = self.get_account_wallet(delay)
        if not self.is_success(response):
            return (0, 0)
        return response

    def my_position(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(),
                    self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema.

        Extended is net-per-market: one row per market, no hedge mode, and the
        row's ``side`` is ``LONG``/``SHORT`` (not the ``BUY``/``SELL`` that
        orders use). ``marginMode`` is always ``cross`` — the venue has no
        isolated mode and position rows carry no such field, so it is stamped
        in rather than read.

        Without this method ``Futures.all_positions_normalize()`` silently
        omits Extended: that helper gates on ``hasattr`` and drops any SDK
        without a normalizer, with no error.

        A FAILED read raises rather than returning an empty list: `[]` reads
        as "no positions", which is the most dangerous thing a bot can
        believe about a read that did not happen. Raising is also what
        ``Futures.all_positions_normalize()`` expects — it drops a venue
        whose method raises, and would otherwise store the error dict in
        place of the position list.
        """
        failed = None
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                # Step outside the try/except below before raising, so the
                # handler cannot turn this back into an error dict.
                failed = f"my_position failed: {raw}"
            else:
                records = raw.get('data') if isinstance(raw, dict) else raw
                # A successful read with no list is an EMPTY position set
                # (a flat account), not a failure: raising here would make
                # the aggregator drop the venue whenever nothing is open.
                if records is None:
                    records = []
                elif not isinstance(records, list):
                    failed = f"my_position returned no list: {type(records).__name__}"
        except Exception as e:
            failed = f"my_position raised: {e}"
        if failed is not None:
            raise Exception(failed)
        out = []
        for r in records:
            if not isinstance(r, dict):
                continue
            r = dict(r)
            r['_marginMode'] = 'cross'
            # Position rows carry the native `BTC-USD`. The shared helper
            # would clean that to `BTCUSD`, which does not join with the
            # `BTCUSDT` keys the ticker/kline/precision surfaces emit, so
            # route it through the same alias table instead.
            r['_symbol'] = self._unified_key(r.get('market'))
            try:
                rec = self.normalize_position_record(
                    r,
                    symbol_keys=('_symbol',),
                    size_keys=('size',),
                    side_keys=('side',),
                    side_from_sign=False,
                    entry_keys=('openPrice',),
                    mark_keys=('markPrice',),
                    leverage_keys=('leverage',),
                    pnl_keys=('unrealisedPnl',),
                    liq_keys=('liquidationPrice',),
                    notional_keys=('value',),
                    margin_mode_keys=('_marginMode',),
                    position_side_keys=('side',),
                    ts_keys=('updatedAt', 'createdAt'),
                )
                if rec:
                    out.append(rec)
            except (KeyError, ValueError, TypeError):
                continue
        return out

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        cache_id = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_id)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {}
            if symbol:
                params['market'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startTime'] = int(start_ms)
            if end_ms:
                params['endTime'] = int(end_ms)
            response = self.session_auth.get_positions_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_id, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        """Set leverage for one market. ``marginMode`` is ignored (Extended is
        always cross-margined) but kept for signature compatibility."""
        try:
            response = self.session_auth.set_leverage({
                'market': self.reformat_symbol(symbol),
                'leverage': common.float_to_str(leverage),
            })
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_leverage(self, symbol=None):
        try:
            params = {}
            if symbol:
                params['market'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _round_price(price, cfg):
        """Quantize ``price`` to the market's ``minPriceChange`` tick.

        Extended prices are integers in units of the tick (a 0.1-tick market
        takes ``61054.0``, never ``61054.01099999999``), and an off-tick price
        comes back as ``INVALID_PRICE``. Quantizing also strips the float
        debris left by the clamp/slippage arithmetic. A market with no usable
        tick is left alone rather than snapped to something arbitrary.
        """
        try:
            tick = Decimal(str((cfg or {}).get('minPriceChange') or '0'))
        except (TypeError, ValueError, ArithmeticError):
            return price
        if tick <= 0:
            return price
        return float(Decimal(str(price)).quantize(tick, rounding=ROUND_CEILING))

    def _fee_rate(self, native_market, is_post_only):
        """Max acceptable fee rate (decimal) for this order.

        The exchange REJECTS an order whose ``fee`` is below what the trade
        actually costs, so this reads the live schedule and falls back to the
        published flat rate.
        """
        try:
            response = self.session_auth.get_fees({'market': native_market})
            rows = response.get('data') if self.is_success(response) else None
            if isinstance(rows, list) and rows:
                row = rows[0]
                key = 'makerFeeRate' if is_post_only else 'takerFeeRate'
                value = float(row.get(key) or 0)
                if value > 0 or is_post_only:
                    return value
        except Exception:
            pass
        return _MAKER_FEE if is_post_only else _TAKER_FEE

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        """Place a StarkEx-settled order.

        ``marginMode`` is ignored — Extended is always cross-margined. ``size``
        is in BASE units (the same units as ``qtyPrecision``/``minStepQty``).
        ``clientOid`` overrides the external order id; it is NOT part of the
        signed settlement payload, so any stable string is safe.

        Price handling: limit prices are clamped into the market's
        ``limitPriceCap``/``limitPriceFloor`` band around the mark price, and
        market orders get a 1.5% crossing buffer over the best bid/ask (the
        exchange's own UI default) — Extended rejects any market order whose
        price does not cross.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            cfg = info.get('tradingConfig') or {}
            stats = info.get('marketStats') or {}

            is_buy = str(side).upper() == 'BUY'
            is_market = str(orderType).lower() == 'market'
            is_post_only = (force == 'post_only') and not is_market

            # ---- price ------------------------------------------------
            px = float(price or 0)
            mark = float(stats.get('markPrice') or 0)
            if is_market:
                ask, bid = self.get_bid_ask(symbol)
                if is_buy:
                    base_px = ask if ask > 0 else (mark or px)
                    px = base_px * (1 + _MARKET_CROSS_BUFFER)
                else:
                    base_px = bid if bid > 0 else (mark or px)
                    px = base_px * (1 - _MARKET_CROSS_BUFFER)
                if mark > 0:
                    ceiling = mark * (1 + (_MARKET_PRICE_CAP if is_buy else -_MARKET_PRICE_CAP))
                    px = min(px, ceiling) if is_buy else max(px, ceiling)
            elif mark > 0 and px > 0:
                try:
                    cap = float(cfg.get('limitPriceCap') or 0.1)
                    floor = float(cfg.get('limitPriceFloor') or 0.1)
                except (TypeError, ValueError):
                    cap = floor = 0.1
                px = min(px, mark * (1 + cap)) if is_buy else max(px, mark * (1 - floor))

            # Snap to the market tick. The exchange rejects an off-tick price
            # as INVALID_PRICE, and the clamp/slippage arithmetic above is
            # binary floating point — `mark * 0.95` on a 0.1-tick market is
            # 61054.01099999999, which is not a multiple of the tick.
            px = self._round_price(px, cfg)
            if px <= 0:
                return self.skip_message

            # ---- settlement -------------------------------------------
            if not all((self.secret, self.public_key, self.vault_id)):
                self.log(
                    "*ERROR* place_order | extended requires stark_key + "
                    "stark_public_key + vault_id (Starknet keys from the API "
                    "management page) to sign the settlement; skipping")
                return self.skip_message

            now_ms = self._to_ms(datetime.now())
            order_body = {
                'market': re_symbol,
                'type': 'MARKET' if is_market else 'LIMIT',
                'side': 'BUY' if is_buy else 'SELL',
                'qty': common.float_to_str(size),
                'price': common.float_to_str(px),
                'timeInForce': 'IOC' if is_market else 'GTT',
                'expiryEpochMillis': now_ms + _ORDER_TTL_MS,
                'fee': common.float_to_str(self._fee_rate(re_symbol, is_post_only)),
                'nonce': str(generate_nonce()),
                'reduceOnly': bool(reduce),
                'postOnly': bool(is_post_only),
                'selfTradeProtectionLevel': 'ACCOUNT',
            }

            try:
                digest, settlement = build_order_settlement(
                    order_body, info, self.vault_id, self.secret,
                    self.public_key, self.stark_domain)
            except ImportError as e:
                self.log(f"*ERROR* place_order | starknet-py is required to sign "
                         f"Extended settlements (pip install starknet-py): {e}")
                return self.skip_message
            except Exception as e:
                raise Exception(f"settlement signing failed: {e}")

            order_body['settlement'] = settlement
            # The external id is client-assigned and echoed back as
            # `externalId`; the default is the decimal settlement hash.
            order_body['id'] = str(clientOid) if clientOid else str(digest)

            # RFQ markets (the large majority) have their own route; sending
            # them to /user/order — or a non-RFQ market to /rfq — is rejected.
            if info.get('isRfq'):
                response = self.session_auth.place_rfq_order(order_body)
            else:
                response = self.session_auth.place_order(order_body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if any(k in str(e).lower() for k in (
                'not_enough_funds', 'invalid_qty', 'invalid_price',
                'invalid_value', 'invalid_fee', 'market not found',
            )):
                return self.skip_message
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(oid))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if orderId:
                response = self.session_auth.get_order({'id': str(orderId)})
            elif clientOid:
                response = self.session_auth.get_order_by_external_id(
                    {'externalId': str(clientOid)})
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(oid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_open_orders(
                {'market': self.reformat_symbol(symbol)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order. ``orderId`` is the exchange's NUMERIC id from
        ``data.id``; ``clientOid`` is the external id."""
        try:
            if orderId:
                response = self.session_auth.cancel_order({'id': str(orderId)})
            elif clientOid:
                response = self.session_auth.cancel_order_by_external_id(
                    {'externalId': str(clientOid)})
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if 'not_found' in str(e).lower() or 'unknown' in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by id, or every open order on ``symbol``."""
        try:
            if orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId,
                                         clientOid=clientOid)
            response = self.session_auth.mass_cancel(
                {'markets': [self.reformat_symbol(symbol)]})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every open order on the account."""
        try:
            response = self.session_auth.mass_cancel({'cancelAll': True})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None):
        """Native amend — re-place the order with ``cancelId`` set.

        ``cancelId`` matches on the EXTERNAL id, so a numeric ``orderId`` is
        resolved through ``GET /user/orders/{id}`` first.
        """
        try:
            # One lookup: it supplies both the external id (cancelId needs the
            # EXTERNAL id) and the side/reduce/post-only flags to carry over.
            existing_order = {}
            if orderId or clientOid:
                lookup = self.get_order(symbol, orderId=orderId,
                                        clientOid=clientOid)
                if not self.is_success(lookup):
                    return lookup
                d = lookup.get('data') or []
                existing_order = (d[0] if isinstance(d, list) and d else d) or {}

            if clientOid:
                cancel_id = str(clientOid)
            else:
                cancel_id = str(existing_order.get('externalId') or '')
                if not cancel_id:
                    return self.skip_message

            native = self.reformat_symbol(symbol)
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            if not all((self.secret, self.public_key, self.vault_id)):
                self.log("*ERROR* modify_order | extended requires stark_key + "
                         "stark_public_key + vault_id; skipping")
                return self.skip_message

            is_buy = str(existing_order.get('side') or 'BUY').upper() == 'BUY'
            reduce = bool(existing_order.get('reduceOnly'))
            post_only = bool(existing_order.get('postOnly'))

            px = float(newPrice or 0)
            mark = float((info.get('marketStats') or {}).get('markPrice') or 0)
            cfg = info.get('tradingConfig') or {}
            if mark > 0 and px > 0:
                try:
                    cap = float(cfg.get('limitPriceCap') or 0.1)
                    floor = float(cfg.get('limitPriceFloor') or 0.1)
                except (TypeError, ValueError):
                    cap = floor = 0.1
                px = min(px, mark * (1 + cap)) if is_buy else max(px, mark * (1 - floor))
            px = self._round_price(px, cfg)

            now_ms = self._to_ms(datetime.now())
            body = {
                'market': native,
                'type': 'LIMIT',
                'side': 'BUY' if is_buy else 'SELL',
                'qty': common.float_to_str(newSize),
                'price': common.float_to_str(px),
                'timeInForce': 'GTT',
                'expiryEpochMillis': now_ms + _ORDER_TTL_MS,
                'fee': common.float_to_str(self._fee_rate(native, post_only)),
                'nonce': str(generate_nonce()),
                'reduceOnly': bool(reduce),
                'postOnly': bool(post_only),
                'selfTradeProtectionLevel': 'ACCOUNT',
                'cancelId': cancel_id,
            }
            try:
                digest, settlement = build_order_settlement(
                    body, info, self.vault_id, self.secret,
                    self.public_key, self.stark_domain)
            except ImportError as e:
                self.log(f"*ERROR* modify_order | starknet-py is required to sign "
                         f"Extended settlements (pip install starknet-py): {e}")
                return self.skip_message
            body['settlement'] = settlement
            body['id'] = str(newClientOid) if newClientOid else str(digest)

            if info.get('isRfq'):
                response = self.session_auth.place_rfq_order(body)
            else:
                response = self.session_auth.place_order(body)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize an Extended order to ``{orderId, externalId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        data = raw.get('data')
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or raw
        if not isinstance(data, dict):
            return None
        oid = data.get('id')
        if not oid:
            return None
        return {
            'orderId': oid,
            'externalId': data.get('externalId'),
            'avgPrice': data.get('averagePrice') or data.get('price'),
            'status': data.get('status'),
        }

    # ------------------------------------------------------------------
    # Position lifecycle & chasing loops
    # ------------------------------------------------------------------

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderId=orderid)
            if self.is_success(order):
                state = self._order_state(order)
                if state in _DONE_STATES or state in _GONE_STATES:
                    break
            cancel_status = self.cancel_order(symbol, orderId=orderid)
            if self.is_success(cancel_status) or cancel_status == self.skip_message:
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[],
                           skip_price=0, all_order={}):
        skip_new_order = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skip_new_order
        if not orders_id:
            orders_id = []
            native = self.reformat_symbol(symbol)
            for o in (all_order.get('data') or []):
                if not isinstance(o, dict):
                    continue
                if str(o.get('market') or '').upper() != native:
                    continue
                if str(o.get('side') or '').upper() != str(side).upper():
                    continue
                if bool(o.get('reduceOnly')) != bool(reduce):
                    continue
                try:
                    if skip_price and float(o.get('price') or 0) == float(skip_price):
                        continue
                except (TypeError, ValueError):
                    pass
                if o.get('id'):
                    orders_id.append(o['id'])
        if orders_id:
            for order_id in orders_id:
                self.cancel_order(symbol, orderId=order_id)
            sleep(1)
        return skip_new_order

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        place_order_res = self.error_message
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, reduce if is_long else not reduce)
            if current_price == 0:
                sleep(0.5)
                continue
            current_price = common.compare_price(is_long, reduce, temp_price,
                                                current_price)
            current_price = common.update_precision(float(current_price),
                                                   price_precision)
            place_order_res = self.place_order(symbol, qty, current_price, side,
                                              reduce)
            sleep(1)
        return place_order_res

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state in _OPEN_STATES or state in _DONE_STATES:
                    break
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_limit(
                        symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_limit(
            symbol, qty, side, reduce, price_precision, is_long, ask_price)
        order_status = self.error_message
        while True:
            if place_order_res == self.skip_message:
                break
            sleep(1)
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state in _OPEN_STATES or state in _DONE_STATES:
                    break
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_limit(
                        symbol, qty, side, reduce, price_precision, is_long, None)
        return order_status

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        place_order_res = self.error_message
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        order_type = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'gtc'
            order_type = 'market'
        while place_order_res == self.error_message:
            current_price = self.get_price(symbol, is_ask)
            if current_price == 0:
                sleep(0.4)
                continue
            current_price = common.update_precision(float(current_price),
                                                   price_precision)
            place_order_res = self.place_order(
                symbol, qty, current_price, side, reduce, time_in_force, order_type)
            if place_order_res == self.skip_message:
                return place_order_res
            if not self.is_success(place_order_res):
                place_order_res = self.error_message
            sleep(0.09)
        return place_order_res

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if place_order_res == self.skip_message:
                return self.skip_message
            oid = self._order_id(place_order_res)
            if not oid:
                return self.error_message
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state in _DONE_STATES:
                    return order_status
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_fill(
                        symbol, qty, side, reduce, price_precision, is_long,
                        is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.05)
                    continue
                cur_px = self._order_price(order_status)
                if cur_px and float(temp_price) != float(cur_px):
                    replace = self.modify_order(
                        symbol, common.float_to_str(temp_price),
                        common.float_to_str(qty), orderId=oid)
                    if replace == self.skip_message:
                        return order_status

    def close_position_fill(self, symbol, qty, price_precision, is_long,
                            is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        place_order_res = self.loop_order_fill(
            symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_status = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if place_order_res == self.skip_message:
                break
            oid = self._order_id(place_order_res)
            if not oid:
                break
            order_status = self.get_order(symbol, orderId=oid)
            if self.is_success(order_status):
                state = self._order_state(order_status)
                if state in _DONE_STATES:
                    break
                elif state in _GONE_STATES:
                    place_order_res = self.loop_order_fill(
                        symbol, qty, side, reduce, price_precision, is_long,
                        is_market)
                    continue
                temp_price = self.get_price(symbol, is_ask)
                if temp_price == 0:
                    sleep(0.4)
                    continue
                cur_px = self._order_price(order_status)
                if cur_px and float(temp_price) != float(cur_px):
                    replace = self.modify_order(
                        symbol, common.float_to_str(temp_price),
                        common.float_to_str(qty), orderId=oid)
                    if replace == self.skip_message:
                        return order_status
        return order_status

    # ------------------------------------------------------------------
    # small helpers shared by the loops
    # ------------------------------------------------------------------

    @staticmethod
    def _order_id(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return data.get('id')

    @staticmethod
    def _order_state(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return str(data.get('status') or '').lower()

    @staticmethod
    def _order_price(resp):
        data = resp.get('data') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return data.get('price') or data.get('averagePrice')


if __name__ == "__main__":
    import env

ExtendedFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO