"""Lighter (zkLighter) perpetual-futures SDK.

Lighter (``https://lighter.xyz``) is a zk-rollup perps DEX; REST lives at
``https://mainnet.zklighter.elliot.ai/api/v1`` (``testnet.zklighter.elliot.ai``
for testnet). One envelope everywhere::

    {"code": 200, ...}                       success (top level)
    {"code": 21xxx, "message": "..."}        business failure (HTTP 400)

Things that bite, all read off the live API / official SDK:

* **There is NO api key string.** Credentials are ``(account_index,
  api_key_index, api_private_key)``. Reads of private order routes need a
  short-lived ``Authorization`` token (``expiry:account:apikey:hex``) produced
  by the official ``lighter`` package's compiled Go signer; writes are L2
  transactions signed by the same signer and POSTed form-urlencoded to
  ``/sendTx``. The signer is created lazily here when ``account_index`` +
  ``secret`` are configured — without it every order method logs and returns
  ``skip_message``. Public market data and the account snapshot (balance,
  positions — both keyed by account index) work with zero credentials.
* **Amounts and prices are per-market fixed-point integers**:
  ``base_amount = size * 10**supported_size_decimals`` and
  ``price = price * 10**supported_price_decimals`` from orderBookDetails.
  The nonce comes from ``GET /nextNonce`` before every transaction; the
  venue rejects a reused nonce (21104) so a failed send re-fetches and
  re-signs once.
* **Symbols are the bare base asset** — ``ETH``, ``BTC``, ``KIOXIA`` — always
  quoted in USDC. ``reformat_symbol`` maps ``BTCUSDT`` -> ``BTC`` through an
  alias table built from orderBookDetails (positional stripping cannot invert
  names like ``KIOXIA`` safely, and several listings carry no quote suffix).
* **sendTx is asynchronous** — ``{"code": 200, "tx_hash": ...}`` means
  ACCEPTED, not executed. The response carries no order id, so the client
  order index (a uint48 we generate) is echoed onto the response and
  :meth:`get_order` matches it via ``client_order_index`` on the order feed.
* **No real market orders.** ``ORDER_TYPE_MARKET`` still carries a price and
  is executed as a crossing order; :meth:`place_order` crosses with a 1.5%
  buffer off the book (Extended-style) and lets the venue reject anything
  wilder than 5% from mark.
* **Candle resolutions are whitelisted**: only ``1m/5m/15m/30m/1h/4h/12h/1d``
  exist. Other timeframes return HTTP 200 with an EMPTY candle list — read as
  a dead market by a bot — so ``get_klines`` refuses them outright.
* **orderBookOrders returns FLAT individual orders**, not levels;
  :meth:`get_orderbook_normalize` aggregates ``remaining_base_amount`` per
  price into proper depth rows.
* **No tickers route.** 24h stats ride on orderBookDetails per market
  (``daily_*``, ``open_interest``, mark/index prices); ``get_tickers``
  projects them out. Funding rates come from a venue-level
  ``/funding-rates`` feed (rates across binance/bybit/hyperliquid/lighter —
  filtered to ``exchange == 'lighter'``).
* **One position per market** (netting; ``sign`` 1 long / -1 short on the
  position row) — no hedge mode.
* **set_leverage signs the initial margin fraction**, not the leverage: the
  tx takes ``10000/leverage`` in percent scale (20x -> ``500``). Note the
  account snapshot's per-position ``initial_margin_fraction`` uses PERCENT
  units instead (``5.00`` -> 20x) — two different scales in one API.
* **No position-history route** — :meth:`get_historical_position` returns
  ``accountInactiveOrders`` (filled/canceled history) instead.
* Error codes are top-level ints on HTTP 400; the taxonomy in
  :data:`EXCHANGE_INFO` keys on both the numeric code and the message text.
  ``21104 invalid nonce`` and ``23000 Too Many Requests`` are deliberately
  absent so they retry.
"""

import os
import sys
import re
from pathlib import Path
import time
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta

import requests

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.lighter import LighterFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> Lighter ``resolution``. The venue serves ONLY
# these eight (docs enum); anything else answers HTTP 200 with an EMPTY candle
# list, which a bot would read as a quiet market rather than an unsupported
# interval — so get_klines refuses them outright instead.
_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '12h': '12h', '1d': '1d',
}

# Order states (raw). All terminal cancels share the ``canceled-`` prefix —
# matched with startswith so a new cancel reason cannot stall loop_cancel.
_OPEN_STATES = ('in-progress', 'pending', 'open')
_DONE_STATES = ('filled',)
_GONE_STATES = ('canceled', 'canceled-post-only')

# Crossing buffer for market orders (Extended's own UI choice) and the hard
# cap the venue's accidental-price / too-far-from-mark checks allow around
# mark price.
_MARKET_CROSS_BUFFER = 0.015
_MARKET_PRICE_CAP = 0.05

# Initial margin fraction scale for UpdateLeverage transactions: the tx takes
# ``10000/leverage`` in PERCENT units (20x -> 500). The account
# snapshot's per-position ``initial_margin_fraction`` is the same PERCENT
# scale (``5.00`` -> 20x) — one scale for both directions.
_IMF_SCALE = 10 ** 4

# client_order_index is a uint48; ms-timestamp << 4 plus a per-instance seq
# nibble keeps rapid placements unique inside one process.
_CLIENT_SEQ_MAX = 0xF

# Market statuses that are tradable now. ``in-settlement`` / ``settled`` /
# ``waiting-for-settlement`` / ``inactive`` markets are excluded from
# precision and tickers.
_LIVE_STATUS = 'active'

# Order statuses that read as open (compared lower-cased). Everything else on
# the order feed is terminal; cancels all share the ``canceled`` prefix.
_PENDING_STATUS_PREFIX = ('in-progress', 'pending', 'open')

# Default window for order-history / fills lookups (seconds).
_HISTORY_WINDOW_SEC = 30 * 86400


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the INHERITED Base._default_handle_error
# returns self.skip_message on a match and self.error_message (after
# `error_waiting`) otherwise. Numeric keys match token-anchored, text keys
# case-insensitively (see Base._classify_error). Codes come from the venue's
# published error table (data-structures-constants-and-errors).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    'supports_hedge': 'false',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    # Per-func data sentinels returned on error (get_price → 0, etc.). The
    # handler applies them BEFORE skip/error routing so a rejected market
    # never yields a skip dict where a zero belongs.
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        # ── validation / parameter ──────────────────────────────────────
        '20001': (INVALID_ORDER, GENERAL_ERROR),    # invalid parameter
        '20008': (NOT_SUPPORTED, GENERAL_ERROR),    # order book delisted
        # ── auth / keys ─────────────────────────────────────────────────
        '20013': (AUTHENTICATION, GENERAL_ERROR),   # invalid auth
        '21108': (PERMISSION_DENIED, GENERAL_ERROR),  # run changePubKey first
        '21109': (AUTHENTICATION, GENERAL_ERROR),   # api key not found
        '21110': (AUTHENTICATION, GENERAL_ERROR),   # invalid api key index
        '21120': (AUTHENTICATION, GENERAL_ERROR),   # invalid signature
        # ── account ─────────────────────────────────────────────────────
        '21100': (OPERATION_FAILED, GENERAL_ERROR),  # account not found
        '21133': (INVALID_LEVERAGE, TRADE_ERROR),   # leverage change rejected
        # ── collateral / margin ─────────────────────────────────────────
        '21301': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # not enough collateral
        '21304': (INSUFFICIENT_FUNDS, TRADE_ERROR),  # not enough asset balance
        '21507': (INSUFFICIENT_MARGIN, TRADE_ERROR),  # below maintenance margin
        '21508': (INSUFFICIENT_MARGIN, TRADE_ERROR),  # below initial margin
        # ── order placement ────────────────────────────────────────────
        '21600': (ORDER_NOT_FOUND, TRADE_ERROR),    # not an active limit order
        '21601': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # order book full
        '21602': (BAD_SYMBOL, GENERAL_ERROR),       # invalid market index
        '21603': (INVALID_SIZE, TRADE_ERROR),       # invalid min amounts for market
        '21604': (INVALID_LEVERAGE, TRADE_ERROR),   # invalid margin fractions for market
        '21605': (NOT_SUPPORTED, TRADE_ERROR),      # invalid market status
        '21613': (INVALID_LEVERAGE, TRADE_ERROR),   # invalid margin mode
        '21614': (POSITION_NOT_FOUND, TRADE_ERROR),  # no position found
        '21631': (NOT_SUPPORTED, TRADE_ERROR),      # outside trading window
        '21638': (NOT_SUPPORTED, TRADE_ERROR),      # order book frozen
        # ── order fields ────────────────────────────────────────────────
        '21700': (ORDER_NOT_FOUND, TRADE_ERROR),    # invalid order index
        '21701': (INVALID_SIZE, TRADE_ERROR),       # invalid base amount
        '21702': (INVALID_PRICE, TRADE_ERROR),      # invalid price
        '21706': (INVALID_SIZE, TRADE_ERROR),       # invalid base or quote amount
        '21707': (PERMISSION_DENIED, TRADE_ERROR),  # account is not owner of the order
        '21708': (ORDER_NOT_FOUND, TRADE_ERROR),    # order is empty
        '21709': (ORDER_NOT_FOUND, TRADE_ERROR),    # order is inactive
        '21710': (INVALID_ORDER_TYPE, TRADE_ERROR),  # unsupported order type
        '21711': (INVALID_ORDER, TRADE_ERROR),      # invalid expiry
        '21712': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # queued cancel-all request exists
        '21713': (INVALID_ORDER, TRADE_ERROR),      # invalid cancel-all time in force
        '21714': (INVALID_ORDER, TRADE_ERROR),      # invalid cancel-all time
        '21715': (ORDER_NOT_FOUND, TRADE_ERROR),    # not an active order
        '21716': (ORDER_NOT_FOUND, TRADE_ERROR),    # order is not expired
        '21717': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max active orders (account)
        '21718': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max active orders (market)
        '21719': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max pending order count
        '21720': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max pending orders per market
        '21721': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max twap order count
        '21722': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),  # max conditional order count
        '21723': (INVALID_ORDER, TRADE_ERROR),      # invalid account health
        '21724': (INVALID_ORDER, TRADE_ERROR),      # invalid liquidation size
        '21725': (INVALID_PRICE, TRADE_ERROR),      # invalid liquidation price
        '21726': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # insurance fund partial liquidation
        '21727': (INVALID_ORDER, TRADE_ERROR),      # invalid client order index
        '21728': (INVALID_ORDER, TRADE_ERROR),      # client order index exists
        '21729': (INVALID_PRICE, TRADE_ERROR),      # invalid order trigger price
        '21730': (INVALID_ORDER, TRADE_ERROR),      # order status is not pending
        '21731': (INVALID_ORDER, TRADE_ERROR),      # order can not be triggered
        '21732': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # reduce only increases position
        '21733': (INVALID_PRICE, TRADE_ERROR),      # accidental price
        '21734': (INVALID_PRICE, TRADE_ERROR),      # limit price too far from mark
        '21735': (INVALID_PRICE, TRADE_ERROR),      # SL/TP price too far from trigger
        '21736': (INVALID_ORDER, TRADE_ERROR),      # invalid order trigger status
        '21737': (INVALID_ORDER, TRADE_ERROR),      # invalid order status
        '21738': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # invalid reduce-only direction
        '21739': (INSUFFICIENT_MARGIN, TRADE_ERROR),  # not enough margin for order
        '21740': (REDUCE_ONLY_REJECTED, TRADE_ERROR),  # invalid reduce-only mode
        '21748': (INVALID_ORDER, TRADE_ERROR),      # margin mode conflicts
        '21751': (INVALID_ORDER, TRADE_ERROR),      # order_version must be greater
        # ── permissions ─────────────────────────────────────────────────
        '23100': (PERMISSION_DENIED, TRADE_ERROR),  # action not permitted
        # Text keys (message spellings) — broad ones stay LAST.
        'not enough collateral': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough asset': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not enough margin': (INSUFFICIENT_MARGIN, TRADE_ERROR),
        'invalid auth': (AUTHENTICATION, GENERAL_ERROR),
        'invalid signature': (AUTHENTICATION, GENERAL_ERROR),
        'api key not found': (AUTHENTICATION, GENERAL_ERROR),
        'order book delisted': (NOT_SUPPORTED, GENERAL_ERROR),
        'book frozen': (NOT_SUPPORTED, TRADE_ERROR),
        'outside trading window': (NOT_SUPPORTED, TRADE_ERROR),
        'action not permitted': (PERMISSION_DENIED, TRADE_ERROR),
    },
    # Deliberately omitted -> retry: 21104 (invalid nonce — the send path
    # re-fetches /nextNonce and re-signs once itself), 23000 (Too Many
    # Requests), 21506 (too many pending txs) and 21400/21401 (block not
    # found) are transient by the venue's own semantics.
}


class LighterFutureSdk(Base):
    """Lighter USDC-collateral perpetual futures.

    Config keys follow the repo-wide futures convention, plus two Lighter
    extras pulled from the env account by the aggregator:

    * ``secret``          — the L2 API **private key** (from the Lighter UI's
      API key page; there is no api-key string on this venue).
    * ``account_index``   — the numeric account index.
    * ``api_key_index``   — which of the account's 256 API key slots to sign
      with (default 0).

    ``api_key`` is accepted but unused for auth — Lighter has no such string.
    Set it to any non-empty placeholder (the aggregator does this) so the
    account registers as authenticated; cache keys only ever carry its
    sha256 fingerprint via ``_user_key``. ``testnet`` switches to the
    testnet host (chain id 300).
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')              # L2 API private key
        self.account_index = config.get('account_index')
        self.api_key_index = config.get('api_key_index', 0) or 0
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
        self.session_unauth = LighterFutureApi(
            timeout=self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = LighterFutureApi(
            timeout=self.timeout, proxies=self.proxies,
            save_header=self.save_header, testnet=self.testnet)
        # Lighter is net-per-market: one position per market, side carried on
        # the position row itself (``sign`` 1 / -1). There is no hedge mode.
        self.is_hedge_mode = False

        # native symbol -> raw orderBookDetails record, the inverse
        # unified-key -> native alias, and market_id -> record (order routes
        # are keyed by numeric market id, not symbol).
        self._market_index = {}
        self._symbol_alias = {}
        self._market_by_id = {}
        self._alias_loaded = False

        # Compiled Go signer from the official ``lighter`` package. Order
        # methods need it; everything else degrades to public-only without
        # it. Imported lazily so public users never need the package.
        self._signer = None
        self._signer_error = ''
        if self.account_index is not None and self.secret:
            try:
                from lighter import SignerClient
                url = (self.session_auth.TESTNET_URL if self.testnet
                       else self.session_auth.MAINNET_URL)
                self._signer = SignerClient(
                    url, int(self.account_index),
                    {int(self.api_key_index): self.secret})
            except ImportError as e:
                self._signer_error = (
                    f"lighter package is required for order methods "
                    f"(pip install lighter): {e}")
            except Exception as e:
                self._signer_error = str(e)
            if self._signer is not None:
                self.session_auth.set_signer(self._signer,
                                             int(self.api_key_index))
        elif self.secret and self.account_index is None:
            self._signer_error = "account_index is required alongside secret"

        # Monotonic nibble for client_order_index uniqueness in-process.
        self._client_seq = 0

        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    @staticmethod
    def _unified_key(symbol):
        """``ETH`` / ``ETHUSDT`` / ``eth-usdc`` -> ``ETHUSDT``."""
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
        """Index the orderBookDetails feed (via cached get_symbol_details)."""
        if self._market_index and not force:
            return self._market_index
        response = self.get_symbol_details(9999)
        rows = response.get('order_book_details') if isinstance(response, dict) else None
        index = {}
        native = {}
        by_id = {}
        if isinstance(rows, list):
            for info in rows:
                if not isinstance(info, dict):
                    continue
                if str(info.get('market_type') or '').lower() != 'perp':
                    continue
                name = str(info.get('symbol') or '')
                if name:
                    index[name.upper()] = info
                    native[name.upper()] = name
                    by_id[info.get('market_id')] = info
        self._market_index = index
        self._symbol_alias = {
            self._unified_key(name): native[name] for name in index}
        self._market_by_id = by_id
        self._alias_loaded = True
        return index

    def reformat_symbol(self, symbol):
        """Unified ``BTCUSDT`` -> native ``BTC``.

        Resolved through the orderBookDetails alias table when available
        because listings like ``KIOXIA`` carry no quote suffix at all and
        stripping ``USDT`` off a name that IS the whole symbol would destroy
        it. Falls back to the strip-quote rule, which is right for the plain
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
        return key[:-4]

    def _market_record(self, symbol):
        """Raw orderBookDetails record for a unified or native symbol."""
        native = self.reformat_symbol(symbol)
        self._load_market_index()
        return self._market_index.get(str(native or '').upper())

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        """Lighter envelope ``{"code": 200, ...}`` / ``{"code": 21xxx, "message": ...}``.

        Both ``code == 200`` and ``code == 0`` are success; transport
        failures surface as ``{"error": "..."}`` with no code at all.
        """
        if not isinstance(response, dict):
            return False
        # Both spellings are success ('0' shows up from some nested account
        # items inside a 200 top-level body).
        if response.get('code') not in (200, 0):
            return False
        return 'error' not in response

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ------------------------------------------------------------------
    # Signing helpers (order flow)
    # ------------------------------------------------------------------

    def _require_signer(self):
        """Log-and-fail when the Go signer is unavailable."""
        if self._signer is None:
            self.log(f"*ERROR* {EXCHANGE} order methods need the lighter "
                     f"package + account credentials; skipping"
                     + (f" ({self._signer_error})" if self._signer_error else ""))
            return False
        return True

    def _get_nonce(self):
        """Next usable transaction nonce for (account, api key)."""
        response = self.session_unauth.get_next_nonce({
            'account_index': int(self.account_index),
            'api_key_index': int(self.api_key_index),
        })
        if self.is_success(response) and response.get('nonce') is not None:
            return int(response['nonce'])
        return None

    def _next_client_order_index(self):
        """uint48 client order index: ms timestamp shifted left 4, low nibble
        a per-instance sequence so same-ms placements stay unique."""
        self._client_seq = (self._client_seq + 1) & _CLIENT_SEQ_MAX
        return ((int(datetime.now().timestamp() * 1000) << 4)
                | self._client_seq) & ((1 << 48) - 1)

    def _send_signed_tx(self, func_name, *sign_args, **sign_kwargs):
        """Sign a transaction and POST it to /sendTx, retrying once on a
        stale nonce (21104).

        Returns the raw sendTx response on success; raises on signer errors,
        nonce unavailability and venue rejections (the caller routes those
        through the taxonomy via ``log_error``).
        """
        last = None
        for attempt in range(2):
            nonce = self._get_nonce()
            if nonce is None:
                raise Exception("nonce unavailable from /nextNonce")
            sign_kwargs['nonce'] = nonce
            tx_type, tx_info, tx_hash, error = getattr(
                self._signer, func_name)(*sign_args, **sign_kwargs)
            if error:
                raise Exception(f"{func_name} failed: {error}")
            response = self.session_auth.send_tx({
                'tx_type': tx_type, 'tx_info': tx_info})
            if self.is_success(response):
                response['tx_hash'] = response.get('tx_hash') or tx_hash
                return response
            last = response
            # 21104 = invalid nonce: another sender consumed our slot. A
            # fresh nonce usually fixes it; anything else is terminal here.
            if int(response.get('code') or 0) != 21104:
                break
        raise Exception(last)

    def _auth_orders(self, api_method, params):
        """Authenticated order-list fetch — returns ``[]`` without a signer."""
        if self._signer is None:
            return []
        response = getattr(self.session_auth, api_method)(params)
        if self.is_success(response):
            return response.get('orders') or []
        return []

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------

    def _book_top(self, symbol, limit=5):
        """Best bid/ask off the flat order feed. ``limit`` individual orders
        per side are enough to cover the touch even on thin books."""
        re_symbol = self.reformat_symbol(symbol)
        info = self._market_record(symbol)
        market_id = info.get('market_id') if info else None
        if market_id is None:
            raise Exception(f"market not found: {symbol}")
        response = self.session_unauth.get_order_book_orders({
            'market_id': int(market_id), 'limit': max(1, int(limit))})
        if not self.is_success(response):
            raise Exception(response)
        bids = response.get('bids') or []
        asks = response.get('asks') or []
        best_bid = 0.0
        best_ask = 0.0
        for o in bids:
            try:
                px = float(o.get('price') or 0)
                if px > best_bid:
                    best_bid = px
            except (TypeError, ValueError):
                continue
        for o in asks:
            try:
                px = float(o.get('price') or 0)
                if px > 0 and (best_ask == 0.0 or px < best_ask):
                    best_ask = px
            except (TypeError, ValueError):
                continue
        return best_bid, best_ask

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            bid, ask = self._book_top(symbol)
            if bid <= 0 or ask <= 0 or bid > ask:
                return 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return ask if is_ask else bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """``(bid, ask)`` — the repo-wide order (see examples/strategy/*)."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['bid'], val['ask']
        try:
            bid, ask = self._book_top(symbol)
            if bid <= 0 or ask <= 0 or bid > ask:
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                {"bid": bid, "ask": ask}, 30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=100, delay=-1):
        """Raw orderBookOrders — FLAT individual orders per side."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
            if market_id is None:
                raise Exception(f"market not found: {symbol}")
            response = self.session_unauth.get_order_book_orders({
                'market_id': int(market_id),
                'limit': min(250, max(1, int(limit))),
            })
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

        orderBookOrders carries FLAT individual orders; depth levels are
        aggregated by summing ``remaining_base_amount`` per price. The fetch
        pulls up to 250 orders per side — on liquid books that covers far
        more than ``limit`` levels, on thin ones it is the venue's own cap.
        """
        try:
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
            if market_id is None:
                raise Exception(f"market not found: {symbol}")
            response = self.session_unauth.get_order_book_orders({
                'market_id': int(market_id), 'limit': 250})
            if not self.is_success(response):
                return self.error_message
            levels = {}
            bids = []
            asks = []
            for side, out in (('bids', bids), ('asks', asks)):
                agg = {}
                for o in (response.get(side) or []):
                    if not isinstance(o, dict):
                        continue
                    try:
                        px = float(o.get('price') or 0)
                        qty = float(o.get('remaining_base_amount') or 0)
                    except (TypeError, ValueError):
                        continue
                    if px <= 0 or qty <= 0:
                        continue
                    agg[px] = agg.get(px, 0.0) + qty
                for px in sorted(agg, reverse=(side == 'bids')):
                    out.append([px, agg[px]])
            bids = bids[:max(1, int(limit))]
            asks = asks[:max(1, int(limit))]
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
            if market_id is None:
                raise Exception(f"market not found: {symbol}")
            response = self.session_unauth.get_recent_trades({
                'market_id': int(market_id),
                'limit': min(100, max(1, int(limit))),
            })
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

        ``is_maker_ask=True`` means the resting order was on the ask side, so
        the taker bought — ``is_buyer_maker`` is False.
        """
        try:
            response = self.get_market_trades(symbol, min(100, max(1, int(limit))))
            trades = response.get('trades') if self.is_success(response) else []
            if not isinstance(trades, list):
                return []
            normalized = []
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    normalized.append({
                        'price': float(t.get('price') or 0),
                        'quantity': float(t.get('size') or 0),
                        'timestamp': int(t.get('timestamp') or 0),
                        'is_buyer_maker': not bool(t.get('is_maker_ask')),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        """Raw candles — dicts ``{t,o,h,l,c,v,V,i}``, ASCENDING, max 500/call.

        ``start_timestamp``/``end_timestamp`` are mandatory on the route; when
        omitted they default to ``(now - limit * tf, now)``.
        """
        try:
            resolution = _TIMEFRAME_MAP.get(str(timeframe))
            if not resolution:
                return self.error_message
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
            if market_id is None:
                raise Exception(f"market not found: {symbol}")
            end_ms = int(self._to_ms(end_time) or self._to_ms(datetime.now()))
            start_ms = int(self._to_ms(start_time) or (
                end_ms - min(int(limit) or 200, 500) * self._tf_seconds(resolution) * 1000))
            response = self.session_unauth.get_candles({
                'market_id': int(market_id),
                'resolution': resolution,
                'start_timestamp': start_ms,
                'end_timestamp': end_ms,
                'count_back': min(int(limit) or 200, 500),
            })
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field ``[ts_ms, o, h, l, c, base_vol, quote_vol, trades]`` ASC.

        Candle dicts use abbreviated keys (``t`` ts, ``v`` base volume,
        ``V`` quote volume — both omitted when zero). Trade count is not on
        the payload and is emitted as 0.
        """
        try:
            if str(timeframe) not in _TIMEFRAME_MAP:
                return self.error_message
            response = self.get_klines(symbol, timeframe, start_time,
                                       end_time, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('c') or []
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                try:
                    normalized.append([
                        int(c.get('t') or 0),
                        float(c.get('o') or 0),
                        float(c.get('h') or 0),
                        float(c.get('l') or 0),
                        float(c.get('c') or 0),
                        float(c.get('v') or 0),
                        float(c.get('V') or 0),
                        0,
                    ])
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def _tf_seconds(resolution):
        try:
            return int(resolution[:-1]) * {'m': 60, 'h': 3600, 'd': 86400}[
                resolution[-1]]
        except (KeyError, ValueError):
            return 60

    def get_symbol_details(self, delay=-1):
        """Raw orderBookDetails — perp + spot rows with precision, fees,
        margin params and rolling 24h stats."""
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_order_book_details({'filter': 'perp'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """No tickers route — 24h stats ride on orderBookDetails.

        Projects each perpetual's rolling stats out into a flat ticker record
        so callers get the usual list-of-dicts shape.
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
            for info in (response.get('order_book_details') or []):
                if not isinstance(info, dict):
                    continue
                if str(info.get('market_type') or '').lower() != 'perp':
                    continue
                # Settlement-stage / delisted books are not tradable and
                # carry no price — they must not show up as zero-price
                # tickers (same filter as get_precision).
                if str(info.get('status') or '').lower() != _LIVE_STATUS:
                    continue
                try:
                    last = float(info.get('last_trade_price') or 0)
                    change = float(info.get('daily_price_change') or 0)
                    open_price = round(last - change, 12) if last else 0.0
                    records.append({
                        'symbol': self._unified_key(info.get('symbol')),
                        'market': info.get('symbol'),
                        'market_id': info.get('market_id'),
                        'lastPrice': last,
                        'bidPrice': 0.0,
                        'askPrice': 0.0,
                        'openPrice': open_price,
                        'highPrice': float(info.get('daily_price_high') or 0),
                        'lowPrice': float(info.get('daily_price_low') or 0),
                        'volume': float(info.get('daily_base_token_volume') or 0),
                        'quoteVolume': float(info.get('daily_quote_token_volume') or 0),
                        'priceChange': change,
                        'priceChangePercent':
                            round(change / open_price * 100, 8) if open_price else 0.0,
                        'markPrice': float(info.get('mark_price') or 0),
                        'indexPrice': float(info.get('index_price') or 0),
                        'openInterest': float(info.get('open_interest') or 0),
                        'count': int(float(info.get('daily_trades_count') or 0)),
                    })
                except (TypeError, ValueError):
                    continue
            payload = {'code': 200, 'tickers': records}
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", payload, 30)
            return payload
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Active perpetuals with hourly funding estimates from one bulk read."""
        def _funding():
            # Pin the next UTC boundary before fetching. If the response crosses
            # the hour, the shared freshness check discards the expired quote.
            settlement = (int(time.time()) // 3600 + 1) * 3_600_000
            rates = {}
            try:
                response = self.session_unauth.get_funding_rates({})
                if not self.is_success(response):
                    return {}, 0
                for quote in response.get('funding_rates') or []:
                    if not isinstance(quote, dict) or quote.get('exchange') != 'lighter':
                        continue
                    market_id = quote.get('market_id')
                    rate = quote.get('rate')
                    if market_id is None or isinstance(rate, bool):
                        continue
                    try:
                        # REST reports an eight-hour equivalent, paid hourly.
                        rates[str(market_id)] = float(rate) / 8
                    except (TypeError, ValueError, OverflowError):
                        continue
            except Exception:
                # Funding is optional; keep the ticker board on transport failure.
                return {}, 0
            return rates, settlement

        try:
            raw, (rates, settlement) = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = raw.get('tickers') if isinstance(raw, dict) else None
            if not isinstance(records, list):
                return []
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
                    market_id = r.get('market_id')
                    if market_id is not None:
                        self._attach_ticker_funding(
                            rec, rates.get(str(market_id)), settlement, r.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map, canonical struct (MEXC template).

        Keys are UNIFIED symbols (``BTCUSDT``). ``supported_price_decimals`` /
        ``supported_size_decimals`` are the tx-level constraints (ticks of
        ``10**-decimals``); ``min_base_amount`` prices the min notional at
        each market's own last trade; ``min_initial_margin_fraction`` yields
        the leverage ceiling (``round(10000/imf)`` — the field is 1e4-scaled).

        Only ``market_type == perp`` and ``status == active`` markets are
        emitted — settlement-stage and delisted books are excluded.
        """
        def _process_symbol_info(info):
            s_dec = info.get('supported_size_decimals')
            p_dec = info.get('supported_price_decimals')
            try:
                s_dec = int(s_dec)
            except (TypeError, ValueError):
                s_dec = 0
            try:
                p_dec = int(p_dec)
            except (TypeError, ValueError):
                p_dec = 0
            try:
                min_qty = float(info.get('min_base_amount') or 0)
            except (TypeError, ValueError):
                min_qty = 0.0
            try:
                min_quote = float(info.get('min_quote_amount') or 0)
            except (TypeError, ValueError):
                min_quote = 0.0
            try:
                imf = float(info.get('min_initial_margin_fraction') or 0)
            except (TypeError, ValueError):
                imf = 0.0
            try:
                last = float(info.get('last_trade_price') or 0)
            except (TypeError, ValueError):
                last = 0.0
            # `supported_size_decimals == 0` still has a step: one whole base
            # unit (the encoder scales by 10**0). A 0 step would make every
            # integer-sized market unsizable.
            step_qty = 10 ** (-s_dec) if s_dec > 0 else 1.0
            step_px = 10 ** (-p_dec) if p_dec > 0 else 0.0
            return {
                'nativeSymbol': info.get('symbol') or '',
                'pricePrecision': p_dec,
                'qtyPrecision': s_dec,
                'minStepPrice': step_px,
                'minStepQty': step_qty,
                'sizeMultiplier': step_qty,
                'mintradeUSDT': round(min_quote, 8) if min_quote else 0.0,
                # `min_base_amount` only binds when the quote leg is used; the
                # base floor is reported for bots that size in base units.
                'mintradeQty': min_qty,
                'minLever': 1,
                'maxLever': int(round(10000 / imf)) if imf > 0 else 1,
                'maxtradingQty': None,
            }

        def _entries():
            for info in rows:
                if not isinstance(info, dict):
                    continue
                if str(info.get('market_type') or '').lower() != 'perp':
                    continue
                if str(info.get('status') or '').lower() != _LIVE_STATUS:
                    continue
                native = info.get('symbol') or ''
                key = self._unified_key(native)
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
        rows = symbol_details.get('order_book_details') or []
        if not isinstance(rows, list):
            return config

        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config

        wanted = self._unified_key(symbol)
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
        """Current funding rate for ``symbol`` (exchange == 'lighter').

        The venue-level feed also carries binance/bybit/hyperliquid rates for
        the same assets; only the lighter row is returned. ``rate`` is a
        decimal fraction (9.6e-05 = 0.0096%).
        """
        try:
            native = self.reformat_symbol(symbol)
            response = self.session_unauth.get_funding_rates({})
            if not self.is_success(response):
                raise Exception(response)
            for row in (response.get('funding_rates') or []):
                if not isinstance(row, dict):
                    continue
                if str(row.get('exchange') or '').lower() != 'lighter':
                    continue
                if str(row.get('symbol') or '').upper() != str(native).upper():
                    continue
                return row
            raise Exception(f"funding rate not found: {symbol}")
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_history(self, symbol, startTime=None, endTime=None,
                                 limit=100):
        """Funding-payment history for one market (1h resolution)."""
        try:
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
            if market_id is None:
                raise Exception(f"market not found: {symbol}")
            end_ms = int(self._to_ms(endTime) or self._to_ms(datetime.now()))
            start_ms = int(self._to_ms(startTime) or (end_ms - 7 * 86400_000))
            response = self.session_unauth.get_fundings({
                'market_id': int(market_id),
                'resolution': '1h',
                'start_timestamp': start_ms,
                'end_timestamp': end_ms,
                'count_back': min(int(limit) or 100, 750),
            })
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------

    def _account_snapshot(self, delay=-1):
        """Public ``/account`` row for our account index (no auth needed)."""
        if self.account_index is None:
            raise Exception("account_index is not configured")
        response = self.session_unauth.get_account({
            'by': 'index', 'value': str(int(self.account_index))})
        if not self.is_success(response):
            raise Exception(response)
        accounts = response.get('accounts') or []
        return accounts[0] if accounts else {}

    def get_account_wallet(self, delay=-1):
        """Raw ``/account`` response — balance + positions, public by index.

        An unknown account index answers ``accounts: []``; returned as-is so
        callers see an empty snapshot rather than an error.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_account({
                'by': 'index', 'value': str(int(self.account_index))
            }) if self.account_index is not None else {'code': 400,
                                                       'message': 'no account'}
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
                    self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, coin='USDC', delay=-1):
        """``(collateral, available)`` in USDC — the only collateral asset.

        Distinct from :meth:`get_account_wallet` (which returns the raw
        account envelope) because bots read this tuple positionally.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key(':balance'))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            account = self._account_snapshot(delay)
            if not account:
                return 0.0, 0.0
            collateral = float(account.get('collateral') or 0)
            available = float(account.get('available_balance') or 0)
            return collateral, available
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Positions from the public account snapshot (no auth needed).

        Returns the raw ``/account`` envelope; position rows live under
        ``accounts[0].positions`` with ``sign`` 1 (long) / -1 (short) and
        flat/zero rows for markets the account configured but holds nothing on.
        """
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.get_account_wallet(delay)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MY_POSITION, self._cache_key(),
                self._user_key(), response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema.

        Lighter reports ``position`` as a magnitude plus a separate ``sign``
        column; the two are folded into a signed size so the shared helper's
        sign-derived side works. ``leverage`` is derived from the row's
        initial margin fraction when present.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            accounts = raw.get('accounts') if isinstance(raw, dict) else None
            if not isinstance(accounts, list):
                return []
            out = []
            for account in accounts:
                if not isinstance(account, dict):
                    continue
                for p in (account.get('positions') or []):
                    if not isinstance(p, dict):
                        continue
                    if int(p.get('sign') or 0) == 0:
                        continue
                    p = dict(p)
                    try:
                        pos = float(p.get('position') or 0)
                    except (TypeError, ValueError):
                        continue
                    sign = int(p.get('sign') or 0)
                    p['_size'] = pos * sign
                    p['_symbol'] = self._unified_key(p.get('symbol'))
                    try:
                        imf = float(p.get('initial_margin_fraction') or 0)
                        p['_leverage'] = round(100 / imf, 4) if imf > 0 else None
                    except (TypeError, ValueError, ZeroDivisionError):
                        p['_leverage'] = None
                    try:
                        rec = self.normalize_position_record(
                            p,
                            symbol_keys=('_symbol',),
                            size_keys=('_size',),
                            side_from_sign=True,
                            entry_keys=('avg_entry_price',),
                            leverage_keys=('_leverage',),
                            pnl_keys=('unrealized_pnl',),
                            liq_keys=('liquidation_price',),
                            notional_keys=('position_value',),
                            margin_mode_keys=('margin_mode',),
                            margin_mode_map={'0': 'cross', '1': 'isolated'},
                            ts_keys=(),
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
        """No position-history route exists — returns ``accountInactiveOrders``.

        Filled and canceled orders over the window are the venue's closest
        record of closed positions. ``between_timestamps`` is seconds, joined
        with a hyphen.
        """
        cache_id = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_id)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if self._signer is None:
                raise Exception("lighter signer required for order history")
            if self.account_index is None:
                raise Exception("account_index is not configured")
            end_ms = int(self._to_ms(endTime) or self._to_ms(datetime.now()))
            start_ms = int(self._to_ms(startTime) or
                           (end_ms - _HISTORY_WINDOW_SEC * 1000))
            params = {
                'account_index': int(self.account_index),
                'between_timestamps':
                    f"{start_ms // 1000}-{end_ms // 1000}",
                'limit': min(int(limit) or 100, 100),
                'market_type': 'perp',
            }
            if symbol:
                info = self._market_record(symbol)
                if not info:
                    raise Exception(f"market not found: {symbol}")
                params['market_id'] = int(info.get('market_id'))
            response = self.session_auth.get_account_inactive_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_id, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        """Signs ``UpdateLeverage`` — the tx takes the INITIAL MARGIN FRACTION
        in percent scale (``10000/leverage``; 20x -> ``500``), not the
        leverage itself. ``marginMode`` maps to the tx's margin mode
        (``cross`` default, ``isolated``).

        Note the venue can refuse a fraction below the market's
        ``min_initial_margin_fraction`` (21113/21133 → skip).
        """
        try:
            if not self._require_signer():
                return self.skip_message
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            try:
                lev = float(leverage)
            except (TypeError, ValueError):
                return self.skip_message
            if lev <= 0:
                return self.skip_message
            fraction = int(round((1.0 / lev) * _IMF_SCALE))
            margin_mode = (1 if str(marginMode).lower() == 'isolated' else 0)
            response = self._send_signed_tx(
                'sign_update_leverage', int(info.get('market_id')), fraction,
                margin_mode, api_key_index=int(self.api_key_index))
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_leverage(self, symbol=None):
        """Effective leverage per market from the account's margin fractions."""
        try:
            account = self._account_snapshot()
            rows = []
            for p in (account.get('positions') or []):
                if not isinstance(p, dict):
                    continue
                if symbol and str(p.get('symbol') or '').upper() != \
                        str(self.reformat_symbol(symbol)).upper():
                    continue
                try:
                    imf = float(p.get('initial_margin_fraction') or 0)
                except (TypeError, ValueError):
                    imf = 0.0
                rows.append({
                    'symbol': self._unified_key(p.get('symbol')),
                    'market': p.get('symbol'),
                    'initialMarginFraction': imf,
                    'leverage': round(100 / imf, 4) if imf > 0 else None,
                })
            return {'code': 200, 'leverages': rows}
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        """Place a signed L2 order via ``/sendTx``.

        ``size`` is in BASE units; ``clientOid`` (numeric uint48) overrides
        the generated client order index and is echoed onto the response so
        the chasing loops can poll by it. ``marginMode`` is accepted but
        unused — Lighter's per-market margin mode is account state, set via
        :meth:`set_leverage`, not an order attribute.

        There are no true market orders: ``orderType='market'`` signs a
        MARKET + IOC tx whose price crosses the touch by a 1.5% buffer
        (bounded 5% off mark when a mark price is known).
        """
        try:
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            if not self._require_signer():
                return self.skip_message
            market_id = int(info.get('market_id'))
            try:
                s_dec = int(info.get('supported_size_decimals') or 0)
                p_dec = int(info.get('supported_price_decimals') or 0)
            except (TypeError, ValueError):
                s_dec = p_dec = 0

            try:
                size_f = float(size or 0)
            except (TypeError, ValueError):
                return self.skip_message
            base_amount = int(round(size_f * (10 ** s_dec)))
            if base_amount <= 0:
                return self.skip_message

            is_buy = str(side).upper() == 'BUY'
            is_market = str(orderType).lower() == 'market'
            is_ask = not is_buy

            # ---- price ------------------------------------------------
            mark = 0.0
            try:
                mark = float(info.get('mark_price') or 0)
            except (TypeError, ValueError):
                pass
            px = float(price or 0)
            if is_market:
                bid, ask = self._book_top(symbol)
                if is_buy:
                    base_px = ask if ask > 0 else (mark or px)
                    px = base_px * (1 + _MARKET_CROSS_BUFFER)
                else:
                    base_px = bid if bid > 0 else (mark or px)
                    px = base_px * (1 - _MARKET_CROSS_BUFFER)
                if mark > 0:
                    ceiling = mark * (1 + (_MARKET_PRICE_CAP if is_buy
                                           else -_MARKET_PRICE_CAP))
                    px = min(px, ceiling) if is_buy else max(px, ceiling)
            elif px <= 0:
                return self.skip_message
            price_int = int(round(px * (10 ** p_dec)))
            if price_int <= 0:
                return self.skip_message

            # ---- tx fields ---------------------------------------------
            if is_market:
                order_type = self._signer.ORDER_TYPE_MARKET
                time_in_force = self._signer.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL
            else:
                order_type = self._signer.ORDER_TYPE_LIMIT
                force_key = str(force or '').lower()
                if force_key == 'post_only':
                    time_in_force = self._signer.ORDER_TIME_IN_FORCE_POST_ONLY
                elif force_key == 'ioc':
                    time_in_force = self._signer.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL
                else:
                    time_in_force = self._signer.ORDER_TIME_IN_FORCE_GOOD_TILL_TIME

            try:
                client_order_index = int(clientOid)
            except (TypeError, ValueError):
                client_order_index = self._next_client_order_index()

            response = self._send_signed_tx(
                'sign_create_order',
                market_id, client_order_index, base_amount, price_int,
                int(is_ask), order_type, time_in_force, int(bool(reduce)),
                api_key_index=int(self.api_key_index))
            # sendTx carries no order id; the loops poll by client index.
            response['client_order_index'] = client_order_index
            response['order_index'] = None
            return response
        except Exception as e:
            return self.log_error(e)

    def _find_order(self, symbol, oid=None, client_oid=None):
        """Locate one order across the active + inactive feeds.

        ``oid`` matches either ``order_index`` or ``client_order_index`` (the
        loops carry whatever id was available at placement time); ``client_oid``
        matches client_order_index only. Returns the raw order dict or None.
        """
        market_id = None
        if symbol:
            info = self._market_record(symbol)
            market_id = info.get('market_id') if info else None
        if self._signer is None or self.account_index is None:
            return None
        params = {'account_index': int(self.account_index)}
        if market_id is not None:
            params['market_id'] = int(market_id)
        else:
            # market_id is required on both order-list routes; NIL (255) = all
            params['market_id'] = self._signer.NIL_MARKET_INDEX
        candidates = self._auth_orders('get_account_active_orders', params)
        if not candidates:
            end_ms = int(self._to_ms(datetime.now()))
            inactive_params = dict(params)
            inactive_params.update({
                'between_timestamps':
                    f"{end_ms // 1000 - _HISTORY_WINDOW_SEC}-{end_ms // 1000}",
                'limit': 100,
            })
            candidates = self._auth_orders('get_account_inactive_orders',
                                           inactive_params)
        want_oid = int(oid) if oid is not None else None
        want_client = int(client_oid) if client_oid is not None else want_oid
        for o in candidates:
            if not isinstance(o, dict):
                continue
            try:
                order_index = int(o.get('order_index') or 0)
                client_index = int(o.get('client_order_index') or 0)
            except (TypeError, ValueError):
                continue
            if client_oid is not None:
                if client_index == want_client:
                    return o
            elif want_oid is not None and (order_index == want_oid
                                           or client_index == want_oid):
                return o
        return None

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(),
                self._user_key(str(oid)))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            order = self._find_order(symbol, oid=orderId, client_oid=clientOid)
            if order is None:
                raise Exception(f"order not found: {oid}")
            payload = {'code': 200, 'orders': [order]}
            if delay > 0:
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(str(oid)), payload, 300)
            return payload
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
            if self._signer is None or self.account_index is None:
                raise Exception("lighter signer required for pending orders")
            params = {'account_index': int(self.account_index),
                      'market_type': 'perp'}
            if symbol:
                info = self._market_record(symbol)
                if not info:
                    raise Exception(f"market not found: {symbol}")
                params['market_id'] = int(info.get('market_id'))
            else:
                # accountActiveOrders requires market_id — NIL (255) = all
                params['market_id'] = self._signer.NIL_MARKET_INDEX
            response = self.session_auth.get_account_active_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order — ``orderId`` resolves to the venue's uint64
        ``order_index`` (a clientOid is looked up first)."""
        try:
            if not self._require_signer():
                return self.skip_message
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            if orderId:
                try:
                    order_index = int(orderId)
                except (TypeError, ValueError):
                    return self.skip_message
            elif clientOid:
                order = self._find_order(symbol, client_oid=clientOid)
                if not order:
                    return self.skip_message
                order_index = int(order.get('order_index') or 0)
            else:
                raise Exception("Null Id and Oid")
            response = self._send_signed_tx(
                'sign_cancel_order', int(info.get('market_id')), order_index,
                api_key_index=int(self.api_key_index))
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if 'order' in str(e).lower() and any(
                    k in str(e).lower() for k in (
                        'not found', 'inactive', 'not an active')):
                return self.skip_message
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel one order by id, or every open order on ``symbol``."""
        try:
            if orderId or clientOid:
                return self.cancel_order(symbol, orderId=orderId,
                                         clientOid=clientOid)
            if not self._require_signer():
                return self.skip_message
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            response = self._send_signed_tx(
                'sign_cancel_all_orders',
                self._signer.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
                int(datetime.now().timestamp() * 1000),
                int(info.get('market_id')),
                api_key_index=int(self.api_key_index))
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel every open order on the account (NIL market index = all)."""
        try:
            if not self._require_signer():
                return self.skip_message
            response = self._send_signed_tx(
                'sign_cancel_all_orders',
                self._signer.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
                0,  # IMMEDIATE ignores the expiry time
                self._signer.NIL_MARKET_INDEX,
                api_key_index=int(self.api_key_index))
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None,
                     clientOid=None, newClientOid=None):
        """Native amend via ``ModifyOrder`` — same order index, new price/size.

        ``newClientOid`` is accepted but unused: Lighter modifies in place and
        keeps the original client order index. A stale modify (the order
        filled or changed underneath us) answers 21751 → skip.
        """
        try:
            if not self._require_signer():
                return self.skip_message
            info = self._market_record(symbol)
            if not info:
                return self.skip_message
            order = self._find_order(symbol, oid=orderId, client_oid=clientOid)
            if not order:
                return self.skip_message
            order_index = int(order.get('order_index') or 0)
            try:
                s_dec = int(info.get('supported_size_decimals') or 0)
                p_dec = int(info.get('supported_price_decimals') or 0)
            except (TypeError, ValueError):
                s_dec = p_dec = 0
            try:
                base_amount = int(round(float(newSize or 0) * (10 ** s_dec)))
                price_int = int(round(float(newPrice or 0) * (10 ** p_dec)))
            except (TypeError, ValueError):
                return self.skip_message
            if base_amount <= 0 or price_int <= 0:
                return self.skip_message
            response = self._send_signed_tx(
                'sign_modify_order', int(info.get('market_id')), order_index,
                base_amount, price_int,
                api_key_index=int(self.api_key_index))
            if self.is_success(response):
                response['order_index'] = order_index
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    @staticmethod
    def order_normalize(raw):
        """Normalize a Lighter order to ``{orderId, externalId, avgPrice, status}``."""
        if not isinstance(raw, dict):
            return None
        orders = raw.get('orders') if isinstance(raw.get('orders'), list) else None
        data = (orders[0] if orders else None) or raw
        if not isinstance(data, dict):
            return None
        oid = data.get('order_index')
        if oid is None:
            return None
        return {
            'orderId': oid,
            'externalId': data.get('client_order_index'),
            'avgPrice': data.get('price'),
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
                if state in _DONE_STATES or state in _GONE_STATES \
                        or state.startswith('canceled'):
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
            for o in (all_order.get('orders') or []):
                if not isinstance(o, dict):
                    continue
                if bool(o.get('is_ask')) != (str(side).upper() == 'SELL'):
                    # Lighter orders carry only ``is_ask`` (no side string):
                    # BUY cancels bids, SELL cancels asks.
                    continue
                if bool(o.get('reduce_only')) != bool(reduce):
                    continue
                try:
                    if skip_price and float(o.get('price') or 0) == float(skip_price):
                        continue
                except (TypeError, ValueError):
                    pass
                if o.get('order_index') is not None:
                    orders_id.append(o['order_index'])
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
                elif state in _GONE_STATES or state.startswith('canceled'):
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
                elif state in _GONE_STATES or state.startswith('canceled'):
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
            time_in_force = 'ioc'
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
                elif state in _GONE_STATES or state.startswith('canceled'):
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
                        symbol, temp_price, qty, orderId=oid)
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
                elif state in _GONE_STATES or state.startswith('canceled'):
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
                        symbol, temp_price, qty, orderId=oid)
                    if replace == self.skip_message:
                        return order_status
        return order_status

    # ------------------------------------------------------------------
    # small helpers shared by the loops
    # ------------------------------------------------------------------

    @staticmethod
    def _order_id(resp):
        """Client order index off a sendTx response, order_index off an order."""
        data = resp.get('orders') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or resp
        if not isinstance(data, dict):
            return None
        return data.get('order_index') if data.get('order_index') is not None \
            else data.get('client_order_index')

    @staticmethod
    def _order_state(resp):
        data = resp.get('orders') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return str(data.get('status') or '').lower()

    @staticmethod
    def _order_price(resp):
        data = resp.get('orders') if isinstance(resp, dict) else None
        if isinstance(data, list):
            data = data[0] if data else None
        data = data or {}
        return data.get('price')


if __name__ == "__main__":
    import env

LighterFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
