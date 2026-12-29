"""GateDEX (Gate's Web3 perps DEX) perpetual-futures SDK.

Registered as ``gateperpdex`` — deliberately NOT ``gate``, which is already
taken by the Gate.io CEX (``nexrade.sdk.future.gate``, host
``https://api.gateio.ws``, ``/api/v4/futures/...``). This is a different
product and a different host, even though both descend from the same gateway.

GateDEX (``https://api.gatedex.com``, docs at
https://www.gatedex.com/docs/api/rest/en/) is an on-chain perp DEX whose REST
gateway is Gate.io-lineage: HMAC-SHA512 ``KEY``/``Timestamp``/``SIGN`` headers,
bare-JSON responses with no envelope, and ``{"label": ..., "message": ...}``
on error. Contract paths live under ``/api/v1/dex_futures/usdt/...``.

The spec is endpoint-for-endpoint and byte-for-byte identical to Aden
(``https://api.aden.io``) — same 46 routes, same auth, and a contract feed
that returns the same 919 instruments — so this SDK is a port of
``nexrade/sdk/future/aden.py`` with only the host changed. Verified live
against api.gatedex.com: 140 public checks, all 20 signed routes reaching
``INVALID_KEY``, and 14/14 signing shapes byte-identical to the Gate client.

Things that bite, all verified against the live API and the v1.0.0 docs:

* **Symbols are ``BTC_USDT``** — call sites pass ``BTCUSDT`` and every
  API-facing method runs :meth:`reformat_symbol`.
* **``size`` is a CONTRACT COUNT**, signed (positive buy / negative sell),
  *not* a coin amount — one contract is ``quanto_multiplier`` coins
  (BTC_USDT = 0.0001 BTC). Most contracts take whole contracts only, but 12
  of the live 919 (including ETH/SOL/XRP/TRX/PEPE) set
  ``enable_decimal: true`` with ``order_size_min: 0`` and accept fractional
  counts, so :meth:`place_order` reads that flag instead of truncating: an
  unconditional ``int()`` turns a 0.5-contract OPEN into size ``0``, which
  this API reads as a CLOSE order.
* **Market orders are ``price="0"`` + ``tif="ioc"``** — there is no
  ``orderType`` field.
* **Order state is two fields**: ``status`` is only ``open``/``finished``;
  ``finish_as`` (``filled``/``cancelled``/``ioc``/``poc``/``stp``/``liq``)
  says *how* it finished. A bare ``status == 'finished'`` check cannot tell a
  fill from a cancel — see :meth:`order_state`.
* **``text`` is the client order id** and must be ``t-``-prefixed, ≤28 bytes
  after the prefix. ``GET``/``DELETE``/``PUT /orders/{order_id}`` accept
  either the numeric id or that ``text``.
* **Leverage carries the margin mode**: ``leverage != 0`` is isolated,
  ``leverage == 0`` is cross with the multiple in ``cross_leverage_limit``.
  ``Position`` has no margin-mode field — it is derived from this.
* **Hedge mode** lives on a parallel ``/dual_comp/positions/...`` family and
  needs ``dual_side`` (``dual_long``/``dual_short``) or ``auto_size``
  (``close_long``/``close_short``). One-way mutations return a bare
  ``Position``; hedge mutations return a ``[Position]`` array.
* **Timestamps are seconds**, including ``create_time_ms`` on public trades
  (live-verified: it equals ``create_time``, both fractional seconds) — the
  name lies.
* **Candlestick ``v`` is contracts**, ``sum`` is quote volume, ``sum_real``
  is base volume.
"""

import os
import sys

import requests
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep, monotonic
from math import isfinite
from typing import Any, Dict
import re
import random

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.gateperpdex import GateperpdexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> GateDEX ``interval``. GateDEX validates this server
# side (``interval=1M`` -> INVALID_PARAM_VALUE) and supports 10s,1m,3m,5m,15m,
# 30m,1h,2h,4h,6h,8h,12h,1d,7d,30d. There is no calendar month, so ``1M``
# maps to 30d — the closest bucket GateDEX offers.
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '1w': '7d', '1M': '30d',
}

# Bucket length in minutes — used to derive a start time when the caller gives
# only ``limit`` (GateDEX's candlesticks take a from/to range OR a limit).
_TIMEFRAME_MINUTES = {
    '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '8h': 480, '12h': 720,
    '1d': 1440, '1w': 10080, '1M': 43200,
}

# ``tif`` values GateDEX accepts. ``post_only`` is GateDEX's ``poc``
# (PendingOrCancelled — always enjoys the maker fee).
_TIF_MAP = {
    'post_only': 'poc',
    'poc': 'poc',
    'gtc': 'gtc',
    'ioc': 'ioc',
    'fok': 'fok',
}

# ``finish_as`` values that mean the order is gone WITHOUT a (full) fill, so a
# chasing loop should re-place rather than keep waiting.
_FINISH_GONE = ('cancelled', 'ioc', 'poc', 'stp', 'liq')

