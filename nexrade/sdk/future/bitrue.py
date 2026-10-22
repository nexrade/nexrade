import os
import sys

import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from concurrent.futures import ThreadPoolExecutor
from nexrade.api.bitrue import BitrueFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical timeframe -> Bitrue-native interval.
#
# NOTE ``1h`` maps to ``60min``, NOT ``1h``. Both the official docs and
# Bitrue's own Python SDK document ``1h``, but the live endpoint answers it
# with HTTP 200 and a zero-length body (verified repeatedly, on several
# contracts). ``60min`` returns proper hourly candles (3600s spacing).
_TIMEFRAME_MAP = {
    '1m': '1min', '3m': '3min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '60min', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1day', '1w': '1week', '1M': '1month',
}

# Minutes per canonical timeframe — used to synthesize a start time.
_TIMEFRAME_MINUTES = {
    '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '8h': 480, '12h': 720,
    '1d': 1440, '1w': 10080, '1M': 43200,
}

# Order states. ``INIT`` is undocumented in the status table but appears in
# every example response for a freshly-accepted order, so it counts as open.
# ``PENDING_CREATE``/``PENDING_CANCEL`` are also emitted but undocumented;
# both are transient, so they belong with the open states (a pending cancel is
# not yet cancelled). Leaving a real state out of BOTH tuples is the dangerous
# case: the position-lifecycle loops neither break nor re-place on an unknown
# state, so they would poll forever.
_OPEN_STATES = ('INIT', 'PENDING_CREATE', 'NEW', 'PARTIALLY_FILLED',
                'PENDING_CANCEL')
_DEAD_STATES = ('CANCELED', 'CANCELLED', 'REJECTED', 'EXPIRED')

# Bitrue caps depth at 100 levels and klines at 300 rows.
_MAX_DEPTH = 100
_MAX_KLINE = 300


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'supports_hedge': 'true',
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
        'already': (ORDER_CLOSED, CANCEL_ERROR),
        'balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'contract not open': (BAD_SYMBOL, TRADE_ERROR),
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid contract': (BAD_SYMBOL, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'leverage': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        'min order': (OPERATION_FAILED, TRADE_ERROR),
        'minorder': (OPERATION_FAILED, TRADE_ERROR),
        'no order': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not enough balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, CANCEL_ERROR),
        'null id and oid': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position not exist': (POSITION_NOT_FOUND, CANCEL_ERROR),
    },
}

class BitrueFutureSdk(Base):
    """Bitrue USDⓈ-M futures SDK.

    Four Bitrue-specific traits shape this class:

    * **Contract naming.** Symbols are ``E-BTC-USDT``, not ``BTCUSDT``. The
      ``E-`` prefix marks a perpetual. ``reformat_symbol`` maps canonical →
      native; ``clean_symbol`` alone is not enough because it would fold the
      prefix into the symbol (``E-BTC-USDT`` → ``EBTCUSDT``).

    * **Quantities are integer contract counts,** not coin amounts. One
      contract is ``multiplier`` of the base coin (``0.0001`` BTC for
      ``E-BTC-USDT``). Every volume this API reports — ticker ``vol``, kline
      ``vol``/``amount`` — is denominated in contracts, so the normalizers
      scale by the multiplier to emit coin/quote units like every other SDK.
      Verified live: ``amount / (vol * close)`` is 1.000 across contracts,
      i.e. ``amount`` is contracts × price, and real quote volume is
      ``amount × multiplier``.

    * **No bulk ticker, no public trade feed.** The API is only 20 endpoints
      wide. ``/fapi/v1/ticker`` requires a ``contractName``, so
      ``get_tickers`` fans out across contracts in a thread pool. There is no
      public recent-trades route at all (``/fapi/v1/trades`` is a hard 404),
      so ``get_market_trades`` falls back to the account's own fills.

    * **Positions live inside the account payload.** There is no positions
      endpoint; ``/fapi/v2/account`` nests them under
      ``data.account[].positionVos[].positions[]``.

    Close orders follow the plain flip convention — closing a long is a
    ``SELL`` carrying ``open='CLOSE'`` — so callers pass the literal closing
    side, exactly as with binance/bybit/xt.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any of BaseFuture.REQUIRED_METHODS is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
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
        self.testnet = config.get('testnet', False)
        # Worker count for the get_tickers fan-out. Measured ~180 req/s with no
        # 429s at 12 workers; kept conservative and overridable.
        self.max_workers = config.get('max_workers', 12)
        self._delays = {
            'get_bid_ask': 1,
            'get_orderbook': 1,
            'get_price': 1,
            'get_market_trades': 10,
            'get_my_trades': 10,
            'get_symbol_details': 10,
            'get_tickers': 60,
            'get_precision': 10000,
            'get_account_wallet': 100,
            'get_balance': 100,
            'get_all_order': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = resolve_cache(config)
        self.qtyPrecisions = {}
        # Lazily-filled {native_symbol: multiplier}. Every quantity this API
        # reports is a contract count, so most normalizers need this.
        self._multipliers = {}
        self.session_unauth = BitrueFutureApi("", "", None, self.timeout, scraping=self.scraping,
                                              testnet=self.testnet)
        self.session_auth = BitrueFutureApi(self.api_key, self.secret, None, self.timeout,
                                            proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        # Bitrue is one-way per contract: an order carries `open=OPEN/CLOSE`
        # and there is no positionSide/hedge parameter anywhere in the API,
        # nor any endpoint to switch position mode. Hardcoded like
        # grvt/kraken/bitmart rather than read from config, because a caller
        # passing True could not make Bitrue behave two-way.
        self.is_hedge_mode = False

    # ── Core infra ────────────────────────────────────────────────────────

    def is_success(self, json):
        """Bitrue mixes three response shapes across its 20 endpoints.

        * public market data returns a **bare** dict/list with no envelope
          (``/fapi/v1/depth``, ``/ticker``, ``/klines``, ``/contracts``)
        * v2 endpoints wrap in ``{"code": "0", "msg": "Success", "data": ...}``
          where ``code`` is a *string* zero
        * errors use a negative ``code`` (``-1121`` invalid contract,
          ``-1002``/``-1024`` auth) alongside ``"succ": false``

        Because envelope-less success is a real shape here, the final fallback
        has to accept a bare dict — which makes it essential to reject this
        SDK's own ``error_message``/``skip_message`` sentinels explicitly.
        They are bare ``{'msg': ...}`` dicts, so without that guard every
        ``if self.is_success(...)`` would read a failed call as a success and
        the position-lifecycle loops would spin forever on a dead order.
        """
        if json is None:
            return False
        # Bare list (contracts, klines) — an empty list is a valid "no rows".
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # Reject our own sentinels before the bare-dict fallback below.
        if json == self.error_message or json == self.skip_message:
            return False
        if json.get('succ') is False:
            return False
        if 'code' in json and json.get('code') is not None:
            try:
                return int(json['code']) == 0
            except (TypeError, ValueError):
                return False
        if 'error' in json:
            return False
        # A bare payload with no code/error key is a successful public read.
        # Guard against a sentinel-shaped dict sneaking through: real Bitrue
        # payloads always carry data keys, never a lone 'msg'.
        if set(json) == {'msg'}:
            return False
        return True

    def reformat_symbol(self, symbol):
        """``BTCUSDT`` → ``E-BTC-USDT`` (Bitrue's perpetual contract name).

        Idempotent: an already-native ``E-BTC-USDT`` is returned unchanged.
        The quote asset is split off first so bases containing the quote
        string (e.g. ``USDCUSDT``) are not mangled.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('$', '')
        # Already native: E-BTC-USDT / H-HT-USDT etc.
        if re.match(r'^[A-Z]-[A-Z0-9]+-[A-Z0-9]+$', s):
            return s
        # Tolerate a partially-native BTC-USDT.
        if '-' in s:
            parts = [p for p in s.split('-') if p]
            if len(parts) == 2:
                return f"E-{parts[0]}-{parts[1]}"
            return s
        m = re.match(r'^(.+?)(USDT|USDC|VUSD|USD)$', s)
        if not m:
            return s
        return f"E-{m.group(1)}-{m.group(2)}"

    def canonical_symbol(self, native):
        """``E-BTC-USDT`` → ``BTCUSDT`` (inverse of ``reformat_symbol``).

        Strips the leading contract-type prefix before joining, because
        ``clean_symbol`` on its own yields the wrong ``EBTCUSDT``.
        """
        if not native:
            return native
        s = str(native).upper()
        parts = [p for p in s.split('-') if p]
        if len(parts) == 3 and len(parts[0]) == 1:
            parts = parts[1:]
        return self.clean_symbol('-'.join(parts))

    def log(self, message=""):
        """Short function for logging or printing messages."""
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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             err = str(error).lower()
#             for token in (
#                 'insufficient',
#                 'balance not enough',
#                 'not enough balance',
#                 'no position',
#                 'position not exist',
#                 'less than the minimum',
#                 'min order',
#                 'minorder',
#                 'leverage',
#                 'invalid contract',
#                 'contract not open',
#                 'exceed',
#             ):
#                 if token in err:
#                     return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             for token in ('order not found', 'not exist', 'null id and oid',
#                           'already', 'no order'):
#                 if token in err:
#                     return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    # ── Contract-size helpers ─────────────────────────────────────────────

    def _multiplier(self, native_symbol):
        """Base-coin amount per contract for ``native_symbol`` (1.0 if unknown).

        Every quantity Bitrue reports is a contract count, so callers must
        scale by this to get coin units.
        """
        if not self._multipliers:
            try:
                details = self.get_symbol_details(9999)
                if self.is_success(details):
                    rows = details if isinstance(details, list) else details.get('data') or []
                    for row in rows:
                        if isinstance(row, dict) and row.get('symbol'):
                            try:
                                self._multipliers[row['symbol']] = float(row.get('multiplier') or 1)
                            except (TypeError, ValueError):
                                continue
            except Exception:
                return 1.0
        try:
            return float(self._multipliers.get(native_symbol) or 1.0)
        except (TypeError, ValueError):
            return 1.0

    # ── Market data ───────────────────────────────────────────────────────

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                                           response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Return ``{canonical_symbol: precision_dict}``.

        ``qtyPrecision`` is 0 and ``minStepQty`` is 1: order ``volume`` is a
        whole number of contracts. ``sizeMultiplier``/``contractSize`` carry
        the coins-per-contract so callers can convert a coin amount to
        contracts. ``nativeSymbol`` is the ``E-BTC-USDT`` form to send back.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.canonical_symbol(native) if native else ''

        def _process_symbol_info(info):
            native = info['symbol']
            multiplier = float(info.get('multiplier') or 1)
            price_precision = int(info.get('pricePrecision') or 0)
            self._multipliers[native] = multiplier
            return {
                'mintradeUSDT': float(info.get('minOrderMoney') or 0),
                # Bitrue's contracts feed carries no leverage range; the
                # documented bound for /fapi/v2/level_edit is 1..125. Real
                # per-contract caps need the authenticated leverageBracket.
                'minLever': 1,
                'maxLever': 125,
                'maxtradingQty': float(info.get('maxLimitVolume') or 0) or None,
                'minStepQty': 1.0,
                'minStepPrice': common.format_decimal_price(float(price_precision)),
                'qtyPrecision': 0,
                'pricePrecision': price_precision,
                'sizeMultiplier': multiplier,
                'contractSize': multiplier,
                'multiplierCoin': info.get('multiplierCoin'),
                'minOrderVolume': float(info.get('minOrderVolume') or 0),
                'nativeSymbol': native,
                'contractType': info.get('type'),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict) or not info.get('symbol'):
                    continue
                # status 0 = not tradeable.
                if info.get('status') is not None and int(info.get('status') or 0) != 1:
                    continue
                native = info['symbol']
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not self.is_success(symbol_details):
            return config
        items = symbol_details if isinstance(symbol_details, list) else symbol_details.get('data') or []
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
        return config  # Return empty dict if symbol not found


    def get_orderbook(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contractName': re_symbol, 'limit': min(int(limit or 100), _MAX_DEPTH)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                                           response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contractName': re_symbol, 'limit': min(max(int(limit or 20), 1), _MAX_DEPTH)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            raw_bids = response.get('bids') or []
            raw_asks = response.get('asks') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                cached = cacheDict['value']
                if cached.get('bid') in ('', None) or cached.get('ask') in ('', None):
                    return 0
                if float(cached['bid']) > float(cached['ask']):
                    return 0
                return float(cached['ask']) if is_ask else float(cached['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'contractName': re_symbol, 'limit': 5})
            if self.is_success(response):
                bids = response.get('bids') or []
                asks = response.get('asks') or []
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                           {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                cached = cacheDict['value']
                if cached.get('bid') in ('', None) or cached.get('ask') in ('', None):
                    return 0, 0
                if float(cached['bid']) >= float(cached['ask']):
                    return 0, 0
                return float(cached['bid']), float(cached['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_orderbook({'contractName': re_symbol, 'limit': 5})
            if self.is_success(response):
                bids = response.get('bids') or []
                asks = response.get('asks') or []
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                           {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Funding rate + index/mark price for one contract."""
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_index({'contractName': re_symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 43250.5}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('data', {})
            return {
                'funding_rate': float(data.get('fundingRate', 0)),
                'next_funding_time': int(data.get('nextFundingTime', 0)),
                'mark_price': float(data.get('markPrice', 0)),
            }
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """All 24h tickers, assembled by fan-out.

        Bitrue has no bulk ticker endpoint — ``/fapi/v1/ticker`` needs a
        ``contractName`` — so this issues one request per contract in a thread
        pool and returns a synthetic ``{'code': '0', 'data': [...]}`` envelope
        with ``symbol`` injected into each row. Cached for 60s by default
        because it is ~713 requests.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            details = self.get_symbol_details(9999)
            if not self.is_success(details):
                raise Exception(details)
            rows = details if isinstance(details, list) else details.get('data') or []
            natives = [r['symbol'] for r in rows
                       if isinstance(r, dict) and r.get('symbol')
                       and int(r.get('status') or 0) == 1]
            if not natives:
                raise Exception(details)

            # One pooled session for the whole sweep. The bare `requests`
            # module opens a fresh TCP+TLS connection per call, which measured
            # ~4x slower over 700 symbols (35s vs 9s). Only built when the
            # caller left `scraping` as the default module; a caller-supplied
            # session already pools.
            fanout_api = self.session_unauth
            own_session = None
            if self.scraping is requests:
                own_session = requests.Session()
                fanout_api = BitrueFutureApi("", "", None, self.timeout,
                                             scraping=own_session, testnet=self.testnet)

            def one(native):
                try:
                    t = fanout_api.get_ticker({'contractName': native})
                    if isinstance(t, dict) and 'last' in t:
                        return {**t, 'symbol': native}
                except Exception:
                    return None
                return None

            try:
                with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                    results = [r for r in pool.map(one, natives) if r]
            finally:
                if own_session is not None:
                    own_session.close()
            if not results:
                raise Exception('no tickers returned')
            # A partial sweep is still useful, but flag it: sustained fan-out
            # can trip Bitrue's CDN into 403-blocking the IP for a while, and
            # silently returning 3 of 713 symbols would look like a market
            # that mostly stopped trading.
            if len(results) < len(natives) * 0.9:
                self.log(f"*WARN* get_tickers: only {len(results)}/{len(natives)} "
                         f"contracts returned (possible rate-block)")
            response = {'code': '0', 'msg': 'Success', 'data': results}
            self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 300)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade ticker schema.

        Two Bitrue quirks are corrected here:

        * ``vol`` is a **contract count**, so it is scaled by the contract
          multiplier to give base-coin volume, and ``quoteVolume`` is derived
          as ``base × last`` (the ticker feed carries no quote total).
        * ``rose`` is a **fraction** (0.0076 = +0.76%), while the unified
          schema wants percent — so it is scaled by 100.

        Bitrue's ticker has no ``open``; it is derived from
        ``last / (1 + rose)`` so ``priceChange`` reconciles.
        """
        try:
            raw = self.get_tickers(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_tickers_response(raw, candidate_paths=[('data',)])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                native = r.get('symbol')
                rec = dict(r)
                mult = self._multiplier(native) if native else 1.0
                try:
                    last = float(rec.get('last') or 0)
                except (TypeError, ValueError):
                    last = 0.0
                # Contracts -> base coin.
                try:
                    base_vol = float(rec.get('vol') or 0) * mult
                except (TypeError, ValueError):
                    base_vol = 0.0
                rec['vol'] = base_vol
                rec['quoteVolume'] = base_vol * last
                # Fraction -> percent, and derive the 24h open.
                try:
                    rose = float(rec.get('rose') or 0)
                except (TypeError, ValueError):
                    rose = 0.0
                rec['priceChangePercent'] = rose * 100.0
                if rose != -1 and last:
                    open_price = last / (1.0 + rose)
                    rec['open'] = open_price
                    rec['priceChange'] = last - open_price
                if native:
                    rec['symbol'] = self.canonical_symbol(native)
                out = self.normalize_ticker_record(
                    rec,
                    last_keys=('last',),
                    bid_keys=('buy',),
                    ask_keys=('sell',),
                    open_keys=('open',),
                    high_keys=('high',),
                    low_keys=('low',),
                    vol_keys=('vol',),
                    quote_vol_keys=('quoteVolume',),
                    change_keys=('priceChange',),
                    change_pct_keys=('priceChangePercent',),
                    ts_keys=('time',),
                )
                if out:
                    normalized.append(out)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Recent trades for ``symbol``.

        Bitrue publishes **no** public trade feed — ``/fapi/v1/trades`` is a
        hard 404 and the official endpoint list has no equivalent — so this
        returns the authenticated account's own fills for the contract
        (``/fapi/v2/myTrades``). It therefore needs credentials and is NOT a
        market-wide tape, unlike the same method on other SDKs.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(),
                                                  self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'contractName': re_symbol, 'limit': min(int(limit or 100), 1000)}
            response = self.session_auth.get_my_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(),
                                           self._user_key(symbol), response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize trades to ``[{'price','quantity','timestamp','is_buyer_maker'}]``.

        ``qty`` is a contract count, so it is scaled by the contract
        multiplier to give a coin quantity. See ``get_market_trades`` for the
        caveat that this is the account's own tape, not the public one.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []
            mult = self._multiplier(self.reformat_symbol(symbol))
            normalized = []
            for trade in trades:
                if not isinstance(trade, dict):
                    continue
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None:
                        # isBuyer/isMaker describe THIS account's fill; a
                        # buyer-maker fill means the resting order was a bid.
                        if 'isMaker' in trade and 'isBuyer' in trade:
                            is_buyer_maker = bool(trade.get('isMaker')) and bool(trade.get('isBuyer'))
                        elif isinstance(trade.get('side'), str):
                            is_buyer_maker = trade['side'].strip().upper() == 'SELL'
                    ts = int(trade.get('ctime') or trade.get('cTime')
                             or trade.get('time') or trade.get('timestamp') or 0)
                    if 0 < ts < 10 ** 12:
                        ts *= 1000
                    normalized.append({
                        'price': float(trade.get('price') or 0),
                        'quantity': float(trade.get('qty') or trade.get('volume') or 0) * mult,
                        'timestamp': ts,
                        'is_buyer_maker': bool(is_buyer_maker) if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Raw klines.

        Bitrue's kline endpoint accepts only ``contractName``/``interval``/
        ``limit`` — there is no time-range filter — so ``start_time`` and
        ``end_time`` are accepted for signature parity and applied client-side
        by ``get_kline_normalize`` instead.
        """
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe, timeframe)
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'contractName': re_symbol,
                'interval': native_tf,
                'limit': min(int(limit or 100), _MAX_KLINE),
            }
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """8-field candles ``[ts_ms, o, h, l, c, base_vol, quote_vol, trades]`` ascending.

        Bitrue returns candles newest-first and denominates ``vol`` in
        contracts, with ``amount`` as contracts × price. Both are scaled by
        the contract multiplier so base/quote volumes are in coin/USDT like
        every other SDK. ``trades`` is 0 — the feed has no count.

        The endpoint has no time-range parameters, so ``start_time`` /
        ``end_time`` filter the fetched window client-side.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            re_symbol = self.reformat_symbol(symbol)

            want = min(int(limit or 100), _MAX_KLINE)
            if start_ms and end_ms:
                # Ask for enough rows to cover the requested span.
                span_min = _TIMEFRAME_MINUTES.get(timeframe, 1)
                needed = int((end_ms - start_ms) / (span_min * 60_000)) + 2
                want = min(max(needed, 1), _MAX_KLINE)
            params = {'contractName': re_symbol, 'interval': native_tf, 'limit': want}
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            candles = response if isinstance(response, list) else response.get('data') or []
            mult = self._multiplier(re_symbol)
            normalized = []
            for c in candles:
                if not isinstance(c, dict):
                    continue
                try:
                    ts = int(c.get('idx') or 0)
                    if 0 < ts < 10 ** 12:
                        ts *= 1000
                    if start_ms and ts < start_ms:
                        continue
                    if end_ms and ts > end_ms:
                        continue
                    contracts = float(c.get('vol') or 0)
                    normalized.append([
                        ts,
                        float(c.get('open') or 0),
                        float(c.get('high') or 0),
                        float(c.get('low') or 0),
                        float(c.get('close') or 0),
                        contracts * mult,                      # base volume
                        float(c.get('amount') or 0) * mult,    # quote volume
                        0,
                    ])
                except (KeyError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ── Account & positions ───────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),
                                                  self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),
                                           self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Open positions — sourced from the account payload.

        Bitrue has no positions endpoint; ``/fapi/v2/account`` nests them
        under ``data.account[].positionVos[].positions[]``.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),
                                                  self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(),
                                           self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def _flatten_positions(self, raw):
        """Pull the nested position rows out of an account payload.

        Shape: ``data.account[] -> positionVos[] -> positions[]``. The
        contract name lives on the ``positionVos`` parent, so it is copied
        down onto each row. v1 omits the ``data`` wrapper, so both are handled.
        """
        out = []
        if not isinstance(raw, dict):
            return out
        container = raw.get('data') if isinstance(raw.get('data'), dict) else raw
        accounts = container.get('account') if isinstance(container, dict) else None
        if not isinstance(accounts, list):
            return out
        for acct in accounts:
            if not isinstance(acct, dict):
                continue
            for vo in acct.get('positionVos') or []:
                if not isinstance(vo, dict):
                    continue
                native = vo.get('contractName')
                for pos in vo.get('positions') or []:
                    if not isinstance(pos, dict):
                        continue
                    row = dict(pos)
                    row.setdefault('contractName', native)
                    row.setdefault('marginCoin', acct.get('marginCoin'))
                    out.append(row)
        return out

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema.

        ``volume`` is an unsigned contract count with the direction in
        ``side`` (BUY/SELL), so it is scaled by the contract multiplier to a
        coin amount. ``positionType`` is 1=cross / 2=isolated.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            out = []
            for r in self._flatten_positions(raw):
                try:
                    native = r.get('contractName')
                    rec_in = dict(r)
                    mult = self._multiplier(native) if native else 1.0
                    try:
                        rec_in['volume'] = float(r.get('volume') or 0) * mult
                    except (TypeError, ValueError):
                        pass
                    if native:
                        rec_in['symbol'] = self.canonical_symbol(native)
                    rec = self.normalize_position_record(
                        rec_in,
                        symbol_keys=('symbol', 'contractName'),
                        size_keys=('volume',),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'BUY': 'long', 'SELL': 'short',
                                  'buy': 'long', 'sell': 'short'},
                        entry_keys=('avgPrice', 'openPrice'),
                        mark_keys=('indexPrice',),
                        leverage_keys=('leverageLevel',),
                        pnl_keys=('unRealizedAmount', 'openRealizedAmount'),
                        notional_keys=('positionBalance',),
                        liq_keys=('forceLiquidationPrice',),
                        margin_mode_keys=('positionType',),
                        margin_mode_map={1: 'cross', 2: 'isolated',
                                         '1': 'cross', '2': 'isolated'},
                        ts_keys=('mtime', 'ctime'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Closed-position history.

        Bitrue exposes no closed-PnL feed; the nearest equivalent is the
        forced-liquidation history, which is what this returns.
        """
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION,
                                                  self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['contractName'] = self.reformat_symbol(symbol)
            if startTime:
                params['startTime'] = int(self._to_ms(startTime) or 0) or None
            if endTime:
                params['endTime'] = int(self._to_ms(endTime) or 0) or None
            response = self.session_auth.get_force_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                                           cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Orders ────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', str(symbol))
        # Bitrue caps clientOrderId at 32 characters.
        return f"{cleaned}{random_suffix}"[:32]

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place an order.

        ``size`` is a whole number of contracts — Bitrue's ``volume`` is a
        contract count, and one contract equals ``sizeMultiplier`` of the base
        coin (see ``get_precision``).

        Reduce-only rides on ``open='CLOSE'`` rather than a flag, and ``side``
        is the literal action: closing a long is ``SELL`` + ``CLOSE``.
        ``marginMode`` maps to ``positionType`` (1 cross / 2 isolated).

        ``is_hedge`` is accepted for interface parity with the other futures
        SDKs but has no effect: Bitrue's order payload has no positionSide and
        the API exposes no position-mode switch.
        """
        try:
            if clientOid is None:
                prefix = 'MARKET' if str(orderType).lower() == 'market' else 'LIMIT'
                clientOid = (prefix + re.sub(r'[^0-9a-zA-Z]', '', str(symbol))
                             + "{:0>2d}".format(datetime.now().hour)
                             + str(common.random_digits(8)))[:32]
            re_symbol = self.reformat_symbol(symbol)
            is_market = str(orderType).lower() == 'market'
            # LIMIT/MARKET go in `type`; IOC/FOK/POST_ONLY are also `type`
            # values on this API, so a post-only limit is type=POST_ONLY.
            force_key = str(force).lower()
            if is_market:
                order_type = 'MARKET'
            elif force_key in ('post_only', 'gtx'):
                order_type = 'POST_ONLY'
            elif force_key == 'ioc':
                order_type = 'IOC'
            elif force_key == 'fok':
                order_type = 'FOK'
            else:
                order_type = 'LIMIT'
            position_type = 2 if str(marginMode).lower() in ('isolated', 'isolate', '2') else 1
            volume = str(int(float(size)))
            params = {
                'contractName': re_symbol,
                'side': str(side).upper(),
                'type': order_type,
                'positionType': position_type,
                'open': 'CLOSE' if reduce else 'OPEN',
                'volume': volume,
                'clientOrderId': str(clientOid),
            }
            # `amount` is documented required=true on /fapi/v2/order, so
            # omitting it risks a rejected order. It is the order's notional:
            # contracts * contractSize * price. Market orders have no price to
            # compute it from, so it is only sent for limits.
            if not is_market:
                params['price'] = common.float_to_str(price)
                try:
                    notional = int(float(size)) * self._multiplier(re_symbol) * float(price)
                    if notional > 0:
                        params['amount'] = common.float_to_str(notional)
                except (TypeError, ValueError):
                    pass
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def _order_rows(self, response):
        """Order rows from any of Bitrue's order responses (v1 bare list or v2 data)."""
        if isinstance(response, list):
            return [r for r in response if isinstance(r, dict)]
        if not isinstance(response, dict):
            return []
        data = response.get('data')
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
        if isinstance(data, dict):
            return [data]
        return []

    def _order_field(self, response, *names):
        for row in self._order_rows(response):
            for n in names:
                if row.get(n) is not None:
                    return row[n]
        if isinstance(response, dict):
            for n in names:
                if response.get(n) is not None:
                    return response[n]
        return None

    def _order_id(self, response):
        return self._order_field(response, 'orderId', 'order_id', 'id')

    def _order_state(self, response):
        state = self._order_field(response, 'status', 'state')
        return str(state).upper() if state is not None else ''

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(),
                                                      self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {'contractName': self.reformat_symbol(symbol)}
            if orderId is not None:
                params['orderId'] = str(orderId)
            elif clientOid is not None:
                params['clientOrderId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(),
                                           self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            out = self.log_error(e)
            if out == self.skip_message:
                # The cancel-flow tokens ('order not found', 'not exist',
                # 'Null Id and Oid', ...) skip cancel calls, but the old
                # handler retried them everywhere else (e.g. a parameter-less
                # get_order), so remap the skip verdict back to the retry
                # sentinel; last_error_class is still recorded.
                return self.error_message
            return out

    def get_pending_orders(self, symbol=None, delay=-1):
        """Open orders.

        ``contractName`` is mandatory on Bitrue, so a symbol is required —
        there is no all-contracts open-orders call.
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(),
                                                  self._user_key(symbol or ''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not symbol:
                raise Exception("symbol is required: Bitrue openOrders needs contractName")
            params = {'contractName': self.reformat_symbol(symbol)}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(),
                                           self._user_key(symbol or ''), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {'contractName': self.reformat_symbol(symbol)}
            if orderId is not None:
                params['orderId'] = str(orderId)
            elif clientOid is not None:
                params['clientOrderId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        """Cancel several orders. Bitrue has no batch route, so this loops."""
        try:
            ids = list(orderId or [])
            coids = list(clientOid or [])
            if not ids and not coids:
                raise Exception("Null Id and Oid")
            results = []
            for oid in ids:
                results.append(self.cancel_order(symbol, orderId=oid))
            for coid in coids:
                results.append(self.cancel_order(symbol, clientOid=coid))
            for r in results:
                if self.is_success(r):
                    return {'code': '0', 'msg': 'Success', 'data': results}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbol=None):
        """Cancel open orders.

        Bitrue's cancel-all is **per contract** (``contractName`` is
        required), so with no symbol this fans out over every contract that
        currently has open orders. Pass ``symbol`` to cancel just one.
        """
        try:
            if symbol:
                response = self.session_auth.cancel_all_orders(
                    {'contractName': self.reformat_symbol(symbol)})
                if self.is_success(response):
                    return response
                raise Exception(response)
            details = self.get_symbol_details(9999)
            if not self.is_success(details):
                raise Exception(details)
            rows = details if isinstance(details, list) else details.get('data') or []
            natives = [r['symbol'] for r in rows
                       if isinstance(r, dict) and r.get('symbol')
                       and int(r.get('status') or 0) == 1]

            def cancel_one(native):
                try:
                    pending = self.session_auth.get_open_orders({'contractName': native})
                    if not self.is_success(pending) or not self._order_rows(pending):
                        return None
                    return self.session_auth.cancel_all_orders({'contractName': native})
                except Exception:
                    return None

            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                results = [r for r in pool.map(cancel_one, natives) if r is not None]
            return {'code': '0', 'msg': 'Success', 'data': results}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Bitrue has no amend endpoint — cancel and let the caller re-place.

        Mirrors the kucoin wrapper: cancels, then reports that a new order
        must be placed separately.
        """
        try:
            cancel_result = self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(cancel_result):
                if cancel_result == self.skip_message:
                    return self.skip_message
                return self.error_message
            return {'code': '0', 'msg': 'Order cancelled. Place new order separately.'}
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {
                'contractName': self.reformat_symbol(symbol),
                'leverage': int(leverage),
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if self._order_state(order) in _DEAD_STATES + ('FILLED',):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status) or cancel_status == self.skip_message:
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): Bitrue stores a
        closing order with the side of the closing action, so a caller closing
        a long passes ``'SELL'``. Reduce intent is read from ``action``
        (OPEN/CLOSE), since there is no reduceOnly flag.
        """
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if orders_id == [] or orders_id is None:
            orders_id = []
            for single_order in self._order_rows(all_order):
                order_symbol = single_order.get('contractName')
                if order_symbol and str(order_symbol).upper() != re_symbol.upper():
                    continue
                if str(single_order.get('side', '')).upper() != str(side).upper():
                    continue
                order_reduce = str(single_order.get('action', 'OPEN')).upper() == 'CLOSE'
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price') or 0) == skip_price:
                    continue
                if single_order.get('orderId') is not None:
                    orders_id.append(single_order['orderId'])
        if orders_id:
            self.cancel_orders(symbol, orders_id)
            sleep(1)

    # ── Position lifecycle ────────────────────────────────────────────────

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not reduce)
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            if placeOrder == self.skip_message:
                return placeOrder
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status in _OPEN_STATES + ('FILLED',):
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce,
                                                       price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = self._order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status in _OPEN_STATES + ('FILLED',):
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce,
                                                       price_precision, is_long, None)
        return orderStatus

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'gtc'
            orderType = 'market'
        if not reduce:
            time_in_force = 'gtc'
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce,
                                          time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    @staticmethod
    def order_normalize(raw):
        """Normalize Bitrue order response to unified dict.

        Input:  nested dict {code, data: {orderId/order_id, avgPrice/price, status/state}}
                or flat dict {orderId, avgPrice, status}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        # Try nested data wrapper first
        data = raw.get("data")
        if isinstance(data, dict):
            oid = data.get("orderId") or data.get("order_id")
            if oid is not None:
                return {
                    "orderId": oid,
                    "avgPrice": data.get("avgPrice") or data.get("price"),
                    "status": data.get("status") or data.get("state"),
                }
        # Fall back to flat dict
        oid = raw.get("orderId") or raw.get("order_id")
        if oid is None:
            return None
        return {
            "orderId": oid,
            "avgPrice": raw.get("avgPrice") or raw.get("price"),
            "status": raw.get("status") or raw.get("state"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            order_id = self._order_id(placeOrder)
            if order_id is None:
                return self.error_message
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status == 'FILLED':
                    return orderStatus
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce,
                                                      price_precision, is_long, is_market)
                    continue
                sleep(0.5)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            order_id = self._order_id(placeOrder)
            if order_id is None:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._order_state(orderStatus)
                if status == 'FILLED':
                    break
                elif status in _DEAD_STATES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce,
                                                      price_precision, is_long, is_market)
                    continue
                sleep(0.5)
        return orderStatus


if __name__ == "__main__":
    import env

BitrueFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO