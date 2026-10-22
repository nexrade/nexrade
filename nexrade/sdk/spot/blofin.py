"""Blofin SPOT SDK (docs.blofin.com/spot.html).

BloFin exposes spot REST on the same host as its futures product
(``https://openapi.blofin.com/api/v1/...``) but under a dedicated
``/api/v1/spot/...`` namespace with its own signer:

* ``prehash = requestPath(+?query) + METHOD + timestamp + NONCE + body``
  where NONCE is a DISTINCT UUID value (NOT the timestamp — that is the
  futures convention).
* ``ACCESS-SIGN = Base64(hex(HMAC-SHA256(secret, prehash)))`` (88 chars).
* ``instType=SPOT`` is a REQUIRED parameter on every endpoint.
* Envelope ``{"code":"0","msg","data":[...]}``, code is a STRING.

vs the futures product (``nexrade/sdk/future/blofin.py``), which signs
``path + method + timestamp + timestamp + body`` and lives under
``/api/v1/...`` paths (no ``spot/`` segment). Keep the two straight.

Spot specifics, verified live and from the docs page:

* **Symbols are ``BTC-USDT``** (base-quote, no suffix); ``reformat_symbol``
  inserts the dash.
* **``size`` is BASE-CURRENCY quantity** (spot: minSize/lotSize are "the
  quantity in base currency", per the instruments docs) — unlike futures,
  there is no contract multiplier; ``sizeMultiplier`` is 1.0.
* **``orderType`` is ``market | limit | post_only | fok | ioc``** in ONE field
  (like OKX's ``ordType``) — NOT the futures split of
  ``orderType`` + ``type=post_only``.
* **Market orders omit ``price``** ("Not applicable to market" per docs).
* Order states: ``live`` / ``partially_filled`` (working), ``filled`` /
  ``effective`` (done), ``canceled`` / ``order_failed`` (gone) — same as
  futures.
* Balance is ``GET /api/v1/asset/balances?accountType=spot`` →
  ``[{currency, balance, available, frozen, bonus}]``.
"""

import os
import sys

import requests
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep
from typing import Any, Dict
import re
import random

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.blofin import BlofinSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Canonical nexrade timeframe -> Blofin spot candle ``bar`` (OKX-style).
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '2h': '2H', '4h': '4H', '6h': '6H', '12h': '12H',
    '1d': '1D', '1w': '1W', '1M': '1M',
}

# SPOT orderType: TIF rides in ONE field (like OKX ordType).
_TIF_MAP = {
    'post_only': 'post_only',
    'gtc': 'limit',
    'ioc': 'ioc',
    'fok': 'fok',
}

_OPEN_STATES = ('live', 'partially_filled')
_DONE_STATES = ('filled', 'effective')
_GONE_STATES = ('canceled', 'order_failed')


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_balance': (0, 0),
        'get_bid_ask': (0, 0),
        'get_price': 0,
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        '401': (AUTHENTICATION, GENERAL_ERROR),
        'bad request': (OPERATION_FAILED, TRADE_ERROR),
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient available balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'invalid parameter': (OPERATION_FAILED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'order does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'unauthorized': (AUTHENTICATION, TRADE_ERROR),
            # derived labels (skip on match):
        '102002': (INVALID_ORDER, TRADE_ERROR),
        '102005': (INVALID_ORDER, TRADE_ERROR),
        '102014': (INVALID_ORDER, TRADE_ERROR),
        '102015': (INVALID_ORDER, TRADE_ERROR),
        '102022': (INVALID_ORDER, TRADE_ERROR),
        '102037': (INVALID_ORDER, TRADE_ERROR),
        '102038': (INVALID_ORDER, TRADE_ERROR),
        '102039': (INVALID_ORDER, TRADE_ERROR),
        '102040': (INVALID_ORDER, TRADE_ERROR),
        '102047': (INVALID_ORDER, TRADE_ERROR),
        '102048': (INVALID_ORDER, TRADE_ERROR),
        '102049': (INVALID_ORDER, TRADE_ERROR),
        '102050': (INVALID_ORDER, TRADE_ERROR),
        '102051': (INVALID_ORDER, TRADE_ERROR),
        '102052': (INVALID_ORDER, TRADE_ERROR),
        '102053': (INVALID_ORDER, TRADE_ERROR),
        '102054': (INVALID_ORDER, TRADE_ERROR),
        '102055': (INVALID_ORDER, TRADE_ERROR),
        '102064': (INVALID_ORDER, TRADE_ERROR),
        '102065': (INVALID_ORDER, TRADE_ERROR),
        '102067': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '102068': (INVALID_ORDER, TRADE_ERROR),
        '102089': (INVALID_ORDER, TRADE_ERROR),
        '103003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '110006': (INVALID_ORDER, TRADE_ERROR),
        '110019': (INVALID_ORDER, TRADE_ERROR),
        '148082': (INVALID_ORDER, TRADE_ERROR),
        '148083': (INVALID_ORDER, TRADE_ERROR),
        '150003': (INVALID_ORDER, TRADE_ERROR),
        '150004': (INVALID_ORDER, TRADE_ERROR),
        '152001': (INVALID_ORDER, TRADE_ERROR),
        '152002': (INVALID_ORDER, TRADE_ERROR),
        '152003': (INVALID_ORDER, TRADE_ERROR),
        '152004': (INVALID_ORDER, TRADE_ERROR),
        '152005': (INVALID_ORDER, TRADE_ERROR),
        '152006': (INVALID_ORDER, TRADE_ERROR),
        '152007': (INVALID_ORDER, TRADE_ERROR),
        '152008': (INVALID_ORDER, TRADE_ERROR),
        '152009': (INVALID_ORDER, TRADE_ERROR),
        '152011': (PERMISSION_DENIED, GENERAL_ERROR),
        '152012': (INVALID_ORDER, TRADE_ERROR),
        '152013': (PERMISSION_DENIED, GENERAL_ERROR),
        '152014': (INVALID_ORDER, TRADE_ERROR),
        '152015': (INVALID_ORDER, TRADE_ERROR),
        '152022': (INVALID_ORDER, TRADE_ERROR),
        '152023': (PERMISSION_DENIED, GENERAL_ERROR),
        '152024': (PERMISSION_DENIED, GENERAL_ERROR),
        '152025': (PERMISSION_DENIED, GENERAL_ERROR),
        '152026': (INVALID_ORDER, TRADE_ERROR),
        '152027': (INVALID_ORDER, TRADE_ERROR),
        '152028': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '152029': (PERMISSION_DENIED, GENERAL_ERROR),
        '152032': (PERMISSION_DENIED, GENERAL_ERROR),
        '152401': (AUTHENTICATION, GENERAL_ERROR),
        '152402': (AUTHENTICATION, GENERAL_ERROR),
        '152404': (PERMISSION_DENIED, GENERAL_ERROR),
        '152406': (PERMISSION_DENIED, GENERAL_ERROR),
        '152408': (AUTHENTICATION, GENERAL_ERROR),
        '152409': (AUTHENTICATION, GENERAL_ERROR),
        '152422': (INVALID_ORDER, TRADE_ERROR),
        '152423': (INVALID_ORDER, TRADE_ERROR),
        '152428': (INVALID_ORDER, TRADE_ERROR),
        '152429': (INVALID_ORDER, TRADE_ERROR),
        '400': (INVALID_ORDER, TRADE_ERROR),
        '404': (INVALID_ORDER, TRADE_ERROR),
        '405': (INVALID_ORDER, TRADE_ERROR),
        '406': (INVALID_ORDER, TRADE_ERROR),
        '542': (INVALID_ORDER, TRADE_ERROR),
        'Order failed. Insufficient USDT margin in account': (INSUFFICIENT_FUNDS, TRADE_ERROR),
},
}

class BlofinSpotSdk(Base):
    """Blofin spot SDK. Config keys follow the repo-wide spot convention."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.testnet = config.get('testnet', False)
        self.redis_cache: RedisCache = resolve_cache(config)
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
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = BlofinSpotApi(
            "", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = BlofinSpotApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Canonical ``BTCUSDT`` -> Blofin spot native ``BTC-USDT``."""
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('_', '').replace('/', '')
        if '-' in s:
            return s
        return re.sub(r'(USDT|USDC|USD|TRY|EUR|BTC|ETH)$', r'-\1', s)

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        if isinstance(response, list):
            return len(response) > 0
        if not isinstance(response, dict):
            return False
        if str(response.get('code', '')) != '0':
            return False
        return 'data' in response

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = "*ERROR* " + str(func) + " | " + str(error)
#             if html_error := self.extract_html_error(error):
#                 mess += " | html_error=" + str(html_error)
#             if params:
#                 mess += " | params=" + str(params)
#             self.log(mess)
#         err_str = str(error).lower()
#         if any(k in err_str for k in (
#             'insufficient balance', 'order does not exist', 'bad request',
#             'invalid parameter', '401', 'unauthorized', 'insufficient available balance',
#         )):
#             return self.skip_message
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func in ('place_order', 'batch_place_orders'):
#             if any(k in err_str for k in ('insufficient', 'balance', 'minimum', 'invalid')):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if 'order does not exist' in err_str or 'canceled' in err_str:
#                 return self.skip_message
#         if not self.debug:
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
            response = self.session_unauth.get_books(
                {'instType': 'SPOT', 'instId': re_symbol, 'size': 5})
            if self.is_success(response):
                data = response.get('data') or []
                if not data:
                    return 0
                asks = data[0].get('asks') or []
                bids = data[0].get('bids') or []
                if not asks or not bids:
                    return 0
                ask = float(asks[-1][0])
                bid = float(bids[0][0])
                if bid >= ask:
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
                return val['bid'], val['ask']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instType': 'SPOT', 'instId': re_symbol, 'size': 5})
            if self.is_success(response):
                data = response.get('data') or []
                if not data:
                    return 0, 0
                asks = data[0].get('asks') or []
                bids = data[0].get('bids') or []
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[-1][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instType': 'SPOT', 'instId': re_symbol,
                 'size': min(int(limit) or 100, 100)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_books(
                {'instType': 'SPOT', 'instId': re_symbol,
                 'size': min(int(limit) or 20, 100)})
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') or []
            if not data:
                return self.error_message
            asks = data[0].get('asks') or []
            bids = data[0].get('bids') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in bids],
                          key=lambda x: x[0], reverse=True)[:limit]
            asks = sorted([[float(e[0]), float(e[1])] for e in asks],
                          key=lambda x: x[0])[:limit]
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_trades(
                {'instType': 'SPOT', 'instId': re_symbol,
                 'limit': min(int(limit) or 100, 100)})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        try:
            response = self.get_market_trades(symbol, limit)
            trades = response.get('data') if self.is_success(response) else []
            normalized = []
            for t in (trades or []):
                if not isinstance(t, dict):
                    continue
                try:
                    side = str(t.get('side') or '').lower()
                    normalized.append({
                        'price': float(t.get('price') or 0),
                        'quantity': float(t.get('size') or 0),
                        'timestamp': int(t.get('ts') or 0),
                        'is_buyer_maker': side == 'sell',
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized[:limit]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None,
                   limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'instType': 'SPOT', 'instId': re_symbol,
                      'bar': _TIMEFRAME_MAP[timeframe]}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['after'] = int(start_ms)
            if end_ms:
                params['before'] = int(end_ms)
            if not start_ms:
                params['limit'] = min(int(limit) or 100, 300)
            response = self.session_unauth.get_candles(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'instType': 'SPOT', 'instId': re_symbol,
                      'bar': _TIMEFRAME_MAP[timeframe]}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            if start_ms:
                params['after'] = int(start_ms)
            if end_ms:
                params['before'] = int(end_ms)
            if not start_ms:
                params['limit'] = min(int(limit) or 200, 300)
            response = self.session_unauth.get_candles(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data') or []
            normalized = []
            for c in candles:
                if not isinstance(c, list) or len(c) < 7:
                    continue
                try:
                    normalized.append([
                        int(c[0]),
                        float(c[1]),
                        float(c[2]),
                        float(c[3]),
                        float(c[4]),
                        float(c[6]),
                        float(c[7]) if len(c) > 7 else 0.0,
                        0,
                    ])
                except (ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_tickers({'instType': 'SPOT'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(), "", response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        try:
            raw = self.get_tickers(delay)
            records = raw.get('data') if self.is_success(raw) else []
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('instId',),
                    last_keys=('last',),
                    bid_keys=('bidPrice',),
                    ask_keys=('askPrice',),
                    open_keys=('open24h',),
                    high_keys=('high24h',),
                    low_keys=('low24h',),
                    vol_keys=('volCurrency24h', 'vol24h'),
                    ts_keys=('ts',),
                )
                if rec and not rec['quoteVolume']:
                    try:
                        rec['quoteVolume'] = round(rec['lastPrice'] * rec['volume'], 8)
                    except (TypeError, ValueError):
                        pass
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_instruments({'instType': 'SPOT'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Canonical spot precision struct, keyed by unified symbol (BTCUSDT).

        Spot ``size`` is a base-currency quantity, so ``sizeMultiplier`` is 1.0
        and ``mintradingQty`` = ``minSize`` (base units). ``mintradeUSDT`` is
        priced off the live ticker (the instrument has no notional field).
        """
        def _process_symbol_info(info, ticker):
            tick_sz = str(info.get('tickSize') or '0')
            lot_sz = str(info.get('lotSize') or '0')
            min_sz = str(info.get('minSize') or '0')
            max_mkt_sz = str(info.get('maxMarketSize') or '0')
            try:
                price_precision = common.get_precision_float(float(tick_sz)) if float(tick_sz) > 0 else 0
            except Exception:
                price_precision = 0
            try:
                qty_precision = common.get_precision_float(float(lot_sz)) if float(lot_sz) > 0 else 0
            except Exception:
                qty_precision = 0
            try:
                bid = float(ticker.get('bidPrice') or 0)
            except Exception:
                bid = 0.0
            min_qty = float(min_sz) if min_sz else 0
            return {
                'instId': info.get('instId') or '',
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': float(tick_sz) if tick_sz else 0,
                'minStepQty': float(lot_sz) if lot_sz else 0,
                'sizeMultiplier': 1.0,
                'mintradeUSDT': round(min_qty * bid, 8) if bid > 0 else 0.0,
                'mintradingQty': min_qty,
                'minLever': 1,
                'maxLever': 1,
                'maxtradingQty': float(max_mkt_sz) if max_mkt_sz and max_mkt_sz != '0' else None,
                'allowTradingAPI': True,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('state') and info['state'] != 'live':
                    continue
                native = info.get('instId') or ''
                key = self.reformat_symbol(native).replace('_', '').replace('-', '')
                if not key:
                    continue
                try:
                    ticker = symbol_lookup.get(native, {})
                    yield key, native, _process_symbol_info(info, ticker)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('data') or []
        if not isinstance(items, list):
            return config

        symbol_lookup = {}
        tickers = self.get_tickers(9999)
        if self.is_success(tickers) and isinstance(tickers, dict):
            for t in (tickers.get('data') or []):
                if isinstance(t, dict) and t.get('instId'):
                    symbol_lookup[t['instId']] = t

        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config

        wanted = self.reformat_symbol(symbol).replace('_', '').replace('-', '')
        for key, _native, entry in _entries():
            if key == wanted or self.reformat_symbol(symbol).upper().replace('-', '') == key:
                config[wanted] = entry
                return config

        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config

    # ------------------------------------------------------------------
    # Account (private)
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_asset_balances({'accountType': 'spot'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token='USDT', delay=-1):
        # Returns (available, total) for token from the spot balance.
        cache_key = self._user_key(token)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val.get('available', 0), val.get('total', 0)
        try:
            wallet = self.get_account_wallet(delay=0 if delay > 0 else -1)
            if not self.is_success(wallet):
                return 0, 0
            for item in (wallet.get('data') or []):
                if item.get('currency') == token:
                    total = float(item.get('balance') or item.get('total') or 0)
                    avail = float(item.get('available') or 0)
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE, self._cache_key(), cache_key,
                        {'available': avail, 'total': total}, 9999)
                    return avail, total
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        # IMPORTANT: classify strategy by name_strategy.
        random_suffix = str(common.random_digits(10))
        if is_custom:
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return (cleaned_strategy + random_suffix)[:32]
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return (cleaned_symbol + random_suffix)[:32]

    # ------------------------------------------------------------------
    # Orders (private)
    # ------------------------------------------------------------------

    def place_order(self, symbol, qty, price, side, order_type='limit',
                    client_oid=None, force='gtc'):
        # Spot orderType takes market/limit/post_only/fok/ioc in ONE field;
        # market orders omit price. qty is base currency.
        try:
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            re_symbol = self.reformat_symbol(symbol)
            ord_type = _TIF_MAP.get(str(force).lower(), 'limit')
            if str(order_type).lower() == 'market':
                ord_type = 'market'
            params = {
                'instType': 'SPOT',
                'instId': re_symbol,
                'side': str(side).lower(),
                'orderType': ord_type,
                'size': common.float_to_str(qty),
                'clientOrderId': client_oid,
                'brokerId': 'ec6dd3a7dd982d0b',
            }
            if ord_type != 'market':
                params['price'] = common.float_to_str(price)
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                data = response.get('data')
                if isinstance(data, list) and data and str(data[0].get('code', '0')) != '0':
                    raise Exception(data[0])
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            params = {'instType': 'SPOT'}
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['clientOrderId'] = str(clientOid)
            params['instId'] = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                data = response.get('data')
                if isinstance(data, dict) and str(data.get('code', '0')) != '0':
                    raise Exception(data)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orders_id):
        # Batch cancel by orderId list (max 10 per call per docs).
        try:
            re_symbol = self.reformat_symbol(symbol)
            ids = [str(i) for i in (orders_id or []) if i]
            if not ids:
                return {'code': '0', 'msg': 'success', 'data': []}
            results = []
            for chunk_start in range(0, len(ids), 10):
                chunk = ids[chunk_start:chunk_start + 10]
                response = self.session_auth.cancel_batch_orders(
                    {'instType': 'SPOT', 'instId': re_symbol, 'orderIds': chunk})
                if self.is_success(response):
                    results.extend(response.get('data') or [])
                else:
                    raise Exception(response)
            return {'code': '0', 'msg': 'success', 'data': results}
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(oid))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            params = {'instType': 'SPOT', 'instId': self.reformat_symbol(symbol)}
            if orderId:
                params['orderId'] = str(orderId)
            else:
                params['clientOrderId'] = str(clientOid)
            response = self.session_auth.get_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL, self._cache_key(),
                    self._user_key(oid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instType': 'SPOT', 'instId': re_symbol, 'limit': 100}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER, self._cache_key(), cache_key,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instType': 'SPOT', 'instId': re_symbol, 'limit': 100}
            response = self.session_auth.get_history_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ALL_ORDER, self._cache_key(), cache_key,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES, self._cache_key(), cache_key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'instType': 'SPOT', 'limit': 100}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_fills(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_TRADES, self._cache_key(), cache_key,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orders):
        # orders: list of dicts with keys side/orderType/size/price/clientOrderId
        try:
            re_symbol = self.reformat_symbol(symbol)
            order_list = []
            for o in (orders or []):
                item = {
                    'instId': re_symbol,
                    'side': str(o.get('side', '')).lower(),
                    'orderType': o.get('orderType', 'limit'),
                    'size': common.float_to_str(o.get('size')),
                    'clientOrderId': o.get('clientOrderId') or self.create_client_oid(symbol),
                }
                if o.get('price') is not None and item['orderType'] != 'market':
                    item['price'] = common.float_to_str(o.get('price'))
                order_list.append(item)
            if not order_list:
                return {'code': '0', 'msg': 'success', 'data': []}
            params = {'instType': 'SPOT', 'instId': re_symbol, 'orderList': order_list}
            response = self.session_auth.batch_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Lifecycle methods (required by BaseSpot)
    # ------------------------------------------------------------------

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for order in all_orders:
                if order.get('instId') not in (symbol, re_symbol):
                    continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "sell", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(1)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for order in all_orders:
                if order.get('instId') not in (symbol, re_symbol):
                    continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "buy", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="buy", skip_price=0, skip_text_id=None, all_orders=None):
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0
        for order in all_orders:
            if order.get('instId') not in (symbol, re_symbol):
                continue
            if str(order.get('side', '')).lower() != str(side).lower():
                continue
            if skip_text_id is not None:
                if skip_text_id in str(order.get('clientOrderId', '')):
                    continue
            if float(order.get('price', 0)) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            oid = order.get('orderId')
            if oid:
                orders_id.append(oid)
        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

    def total_assets(self, skip_token=None):
        skip_token = skip_token or []
        try:
            response = self.session_auth.get_balances({'accountType': 'spot'})
            if not self.is_success(response):
                return 0, 0, {}
            balances = response.get('data') or []
            total_usd = 0.0
            usdt_free = 0.0
            assets = {}
            for b in balances:
                currency = str(b.get('currency', '')).upper()
                if not currency or currency in skip_token:
                    continue
                free = float(b.get('available', 0) or 0)
                frozen = float(b.get('frozen', 0) or 0)
                balance = float(b.get('balance', 0) or 0)
                usd_val = 0.0
                if currency in ('USDT', 'USDC', 'USD'):
                    usd_val = balance
                else:
                    price = self.get_price(currency + 'USDT')
                    if price > 0:
                        usd_val = balance * price
                total_usd += usd_val
                if currency == 'USDT':
                    usdt_free = free
                assets[currency] = [usd_val, free, frozen]
            return total_usd, usdt_free, assets
        except Exception as e:
            return self.log_error(e) or (0, 0, {})


if __name__ == "__main__":
    import env

BlofinSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