# Error labels that will not fix themselves on retry. Returning skip_message
# keeps bots out of the error_waiting sleep for conditions that are the
# strategy's problem, not a transient outage. Globalised into
# EXCHANGE_INFO['exceptions'] below (every label here is a key or covered by a
# broad key there); this tuple remains only for the commented-out
# pre-migration handler.
_SKIP_LABELS = (
    'INSUFFICIENT_AVAILABLE', 'SIZE_TOO_SMALL', 'SIZE_TOO_LARGE',
    'POSITION_EMPTY', 'POSITION_NOT_FOUND', 'POSITION_IN_CLOSE',
    'POSITION_IN_LIQUIDATION', 'POSITION_CROSS_MARGIN', 'POSITION_DUAL_MODE',
    'POSITION_HOLDING', 'REDUCE_EXCEEDED', 'REMOVE_TOO_MUCH',
    'CONTRACT_NOT_FOUND', 'CONTRACT_IN_DELISTING', 'CONTRACT_NO_COUNTER',
    'ORDER_NOT_FOUND', 'ORDER_FINISHED', 'ORDER_NOT_OWNED', 'ORDER_FOK',
    'ORDER_PENDING', 'AMEND_WITH_STOP', 'NO_CHANGE',
    'PRICE_OVER_LIQUIDATION', 'PRICE_OVER_BANKRUPT', 'PRICE_TOO_DEVIATED',
    'LEVERAGE_TOO_HIGH', 'LEVERAGE_TOO_LOW', 'RISK_LIMIT_EXCEEDED',
    'RISK_LIMIT_TOO_HIGH', 'RISK_LIMIT_TOO_lOW', 'RISK_LIMIT_NOT_MULTIPLE',
    'LIQUIDATE_IMMEDIATELY', 'TOO_MANY_ORDERS',
    'INVALID_PARAM_VALUE', 'INVALID_ARGUMENT', 'INVALID_REQUEST_BODY',
    'MISSING_REQUIRED_PARAM', 'BAD_REQUEST',
    'INVALID_CREDENTIALS', 'INVALID_KEY', 'INVALID_SIGNATURE', 'IP_FORBIDDEN',
    'READ_ONLY', 'FORBIDDEN', 'ACCOUNT_LOCKED', 'MISSING_REQUIRED_HEADER',
    # INCREASE_POSITION is documented by the venue ("POC order will increase
    # position") and  maps it to InvalidOrder -- an order that can never
    # succeed on retry, which is exactly what a skip label is for.
    # REDUCE_ONLY_FAIL is the Gate.io spelling of the same condition; it is
    # NOT in GateDEX's own published label table, but GateDEX is a Gate
    # lineage fork, so keeping it costs nothing (the match is a plain
    # substring test) and covers the label if the venue inherits it.
    'INCREASE_POSITION', 'REDUCE_ONLY_FAIL',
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
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'sizeMultiplier',  # base-asset units per contract
    'supports_hedge': 'true',
    'supports_testnet': 'false',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys
    # (IP_FORBIDDEN before FORBIDDEN, INSUFFICIENT_AVAILABLE before the broad
    # 'insufficient', and so on).
    #
    # The full label set of the venue's error-label table — the same vocabulary
    # Gate.io publishes, GateDEX being a Gate-lineage gateway. Precise classes
    # follow  gate.ts label map (BadRequest/InvalidOrder -> InvalidOrder,
    # InsufficientFunds -> InsufficientFunds, BadSymbol -> BadSymbol,
    # AuthenticationError -> AuthenticationError, PermissionDenied ->
    # PermissionDenied, ExchangeError -> OperationFailed), refined by the
    # repo's own choices already in sdk/future/gate.py (size_* -> InvalidSize,
    # position_* -> PositionNotFound, liquidate_immediately ->
    # InsufficientMargin, reduce_exceeded -> ReduceOnlyRejected).
    'exceptions': {
        # Auth / account blocks (IP_FORBIDDEN first: it contains FORBIDDEN)
        'IP_FORBIDDEN': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_CREDENTIALS': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_KEY': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_SIGNATURE': (AUTHENTICATION, GENERAL_ERROR),
        'ACCOUNT_LOCKED': (AUTHENTICATION, GENERAL_ERROR),
        'MISSING_REQUIRED_HEADER': (AUTHENTICATION, GENERAL_ERROR),
        'READ_ONLY': (PERMISSION_DENIED, GENERAL_ERROR),
        'FORBIDDEN': (PERMISSION_DENIED, GENERAL_ERROR),
        # Funds
        'INSUFFICIENT_AVAILABLE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Sizing
        'SIZE_TOO_SMALL': (INVALID_SIZE, TRADE_ERROR),
        'SIZE_TOO_LARGE': (INVALID_SIZE, TRADE_ERROR),
        # Position state
        'POSITION_EMPTY': (POSITION_NOT_FOUND, TRADE_ERROR),
        'POSITION_NOT_FOUND': (POSITION_NOT_FOUND, TRADE_ERROR),
        'POSITION_IN_CLOSE': (POSITION_NOT_FOUND, TRADE_ERROR),
        'POSITION_IN_LIQUIDATION': (OPERATION_FAILED, TRADE_ERROR),
        'POSITION_CROSS_MARGIN': (INVALID_ORDER, TRADE_ERROR),
        'POSITION_DUAL_MODE': (INVALID_ORDER, TRADE_ERROR),
        'POSITION_HOLDING': (INVALID_ORDER, TRADE_ERROR),
        'REMOVE_TOO_MUCH': (OPERATION_FAILED, TRADE_ERROR),
        # Reduce-only
        'REDUCE_EXCEEDED': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        # REDUCE_ONLY_FAIL is the Gate.io spelling of the same condition; it is
        # NOT in GateDEX's own published label table, but GateDEX is a Gate
        # lineage fork, so keeping it costs nothing (the match is a plain
        # substring test) and covers the label if the venue inherits it.
        'REDUCE_ONLY_FAIL': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
        # INCREASE_POSITION is documented by the venue ("POC order will increase
        # position") and  maps it to InvalidOrder -- an order that can never
        # succeed on retry, which is exactly what a skip label is for.
        'INCREASE_POSITION': (INVALID_ORDER, TRADE_ERROR),
        # Contracts
        'CONTRACT_NOT_FOUND': (BAD_SYMBOL, GENERAL_ERROR),
        'CONTRACT_IN_DELISTING': (BAD_SYMBOL, GENERAL_ERROR),
        'CONTRACT_NO_COUNTER': (OPERATION_FAILED, GENERAL_ERROR),
        # Order lifecycle
        'ORDER_NOT_FOUND': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'ORDER_FINISHED': (OPERATION_FAILED, TRADE_ERROR),
        'ORDER_NOT_OWNED': (OPERATION_FAILED, TRADE_ERROR),
        'ORDER_FOK': (INVALID_ORDER, TRADE_ERROR),
        'ORDER_PENDING': (OPERATION_FAILED, TRADE_ERROR),
        'AMEND_WITH_STOP': (OPERATION_FAILED, TRADE_ERROR),
        'NO_CHANGE': (OPERATION_FAILED, TRADE_ERROR),
        # Pricing
        'PRICE_OVER_LIQUIDATION': (INVALID_PRICE, TRADE_ERROR),
        'PRICE_OVER_BANKRUPT': (INVALID_PRICE, TRADE_ERROR),
        'PRICE_TOO_DEVIATED': (INVALID_PRICE, TRADE_ERROR),
        # Leverage / margin
        'LEVERAGE_TOO_HIGH': (INVALID_LEVERAGE, TRADE_ERROR),
        'LEVERAGE_TOO_LOW': (INVALID_LEVERAGE, TRADE_ERROR),
        'LIQUIDATE_IMMEDIATELY': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        # Broad key — covers RISK_LIMIT_EXCEEDED / _TOO_HIGH / _TOO_lOW (the
        # venue's own spelling) / _NOT_MULTIPLE in one entry.
        'risk_limit': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        # Throttling / overbooking
        'TOO_MANY_ORDERS': (INVALID_ORDER, TRADE_ERROR),
        # Request shape
        'INVALID_PARAM_VALUE': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_ARGUMENT': (INVALID_ORDER, TRADE_ERROR),
        'INVALID_REQUEST_BODY': (INVALID_ORDER, TRADE_ERROR),
        'MISSING_REQUIRED_PARAM': (INVALID_ORDER, TRADE_ERROR),
        'BAD_REQUEST': (INVALID_ORDER, TRADE_ERROR),
        # Broad text keys (last — they substring-match everything above)
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
    },
    # Deliberately omitted -> retry (re-price loops & transient states):
    # ORDER_POC_IMMEDIATE / POC_FILL_IMMEDIATELY (post-only would cross — the
    # chasing loops must re-price, not give up), TOO_MANY_REQUESTS / TOO_FAST
    # (rate limit), TOO_BUSY / SERVER_ERROR / INTERNAL / NOT_FOUND (server
    # faults), INVALID_PROTOCOL / INVALID_CONTENT_TYPE / NOT_ACCEPTABLE /
    # METHOD_NOT_ALLOWED (transport-level faults).
}

# Order safety helpers are kept inside this SDK. Never replay an ambiguous submit.
def _order_valid_id(value):
    if type(value) is int:
        return value > 0
    return (isinstance(value, str) and bool(value.strip()) and value == value.strip()
            and value not in ('.', '..') and '%' not in value and not any(c in value for c in '/?#\\'))


def _order_number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _order_attempts(sdk):
    """One time budget per order loop; HTTP calls retain their own timeout."""
    timeout = _order_number(getattr(sdk, 'order_timeout_secs', 30))
    count = getattr(sdk, 'order_max_attempts', 10)
    if not timeout or timeout <= 0 or type(count) is not int or count < 1:
        return
    deadline = monotonic() + timeout
    for _ in range(count):
        if monotonic() >= deadline:
            break
        yield deadline


def _order_submit(sdk, symbol, qty, side, reduce, precision, is_long, *, market=False, price=None, deadline=None):
    """Retry unavailable quotes, not a create which may already have succeeded."""
    quantity = _order_number(qty)
    if (not quantity or quantity <= 0 or not isinstance(symbol, str) or not symbol.strip()
            or str(side).lower() not in ('buy', 'sell')):
        return sdk.skip_message
    ask = bool(is_long) == bool(reduce)
    for until in _order_attempts(sdk):
        stop = until if deadline is None else min(until, deadline)
        if monotonic() >= stop:
            break
        quote = _order_number(sdk.get_price(symbol, not ask if market else ask))
        if quote and quote > 0:
            if price is not None:
                quote = common.compare_price(is_long, reduce, price, quote)
            px = common.update_precision(float(quote), precision)
            if monotonic() >= stop or not _order_number(px) or float(px) <= 0:
                break
            return sdk.place_order(symbol, qty, px, side, reduce,
                                   'ioc' if market else 'post_only', 'market' if market else 'limit')
        sleep(min(0.4, max(0, stop - monotonic())))
    return sdk.error_message


def _order_chase(sdk, symbol, qty, precision, is_long, close, *, fill, market=False, price=None):
    """Only replace a confirmed terminal order, using its own unfilled contracts."""
    side = 'buy' if bool(is_long) != close else 'sell'
    remaining = _order_number(qty)
    contract = sdk.reformat_symbol(symbol)
    if not remaining or remaining <= 0:
        return sdk.skip_message
    oid = None
    for stop in _order_attempts(sdk):
        if oid is None:
            placed = _order_submit(sdk, symbol, remaining, side, close, precision, is_long,
                                   market=market, price=price, deadline=stop)
            if placed == sdk.skip_message:
                return placed
            if not isinstance(placed, dict) or not _order_valid_id(placed.get('id')):
                return sdk.error_message
            oid = placed['id']
            price = None
        sleep(min((0.05 if close else 0.09) if fill else 1, max(0, stop - monotonic())))
        if monotonic() >= stop:
            break
        order = sdk.get_order(symbol, oid, delay=0)
        if order == sdk.skip_message:
            return order
        if order == sdk.error_message or not isinstance(order, dict) or not sdk.is_success(order):
            continue
        if (str(order.get('id')) != str(oid)
                or order.get('contract', contract) != contract):
            return sdk.error_message
        state = sdk.order_state(order)
        if state == 'filled' or (state == 'open' and not fill):
            return order
        if state == 'gone':
            left = _order_number(order.get('left'))
            size = _order_number(order.get('size'))
            if (str(order.get('finish_as', '')).lower() not in ('cancelled', 'ioc', 'poc')
                    or left is None or size is None or abs(size) != remaining
                    or (size > 0) != (side == 'buy') or not 0 < abs(left) <= remaining):
                return sdk.error_message
            remaining, oid = abs(left), None
        elif state == 'open' and not market and monotonic() < stop:
            quote = _order_number(sdk.get_price(symbol, bool(is_long) == close))
            if quote and quote > 0 and quote != _order_number(order.get('price')) and monotonic() < stop:
                # Price only: never restore a partially filled order's original size.
                result = sdk.modify_order(symbol, common.float_to_str(quote), None, oid)
                if result in (sdk.skip_message, sdk.error_message):
                    return result
    return sdk.error_message


class GateperpdexFutureSdk(Base):
    """GateDEX DEX USDT-margined perpetual futures.

    Config keys follow the repo-wide futures convention. GateDEX authenticates
    with ``api_key`` + ``secret`` only (``passphrase`` is accepted for
    interface symmetry and ignored), and publishes no futures testnet, so
    ``testnet`` is a no-op.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any of the 31 BaseFuture.REQUIRED_METHODS is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')  # unused by GateDEX
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.testnet = config.get('testnet', False)
        self.settle = config.get('settle', 'usdt')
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
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        # resolve_cache honours an explicit config['redis_cache'], the
        # enable_cache flag, and finally redis_index via the shared manager.
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = GateperpdexFutureApi(
            "", "", "", self.timeout,
            scraping=self.scraping, testnet=self.testnet, settle=self.settle)
        self.session_auth = GateperpdexFutureApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet, settle=self.settle)
        # GateDEX supports both one-way and hedge (dual) position modes; the
        # account defaults to one-way and switching requires a flat book
        # (POST /dual_mode). Tracked here so the position helpers pick the
        # /dual_comp family and send dual_side/auto_size.
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        self.order_max_attempts = config.get('order_max_attempts', 10)
        self.order_timeout_secs = config.get('order_timeout_secs', 30)
        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Canonical ``BTCUSDT`` -> GateDEX native ``BTC_USDT``.

        Already-native input is returned upper-cased (callers sometimes pass
        ``btc_usdt``); an unrecognised quote tail is left alone rather than
        mangled.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper().strip()
        if '_' in s or '-' in s:
            return s.replace('-', '_')
        return re.sub(r"(USDT|USDC|USD|BTC|ETH|TRY)$", r"_\1", s)

    def unformat_symbol(self, symbol):
        """GateDEX native ``BTC_USDT`` -> canonical ``BTCUSDT``."""
        return self.clean_symbol(symbol)

    # ------------------------------------------------------------------
    # Core infra
    # ------------------------------------------------------------------

    def is_success(self, json):
        """GateDEX returns bare JSON on success; errors carry a ``label``.

        Both dicts and lists are valid successes (an empty list is a
        legitimate "no positions"/"no orders" answer), so the only failure
        signal is the documented ``label`` key.
        """
        if isinstance(json, dict):
            return 'label' not in json
        if isinstance(json, list):
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#
#         err = str(error)
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             # POC that would cross is retryable at a different price — keep it
#             # as error_message so the chasing loops re-price instead of giving
#             # up on the order.
#             if 'ORDER_POC_IMMEDIATE' in err:
#                 return self.error_message
#             if any(label in err for label in _SKIP_LABELS):
#                 return self.skip_message
#             if 'insufficient' in err.lower() or 'balance' in err.lower():
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders', 'cancel_all_orders',
#                       'modify_order'):
#             # Nothing left to cancel/amend is a normal end state, not a fault.
#             if any(label in err for label in
#                    ('ORDER_NOT_FOUND', 'ORDER_FINISHED', 'ORDER_NOT_OWNED',
#                     'NO_CHANGE', 'AMEND_WITH_STOP')):
#                 return self.skip_message
#             if any(label in err for label in _SKIP_LABELS):
#                 return self.skip_message
#
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ------------------------------------------------------------------
    # Order-state helpers
    # ------------------------------------------------------------------

    @staticmethod
    def order_state(order):
        """Collapse GateDEX's two-field order state into one word.

        Returns ``'open'`` (still working), ``'filled'`` (finished as filled),
        ``'gone'`` (finished without a full fill: cancelled/ioc/poc/stp/liq)
        or ``'unknown'``. ``status`` alone is not enough — ``finished`` covers
        both a fill and a cancel.
        """
        if not isinstance(order, dict):
            return 'unknown'
        status = str(order.get('status', '')).lower()
        if status == 'open':
            return 'open'
        if status == 'finished':
            finish_as = str(order.get('finish_as', '')).lower()
            if finish_as == 'filled':
                return 'filled'
            if finish_as in _FINISH_GONE:
                return 'gone'
            # finish_as missing/unrecognised but the order is done.
            return 'gone'
        return 'unknown'

    @staticmethod
    def order_normalize(raw):
        """Normalize an GateDEX order to ``{orderId, avgPrice, status}``.

        ``status`` stays GateDEX-native (``open``/``finished``) to match the other
        SDKs, which also surface exchange-native statuses; use
        :meth:`order_state` (or the raw ``finish_as``) to tell a fill from a
        cancel. ``avgPrice`` prefers ``fill_price`` and falls back to
        ``trade_value / |size|`` priced through ``quanto_multiplier``.
        """
        if not isinstance(raw, dict):
            return None
        oid = raw.get('id')
        if oid is None:
            return None
        avg_px = raw.get('fill_price') or raw.get('price')
        if not avg_px or float(avg_px) == 0:
            try:
                tv = float(raw.get('trade_value', 0))
                sz = float(raw.get('size', 0))
                if tv > 0 and sz != 0:
                    avg_px = str(tv / abs(sz))
            except (ValueError, TypeError, ZeroDivisionError):
                pass
        return {
            'orderId': oid,
            'avgPrice': avg_px,
            'status': raw.get('status'),
        }

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Build an GateDEX ``text`` client order id.

        GateDEX requires the ``t-`` prefix, at most 28 bytes after it, and the
        charset ``[0-9A-Za-z_-.]``. Uniqueness rides on the random suffix, so
        the label segment is truncated to fit the 30-char total.
        """
        random_suffix = str(common.random_digits(10))
        label = name_strategy if is_custom else symbol
        cleaned = re.sub(r'[^0-9a-zA-Z_.-]', '', str(label))
        return f"t-{cleaned[:18]}{random_suffix}"

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------

    def get_orderbook(self, symbol, limit=150, delay=-1):
        """Raw order book: ``{current, update, asks:[{s,p}], bids:[{s,p}]}``.

        ``s`` is a contract count and ``p`` a price string.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Normalized book: ``{"bids": [[price, qty], ...], "asks": [...]}``.

        ``qty`` is GateDEX's contract count (``s``); multiply by the contract's
        ``sizeMultiplier`` for a coin amount.
        """
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_order_book(params)
            if not self.is_success(response) or not isinstance(response, dict):
                return self.error_message

            raw_bids = response.get('bids') or []
            raw_asks = response.get('asks') or []

            def _levels(rows):
                levels = []
                for e in rows:
                    if not isinstance(e, dict):
                        continue
                    try:
                        levels.append([float(e.get('p', 0)), float(e.get('s', 0))])
                    except (TypeError, ValueError):
                        continue
                return levels

            bids = sorted(_levels(raw_bids), key=lambda x: x[0], reverse=True)
            asks = sorted(_levels(raw_asks), key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Best ask (or bid). ``0`` on an empty or crossed/locked book."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                value = cacheDict['value'] or {}
                bid, ask = value.get('bid', 0), value.get('ask', 0)
                if not bid or not ask or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': 10}
            response = self.session_unauth.get_order_book(params)
            if not self.is_success(response) or not isinstance(response, dict):
                raise Exception(response)
            asks = response.get('asks') or []
            bids = response.get('bids') or []
            if not asks or not bids:
                return 0
            bid = float(bids[0].get('p', 0))
            ask = float(asks[0].get('p', 0))
            # A locked or crossed book is not a tradable price.
            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """``(bid, ask)`` from one order-book call. ``(0, 0)`` when unusable."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                value = cacheDict['value'] or {}
                bid, ask = value.get('bid', 0), value.get('ask', 0)
                if not bid or not ask or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': 10}
            response = self.session_unauth.get_order_book(params)
            if not self.is_success(response) or not isinstance(response, dict):
                return 0, 0
            asks = response.get('asks') or []
            bids = response.get('bids') or []
            if not asks or not bids:
                return 0, 0
            bid = float(bids[0].get('p', 0))
            ask = float(asks[0].get('p', 0))
            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Raw public trades (bare list)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_trades(params)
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

        Public trades carry no ``side`` field: the taker side is the SIGN of
        ``size`` (positive buy / negative sell), so a negative size means the
        buyer was the maker. ``quantity`` is a contract count. Despite its
        name, ``create_time_ms`` is fractional SECONDS (live-verified equal to
        ``create_time``), so it is promoted to ms.
        """
        try:
            trades = self.get_market_trades(symbol, limit)
            if not self.is_success(trades) or not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                if not isinstance(trade, dict):
                    continue
                try:
                    ts = float(trade.get('create_time_ms')
                               or trade.get('create_time') or 0)
                    if 0 < ts < 10 ** 11:
                        ts *= 1000
                    raw_size = float(trade.get('size', 0))
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': abs(raw_size),
                        'timestamp': int(ts),
                        'is_buyer_maker': raw_size < 0,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Raw candlesticks (bare list of dicts).

        ``start_time``/``end_time`` are ms and are converted to the SECONDS
        GateDEX expects. GateDEX rejects ``limit`` when a from/to range is given, so
        the range wins.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            params = {
                'contract': self.reformat_symbol(symbol),
                'interval': _TIMEFRAME_MAP[timeframe],
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms and end_ms:
                params['from'] = int(start_ms // 1000)
                params['to'] = int(end_ms // 1000)
            else:
                params['limit'] = limit
            response = self.session_unauth.get_candlesticks(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field OHLCV rows ``[ts_ms, o, h, l, c, volume, quote_volume, trades]``.

        Sorted ascending. ``volume`` is base volume (``sum_real``, falling back
        to the contract count ``v`` when GateDEX omits it), ``quote_volume`` is
        ``sum`` (settle currency). GateDEX publishes no trade count, so the last
        field is 0. ``t`` arrives in seconds and is promoted to ms.

        Bypasses :meth:`get_klines` and builds params directly: GateDEX forbids
        ``limit`` alongside a from/to range, so the two are mutually exclusive.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_interval = _TIMEFRAME_MAP[timeframe]
            params = {
                'contract': self.reformat_symbol(symbol),
                'interval': native_interval,
            }
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms or end_ms:
                # GateDEX needs a bounded range; fill in whichever end is missing.
                span_ms = _TIMEFRAME_MINUTES[timeframe] * 60 * 1000 * int(limit or 200)
                if not end_ms:
                    end_ms = start_ms + span_ms
                if not start_ms:
                    start_ms = end_ms - span_ms
                params['from'] = int(start_ms // 1000)
                params['to'] = int(end_ms // 1000)
            else:
                params['limit'] = int(limit or 200)

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response) or not isinstance(response, list):
                return self.error_message

            normalized = []
            for c in response:
                if not isinstance(c, dict):
                    continue
                try:
                    ts = int(c.get('t', 0))
                    if ts < 10 ** 12:  # seconds -> ms
                        ts *= 1000
                    volume = c.get('sum_real')
                    if volume is None:
                        volume = c.get('v', 0)
                    normalized.append([
                        ts,
                        float(c.get('o', 0)),
                        float(c.get('h', 0)),
                        float(c.get('l', 0)),
                        float(c.get('c', 0)),
                        float(volume),
                        float(c.get('sum', 0) or 0),
                        0,  # GateDEX publishes no trade count
                    ])
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """All perp tickers (bare list)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """All 24h tickers in the unified nexrade schema (``[]`` on error).

        GateDEX's ticker list is a bare array keyed by ``contract``.
        ``change_percentage`` is ALREADY a percent (e.g. ``"11.79"`` = 11.79%),
        so it is fed straight through without rescaling. ``volume_24h`` is a
        contract count; ``volume_24h_base`` is base volume and
        ``volume_24h_quote`` quote volume. The payload carries no timestamp and
        no open price, so ``openPrice`` is derived as ``last - change_price``
        (exact, since GateDEX publishes the absolute change) and ``timestamp``
        stays 0.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                enriched = dict(r)
                symbol = enriched.get('contract')
                if symbol:
                    enriched['symbol'] = self.clean_symbol(symbol)
                if not enriched.get('open'):
                    try:
                        last = float(enriched.get('last') or 0)
                        change = float(enriched.get('change_price') or 0)
                        if last and change:
                            enriched['open'] = last - change
                    except (TypeError, ValueError):
                        pass
                rec = self.normalize_ticker_record(
                    enriched,
                    symbol_keys=('symbol', 'contract'),
                    bid_keys=('highest_bid', 'bidPrice', 'bid'),
                    ask_keys=('lowest_ask', 'askPrice', 'ask'),
                    high_keys=('high_24h', 'highPrice', 'high'),
                    low_keys=('low_24h', 'lowPrice', 'low'),
                    vol_keys=('volume_24h_base', 'volume_24h', 'volume'),
                    quote_vol_keys=('volume_24h_quote', 'volume_24h_settle',
                                    'volume_24h_usd', 'quoteVolume'),
                    change_keys=('change_price', 'priceChange'),
                    change_pct_keys=('change_percentage', 'priceChangePercent'),
                    ts_keys=('timestamp',),  # GateDEX tickers carry no timestamp
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        """Raw contract list (bare list of ~900 contract dicts)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                cached = cacheDict.get('value')
                # Only a non-empty LIST record is usable. A poisoned write —
                # a reverse-proxy/WAF JSON object that passed is_success
                # (anything without GateDEX's `label` key does), or an empty
                # list — would otherwise blind every caller for the cache
                # window with no error logged. Skip it and refetch live.
                if isinstance(cached, list) and cached:
                    return cached
        try:
            response = self.session_unauth.get_contracts({})
            # Shape-check before trusting (and never cache) the payload:
            # is_success only rejects GateDEX's own `label` errors, so a
            # reverse-proxy error JSON or an empty list would sail through,
            # get cached for 9999s, and surface downstream as a silent
            # "no symbols". A contracts endpoint with no rows is a fault,
            # not data — raise so log_error reports it.
            if (self.is_success(response)
                    and isinstance(response, list) and response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map keyed by the UNIFIED symbol (``BTCUSDT``).

        ``symbol=None`` returns every tradable contract; a single symbol
        (``BTCUSDT``, ``btc_usdt`` or the native ``BTC_USDT``) returns just
        that entry, falling back to the cached PRECISIONS record when the
        contract list has no match. Unknown symbols return ``{}``. ``delay`` is
        the freshness window for the contract list.

        Quantity semantics follow the canonical MEXC struct: ``mintradingQty``
        and ``maxtradingQty`` are BASE-UNITS (contracts x ``quanto_multiplier``)
        while ``orderSizeMin``/``orderSizeMax`` keep the raw contract counts
        that :meth:`place_order` actually sends. ``sizeMultiplier`` is coins per
        contract. ``mintradeUSDT``/``maxPositionUSDT`` are priced off the live
        ticker bid, falling back to the contract's own ``index_price``; an
        unpriced entry stays permissive (``0.0``) rather than inventing a floor
        that would block orders.

        Contracts are filtered to ``status == 'trading'`` and not
        ``in_delisting``. Live that is every row (919/919 — ``type`` is always
        ``direct``, ``is_pre_market`` always false and ``contract_type`` always
        the empty string, so neither can filter either), so the guard is
        defensive rather than reducing; it exists because GateDEX is a young
        venue and delisting/pre-market rows would otherwise be tradable here.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _decimals(value, default=0):
            """Decimal places in a step/round value.

            ``common.decimals_from_step`` reads the raw string GateDEX sends
            (``"0.000000001"``) without a float round-trip, so it survives the
            11-decimal tick on the smallest contracts. The ``default`` covers
            whole-number steps like ``quanto_multiplier`` ``"100"``.
            """
            if value in (None, ''):
                return default
            try:
                return common.decimals_from_step(value)
            except (TypeError, ValueError, AttributeError):
                return default

        def _process_symbol_info(info, price):
            multiplier = float(info.get('quanto_multiplier') or 0) or 0.0
            order_size_min = float(info.get('order_size_min') or 0)
            order_size_max = float(info.get('order_size_max') or 0)
            min_qty = order_size_min * multiplier
            max_qty = order_size_max * multiplier if order_size_max else None
            return {
                'pricePrecision': _decimals(info.get('order_price_round'), 1),
                # qtyPrecision describes the BASE-unit quantity, i.e. the
                # coins-per-contract multiplier's own decimals — the unit the
                # shared sizing helpers (common.adjust_quantity,
                # calculate_close_position_quantity) work in. Read the raw
                # string, not the float, so 1e-05 style values survive.
                'qtyPrecision': _decimals(info.get('quanto_multiplier'), 0),
                'minStepPrice': float(info.get('order_price_round') or 0),
                'minStepQty': multiplier,
                'sizeMultiplier': multiplier,
                'contractMultiplier': multiplier,
                # The 12 enable_decimal contracts (ETH/SOL/XRP/TRX/PEPE/…) ship
                # order_size_min 0, so min_qty/mintradeUSDT stay 0.0. That is
                # deliberate: their real floor is a notional the API does not
                # publish, and inventing one would reject valid orders —
                # callers compare `notional >= mintradeUSDT`, which a 0.0 floor
                # leaves permissive. enableDecimal tells them the size may be
                # fractional; orderSizeMin keeps the raw contract count.
                'mintradeUSDT': min_qty * price if price > 0 else 0.0,
                'mintradingQty': min_qty,
                'maxtradingQty': max_qty,
                'maxPositionUSDT': (max_qty * price
                                    if max_qty and price > 0 else 0.0),
                'minLever': int(float(info.get('leverage_min') or 1)),
                'maxLever': int(float(info.get('leverage_max') or 1)),
                # Contract-count bounds — the unit place_order() sends.
                'orderSizeMin': order_size_min,
                'orderSizeMax': order_size_max,
                'enableDecimal': bool(info.get('enable_decimal', False)),
                'maintenanceRate': float(info.get('maintenance_rate') or 0),
                'orderPriceDeviate': float(info.get('order_price_deviate') or 0),
                'makerFeeRate': float(info.get('maker_fee_rate') or 0),
                'takerFeeRate': float(info.get('taker_fee_rate') or 0),
                'nativeSymbol': info.get('name', ''),
            }

        def _entries(price_lookup):
            for info in items:
                if not isinstance(info, dict):
                    continue
                # Skip anything not currently tradable.
                if str(info.get('status', '')).lower() != 'trading':
                    continue
                if info.get('in_delisting'):
                    continue
                native = info.get('name', '')
                key = _precision_key(native)
                if not key:
                    continue
                price = price_lookup.get(key) or _fallback_price(info)
                try:
                    yield key, native, _process_symbol_info(info, price)
                except (TypeError, ValueError, KeyError):
                    continue

        def _fallback_price(info):
            # The ticker feed is the live price, but every contract also
            # carries index_price/mark_price/last_price inline — use those if
            # the ticker lookup missed. 0.0 keeps the entry permissive.
            for field in ('index_price', 'mark_price', 'last_price'):
                try:
                    value = float(info.get(field) or 0)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    return value
            return 0.0

        def _price_lookup():
            """{unified symbol: live bid} from the ticker feed."""
            lookup = {}
            tickers = self.get_tickers(9999)
            if not isinstance(tickers, list) or not self.is_success(tickers):
                return lookup
            for t in tickers:
                if not isinstance(t, dict):
                    continue
                key = _precision_key(t.get('contract'))
                if not key:
                    continue
                try:
                    price = float(t.get('highest_bid') or t.get('last') or 0)
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    lookup[key] = price
            return lookup

        config = {}
        symbol_details = self.get_symbol_details(delay)
        # get_symbol_details funnels failures through log_error, which can hand
        # back None/error_message — guard the type before is_success().
        if not isinstance(symbol_details, list) or not self.is_success(symbol_details):
            return config
        items = symbol_details

        prices = _price_lookup()

        if symbol is None:
            for key, _native, entry in _entries(prices):
                config[key] = entry
            return config

        wanted = _precision_key(symbol)
        for key, _native, entry in _entries(prices):
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # empty dict when the symbol is unknown

    def get_funding_rate(self, symbol, limit=1):
        """Most recent funding rate record(s): ``[{'r': rate, 't': ts}, ...]``."""
        try:
            params = {'contract': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response) and isinstance(response, list) and response:
                return response[0] if limit == 1 else response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """``{'funding_rate', 'next_funding_time', 'mark_price'}`` or error_message."""
        try:
            contract = self.session_unauth.get_contract(
                {'contract': self.reformat_symbol(symbol)})
            if (isinstance(contract, dict) and self.is_success(contract)
                    and contract.get('funding_rate') not in (None, '')):
                return {
                    'funding_rate': float(contract['funding_rate']),
                    'next_funding_time': self._next_funding_ms(contract.get('funding_next_apply')),
                    'mark_price': float(contract.get('mark_price') or 0),
                }
            # History is a fallback only: its rate is already settled.
            raw = self.get_funding_rate(symbol)
            if not isinstance(raw, dict) or raw.get('r') in (None, ''):
                return self.error_message
            return {'funding_rate': float(raw['r']), 'next_funding_time': 0, 'mark_price': 0.0}
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Account & positions
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        """Perp account (bare object). Every money field is a STRING."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USDT', delay=-1):
        """Keep the (available, total) tuple. Check last_error_class for a failed read."""
        self.last_error_class, self.last_error_types = '', []
        try:
            wallet = self.get_account_wallet(delay)
            if isinstance(wallet, dict) and self.is_success(wallet):
                available = _order_number(wallet.get('available'))
                total = _order_number(wallet.get('total'))
                if available is not None and total is not None:
                    return available, total
        except Exception as e:
            self.log_error(e)
        if not self.last_error_class:
            self.last_error_class = 'BalanceUnavailable'
        return 0, 0

    def my_position(self, delay=-1):
        """All positions (bare list of ``Position``).

        One-way and hedge legs both come back here; ``mode`` on each record is
        ``single``/``dual_long``/``dual_short``. ``size`` is a signed contract
        count and is ``"0"`` for symbols with no position.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.list_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(),
                    self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema (``[]`` on error).

        GateDEX has no margin-mode field on a position: ``leverage == "0"`` MEANS
        cross margin, with the multiple in ``cross_leverage_limit``. Both are
        resolved here into ``marginMode`` and an effective ``leverage`` before
        normalizing, because the shared defaults would otherwise read
        ``Position.mode`` (``single``/``dual_long``) as a margin mode and report
        ``0`` leverage for every cross position.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            out = []
            for r in self.unwrap_positions_response(raw):
                if not isinstance(r, dict):
                    continue
                try:
                    isolated_lev = float(r.get('leverage') or 0)
                    cross_lev = float(r.get('cross_leverage_limit') or 0)
                    enriched = {
                        **r,
                        'marginMode': 'isolated' if isolated_lev > 0 else 'cross',
                        'effectiveLeverage': isolated_lev or cross_lev,
                    }
                    rec = self.normalize_position_record(
                        enriched,
                        symbol_keys=('contract',),
                        leverage_keys=('effectiveLeverage',),
                        margin_mode_keys=('marginMode',),
                        notional_keys=('value',),
                        position_side_keys=('mode',),
                        ts_keys=('update_time',),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Position close history via ``GET /position_close``."""
        cache_key = self._user_key(symbol or 'all')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['from'] = int(start_ms // 1000)
            if end_ms:
                params['to'] = int(end_ms // 1000)
            response = self.session_auth.get_position_close(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, is_cross=True):
        """Set leverage, and with it the margin mode.

        GateDEX derives the mode from the value: ``leverage != 0`` selects
        ISOLATED (and ``cross_leverage_limit`` is then ignored), while
        ``leverage == 0`` selects CROSS with the multiple carried by
        ``cross_leverage_limit``. ``is_cross=True`` (the default) therefore
        sends ``leverage=0&cross_leverage_limit=N``.

        Params go on the QUERY string of a POST with an empty body.
        """
        try:
            params = {'contract': self.reformat_symbol(symbol)}
            if is_cross:
                params['leverage'] = 0
                params['cross_leverage_limit'] = str(leverage)
            else:
                params['leverage'] = str(leverage)
            response = self.session_auth.update_position_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_position_mode(self, dual_mode=True):
        """Switch hedge (``True``) / one-way (``False``) via ``POST /dual_mode``.

        Requires no open positions and no pending orders. Returns the updated
        account object.
        """
        try:
            params = {'dual_mode': bool(dual_mode)}
            response = self.session_auth.set_position_mode(params)
            if self.is_success(response):
                self.is_hedge_mode = bool(dual_mode)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_margin_mode(self, symbol, mode='cross'):
        """Switch a contract between ``ISOLATED`` and ``CROSS`` (JSON body)."""
        try:
            params = {
                'contract': self.reformat_symbol(symbol),
                'mode': str(mode).upper(),
            }
            endpoint = ('set_dual_cross_mode' if self.is_hedge_mode
                        else 'set_cross_mode')
            response = getattr(self.session_auth, endpoint)(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def update_position_margin(self, symbol, change, dual_side=None):
        """Add/remove isolated margin. ``change`` is signed (negative removes).

        In hedge mode ``dual_side`` (``dual_long``/``dual_short``) is required.
        """
        try:
            params = {'contract': self.reformat_symbol(symbol), 'change': str(change)}
            if self.is_hedge_mode:
                params['dual_side'] = dual_side or 'dual_long'
                response = self.session_auth.update_dual_position_margin(params)
            else:
                response = self.session_auth.update_position_margin(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def _contract_meta(self, symbol):
        """Precision entry for one symbol, fetching the map on demand.

        :meth:`place_order` needs the contract's size rules (whether
        fractional contract counts are allowed, and coins-per-contract).
        ``Base.load_symbols`` is idempotent, so this is free after the first
        call and retries after a failed one. ``{}`` when nothing resolves.
        """
        if not getattr(self, 'symbol_details', None):
            self.load_symbols()
        key = str(symbol or '').upper().replace('_', '').replace('-', '')
        entry = (self.symbol_details or {}).get(key)
        if not entry:
            entry = (self.get_precision(symbol) or {}).get(key) or {}
        return entry if isinstance(entry, dict) else {}

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='crossed', clientOid=None):
        """Place a perp order.

        ``size`` is a CONTRACT COUNT (not coins) — one contract is the
        symbol's ``sizeMultiplier`` coins. The sign is derived from ``side``
        (buy positive / sell negative), so callers pass a magnitude. Whole
        numbers everywhere except the 12 ``enable_decimal`` contracts
        (ETH/SOL/XRP/TRX/PEPE/…), which also accept fractions; that flag is
        read from :meth:`get_precision` rather than assumed.

        ``orderType='market'`` sends ``price="0"`` with ``tif="ioc"``, which is
        how GateDEX expresses a market order. ``force`` maps to ``tif``:
        ``post_only`` -> ``poc``, plus ``gtc``/``ioc``/``fok``.

        ``size == 0`` with ``reduce=True`` is a CLOSE order: one-way mode sets
        ``close=true``, hedge mode sets ``auto_size`` (selling closes the long
        leg, buying closes the short one).

        ``marginMode`` is accepted for cross-SDK signature compatibility but is
        not an order-level field here — margin mode is set per position via
        :meth:`set_leverage` / :meth:`set_margin_mode`.
        """
        try:
            try:
                qty = float(size)
            except (TypeError, ValueError):
                return self.skip_message

            # Whole sizes never need contract metadata, so the common path
            # costs no extra request; only a fractional size has to ask the
            # contract whether it permits one.
            whole = int(qty)
            if abs(qty - whole) > 1e-9:
                if self._contract_meta(symbol).get('enableDecimal'):
                    contracts = qty
                else:
                    # This venue takes whole contracts (or its metadata is
                    # unavailable). Truncating would be unsafe in both
                    # directions — a fractional OPEN would round to 0 and read
                    # as a close, and a fractional REDUCE would round to 0 and
                    # close the ENTIRE position. Refuse instead of guessing.
                    self.log(f"*SKIP* place_order | {symbol} takes whole "
                             f"contracts, got size={size}")
                    return self.skip_message
            else:
                contracts = whole

            is_sell = str(side).lower().startswith('s')
            is_close = float(contracts) == 0
            if is_close and not reduce:
                # A zero size only means anything as a close; anything else is
                # a caller bug and would be rejected as SIZE_TOO_SMALL anyway.
                return self.skip_message

            params = {
                'contract': self.reformat_symbol(symbol),
                'tif': _TIF_MAP.get(str(force).lower(), 'gtc'),
                'reduce_only': bool(reduce),
            }
            if str(orderType).lower() == 'market':
                params['price'] = '0'
                params['tif'] = 'ioc'
            else:
                params['price'] = str(price)

            if is_close:
                params['size'] = '0'
                if self.is_hedge_mode:
                    params['auto_size'] = 'close_long' if is_sell else 'close_short'
                else:
                    params['close'] = True
            else:
                # GateDEX's size/sign schema is string-typed; float_to_str keeps
                # 5.0 as "5" while still emitting "0.5" for the decimal ones.
                signed = -abs(float(contracts)) if is_sell else abs(float(contracts))
                params['size'] = common.float_to_str(signed)

            if clientOid:
                params['text'] = str(clientOid)[:30]

            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Fetch one order by numeric id or by ``text`` client oid.

        ``symbol`` is unused — GateDEX's single-order route is keyed only by
        ``order_id`` — but is kept for the cross-SDK signature. Note the docs'
        caveat: a custom ``text`` is only resolvable while the order is in the
        book and for ~60s after it finishes; after that only the numeric id
        works.
        """
        oid = orderId if orderId is not None else clientOid
        if delay > 0 and oid is not None:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(oid)))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if oid is None:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order({'order_id': str(oid)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(str(oid)), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Open orders for one contract (bare list)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(),
                self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                'status': 'open',  # required by GateDEX
                'contract': self.reformat_symbol(symbol),
                'limit': 100,
            }
            response = self.session_auth.list_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_all_orders(self, status='open', symbol=None, limit=100, delay=-1):
        """Order list across contracts. ``status`` must be ``open``/``finished``."""
        cache_key = self._user_key(f"{status}:{symbol or 'all'}")
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'status': status, 'limit': limit}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            response = self.session_auth.list_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(), cache_key,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, startTime=None, endTime=None,
                           limit=100, delay=-1):
        """Finished orders. Uses ``/orders_timerange`` when a time window is given.

        ``GET /orders`` only reaches back 6 months; ``/orders_timerange`` goes
        further but requires the range.
        """
        cache_key = self._user_key(f"hist:{symbol or 'all'}")
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms and end_ms:
                params = {
                    'status': 'finished',
                    'limit': limit,
                    'start': int(start_ms // 1000),
                    'end': int(end_ms // 1000),
                }
                if symbol:
                    params['contract'] = self.reformat_symbol(symbol)
                response = self.session_auth.list_orders_timerange(params)
            else:
                params = {'status': 'finished', 'limit': limit}
                if symbol:
                    params['contract'] = self.reformat_symbol(symbol)
                response = self.session_auth.list_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(), cache_key,
                    response, 100)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, limit=100, delay=-1):
        """Personal fill records (bare list)."""
        cache_key = self._user_key(symbol or 'all')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_my_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), cache_key,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by numeric id or ``text`` client oid."""
        try:
            oid = orderId if orderId is not None else clientOid
            if not _order_valid_id(oid):
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order({'order_id': str(oid)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _as_id_list(value):
        """Validate the whole batch. None means omitted; a bad entry invalidates it."""
        if value is None:
            return []
        items = value if isinstance(value, (list, tuple, set)) else [value]
        if not all(_order_valid_id(item) for item in items):
            return None
        return [str(item) for item in items]

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel orders for one contract.

        With no ids this cancels EVERY open order on the contract
        (``DELETE /orders?contract=...``). With ids it uses the batch-cancel
        route, which takes a bare JSON array of id strings. ``clientOid`` values
        are accepted too — GateDEX resolves a ``text`` wherever it accepts an
        ``order_id`` — and are normalised to the mandatory ``t-`` prefix.
        Each id argument may be a single value or a collection.
        """
        try:
            ids = self._as_id_list(orderId)
            clients = self._as_id_list(clientOid)
            if ids is None or clients is None or not isinstance(symbol, str) or not symbol.strip():
                return self.skip_message
            ids.extend(o if o.startswith('t-') else f't-{o}' for o in clients)
            if ids:
                response = self.session_auth.cancel_batch_orders(ids)
            else:
                response = self.session_auth.cancel_all_orders(
                    {'contract': self.reformat_symbol(symbol)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, contract=None):
        """Cancel every open order on the account.

        ``contract=None`` (the default) cancels across all contracts; pass a
        symbol to scope it.
        """
        try:
            params = {}
            if contract is not None:
                if not isinstance(contract, str) or not contract.strip():
                    return self.skip_message
                params['contract'] = self.reformat_symbol(contract)
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None,
                     newClientOid=None):
        """Amend price and/or size natively (``PUT /orders/{order_id}``).

        Unlike Gate, GateDEX supports a real amend, so the chasing loops re-price
        in place instead of cancel-and-replace (which would lose queue
        priority).

        Two GateDEX specifics are handled here: ``size`` is SIGNED and the amend
        must keep the original side, while callers pass a positive magnitude —
        so the sign is read off the live order. And the amended ``size`` is the
        TOTAL including any already-filled part, which the original qty
        satisfies.
        """
        try:
            oid = orderId if orderId is not None else clientOid
            if oid is None:
                raise Exception("Null Id and Oid")

            if not _order_valid_id(oid):
                return self.skip_message
            current = self.session_auth.get_order({'order_id': str(oid)})
            if not isinstance(current, dict) or not self.is_success(current):
                return self.error_message
            size = _order_number(current.get('size'))
            # A text lookup returns the numeric exchange ID plus the client text.
            identifier = current.get('text') if clientOid is not None and orderId is None else current.get('id')
            if (not size or str(identifier) != str(oid)
                    or current.get('contract', self.reformat_symbol(symbol)) != self.reformat_symbol(symbol)
                    or self.order_state(current) != 'open'):
                return self.skip_message
            sign = -1 if size < 0 else 1

            params = {'order_id': str(oid)}
            if newSize is not None:
                magnitude = _order_number(newSize)
                if not magnitude:
                    return self.skip_message
                magnitude = abs(magnitude)
                # Only a fractional newSize needs the contract metadata — same
                # cheap-path reasoning as place_order.
                whole = int(magnitude)
                if abs(magnitude - whole) > 1e-9:
                    if self._contract_meta(symbol).get('enableDecimal'):
                        sized = magnitude
                    else:
                        # Shrinking a fractional amend to 0 would resize the
                        # order to nothing and cancel it outright.
                        self.log(f"*SKIP* modify_order | {symbol} takes whole "
                                 f"contracts, got newSize={newSize}")
                        return self.skip_message
                else:
                    sized = whole
                params['size'] = common.float_to_str(sized * sign)
            if newPrice is not None:
                params['price'] = str(newPrice)
            if newClientOid:
                params['amend_text'] = str(newClientOid)[:30]

            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def countdown_cancel_all(self, timeout=30, symbol=None):
        """Dead-man's switch: auto-cancel all open orders after ``timeout`` seconds.

        ``timeout=0`` cancels the countdown.
        """
        try:
            params = {'timeout': int(timeout)}
            if symbol:
                params['contract'] = self.reformat_symbol(symbol)
            response = self.session_auth.countdown_cancel_all(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        """Place a post-only limit order to OPEN and wait for it to be accepted."""
        try:
            return _order_chase(self, symbol, qty, price_precision, is_long, False, fill=False, price=price)
        except Exception as e:
            return self.log_error(e)

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        """Place a post-only reduce-only limit order to CLOSE and wait."""
        try:
            return _order_chase(self, symbol, qty, price_precision, is_long, True, fill=False, price=price)
        except Exception as e:
            return self.log_error(e)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        """Retry a post-only limit order, re-pricing from the book each pass."""
        try:
            return _order_submit(self, symbol, qty, side, reduce, price_precision, is_long, price=temp_price)
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        """Place an aggressive order that is expected to fill immediately.

        ``is_market=True`` crosses the spread and sends ``price="0"`` with
        ``tif="ioc"`` — GateDEX's market order. Otherwise it is a post-only limit.
        """
        try:
            return _order_submit(self, symbol, qty, side, reduce, price_precision, is_long, market=is_market)
        except Exception as e:
            return self.log_error(e)

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open and chase to a fill, amending price while the order rests."""
        try:
            return _order_chase(self, symbol, qty, price_precision, is_long, False, fill=True, market=is_market)
        except Exception as e:
            return self.log_error(e)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close and chase to a fill, amending price while the order rests."""
        try:
            return _order_chase(self, symbol, qty, price_precision, is_long, True, fill=True, market=is_market)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        """Cancel until the order is confirmed gone."""
        try:
            if not _order_valid_id(orderid):
                return self.skip_message
            for stop in _order_attempts(self):
                status = self.get_order(symbol, orderid, delay=0)
                if status == self.skip_message:
                    return status
                if isinstance(status, dict) and status != self.error_message and str(status.get('id')) != str(orderid):
                    return self.error_message
                state = self.order_state(status)
                if state in ('gone', 'filled'):
                    return None
                if state == 'open' and monotonic() < stop:
                    result = self.cancel_order(symbol, orderid)
                    if result == self.skip_message:
                        return result
                    if (isinstance(result, dict) and str(result.get('id')) == str(orderid)
                            and self.order_state(result) in ('gone', 'filled')):
                        return None
                sleep(min(1, max(0, stop - monotonic())))
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[],
                           skip_price=0, all_order={}):
        """Cancel every open order on one side of one contract.

        Side comes from the SIGN of ``size`` (GateDEX has no ``side`` field) and
        the reduce flag from ``is_close``/``is_reduce_only``. ``all_order`` may
        be passed in to avoid a re-fetch; it must already be the order list.
        """
        try:
            if not isinstance(symbol, str) or not symbol.strip():
                return False
            if orders_id is None or orders_id == []:
                if all_order == {}:
                    all_order = self.get_pending_orders(symbol=symbol)
                if not isinstance(all_order, list):
                    return False
                targets = []
                contract = self.reformat_symbol(symbol)
                for order in all_order:
                    if not isinstance(order, dict) or order.get('contract') != contract:
                        continue
                    size = _order_number(order.get('size'))
                    if not size or ('BUY' if size > 0 else 'SELL') != str(side).upper():
                        continue
                    if bool(order.get('is_close') or order.get('is_reduce_only')) != bool(reduce):
                        continue
                    if skip_price and _order_number(order.get('price')) == _order_number(skip_price):
                        continue
                    if _order_valid_id(order.get('id')):
                        targets.append(order['id'])
            else:
                targets = self._as_id_list(orders_id)
            if targets:
                self.cancel_orders(symbol, targets)
                sleep(0.5)
        except Exception as e:
            self.log_error(e)
        return False


if __name__ == "__main__":
    import env

GateperpdexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO