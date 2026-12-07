from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import re
import random
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.phemex import PhemexSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 60, '5m': 300, '15m': 900, '30m': 1800,
    '1h': 3600, '4h': 14400,
    '1d': 86400, '1w': 604800, '1M': 2592000, '1S': 7776000,
}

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
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'OM_ORDER_NOT_FOUND': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'TE_NO_ENOUGH_AVAILABLE_BALANCE': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'TE_PLACE_ORDER_INSUFFICIENT': (INSUFFICIENT_FUNDS, TRADE_ERROR),
            # derived labels (skip on match):
        '10002': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '11001': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11002': (INVALID_ORDER, TRADE_ERROR),
        '11003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11004': (INVALID_ORDER, TRADE_ERROR),
        '11005': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11011': (INVALID_ORDER, TRADE_ERROR),
        '11012': (INVALID_ORDER, TRADE_ERROR),
        '11013': (INVALID_ORDER, TRADE_ERROR),
        '11014': (INVALID_ORDER, TRADE_ERROR),
        '11015': (INVALID_ORDER, TRADE_ERROR),
        '11016': (INVALID_ORDER, TRADE_ERROR),
        '11022': (AUTHENTICATION, GENERAL_ERROR),
        '11025': (INVALID_ORDER, TRADE_ERROR),
        '11027': (BAD_SYMBOL, GENERAL_ERROR),
        '11028': (BAD_SYMBOL, GENERAL_ERROR),
        '11031': (INVALID_ORDER, TRADE_ERROR),
        '11032': (INVALID_ORDER, TRADE_ERROR),
        '11034': (INVALID_ORDER, TRADE_ERROR),
        '11035': (INVALID_ORDER, TRADE_ERROR),
        '11036': (INVALID_ORDER, TRADE_ERROR),
        '11037': (INVALID_ORDER, TRADE_ERROR),
        '11038': (INVALID_ORDER, TRADE_ERROR),
        '11039': (INVALID_ORDER, TRADE_ERROR),
        '11040': (INVALID_ORDER, TRADE_ERROR),
        '11041': (INVALID_ORDER, TRADE_ERROR),
        '11042': (INVALID_ORDER, TRADE_ERROR),
        '11043': (INVALID_ORDER, TRADE_ERROR),
        '11044': (INVALID_ORDER, TRADE_ERROR),
        '11045': (INVALID_ORDER, TRADE_ERROR),
        '11046': (INVALID_ORDER, TRADE_ERROR),
        '11047': (INVALID_ORDER, TRADE_ERROR),
        '11048': (INVALID_ORDER, TRADE_ERROR),
        '11049': (INVALID_ORDER, TRADE_ERROR),
        '11050': (INVALID_ORDER, TRADE_ERROR),
        '11051': (INVALID_ORDER, TRADE_ERROR),
        '11052': (INVALID_ORDER, TRADE_ERROR),
        '11053': (INVALID_ORDER, TRADE_ERROR),
        '11054': (INVALID_ORDER, TRADE_ERROR),
        '11055': (INVALID_ORDER, TRADE_ERROR),
        '11056': (INVALID_ORDER, TRADE_ERROR),
        '11057': (INVALID_ORDER, TRADE_ERROR),
        '11058': (INVALID_ORDER, TRADE_ERROR),
        '11059': (INVALID_ORDER, TRADE_ERROR),
        '11060': (INVALID_ORDER, TRADE_ERROR),
        '11062': (INVALID_ORDER, TRADE_ERROR),
        '11063': (INVALID_ORDER, TRADE_ERROR),
        '11064': (INVALID_ORDER, TRADE_ERROR),
        '11065': (INVALID_ORDER, TRADE_ERROR),
        '11066': (INVALID_ORDER, TRADE_ERROR),
        '11067': (INVALID_ORDER, TRADE_ERROR),
        '11068': (INVALID_ORDER, TRADE_ERROR),
        '11070': (BAD_SYMBOL, GENERAL_ERROR),
        '11071': (INVALID_ORDER, TRADE_ERROR),
        '11072': (INVALID_ORDER, TRADE_ERROR),
        '11073': (INVALID_ORDER, TRADE_ERROR),
        '11074': (INVALID_ORDER, TRADE_ERROR),
        '11075': (INVALID_ORDER, TRADE_ERROR),
        '11076': (INVALID_ORDER, TRADE_ERROR),
        '11077': (INVALID_ORDER, TRADE_ERROR),
        '11078': (INVALID_ORDER, TRADE_ERROR),
        '11079': (INVALID_ORDER, TRADE_ERROR),
        '11080': (INVALID_ORDER, TRADE_ERROR),
        '11081': (INVALID_ORDER, TRADE_ERROR),
        '11082': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11083': (INVALID_ORDER, TRADE_ERROR),
        '11084': (INVALID_ORDER, TRADE_ERROR),
        '11086': (INVALID_ORDER, TRADE_ERROR),
        '11087': (INVALID_ORDER, TRADE_ERROR),
        '11088': (INVALID_ORDER, TRADE_ERROR),
        '11089': (INVALID_ORDER, TRADE_ERROR),
        '11090': (INVALID_ORDER, TRADE_ERROR),
        '11091': (INVALID_ORDER, TRADE_ERROR),
        '11092': (INVALID_ORDER, TRADE_ERROR),
        '11093': (INVALID_ORDER, TRADE_ERROR),
        '11094': (INVALID_ORDER, TRADE_ERROR),
        '11095': (INVALID_ORDER, TRADE_ERROR),
        '11096': (INVALID_ORDER, TRADE_ERROR),
        '11097': (INVALID_ORDER, TRADE_ERROR),
        '11098': (INVALID_ORDER, TRADE_ERROR),
        '11100': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11101': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11102': (INVALID_ORDER, TRADE_ERROR),
        '11103': (INVALID_ORDER, TRADE_ERROR),
        '11104': (INVALID_ORDER, TRADE_ERROR),
        '11105': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11106': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '11108': (INVALID_ORDER, TRADE_ERROR),
        '11109': (INVALID_ORDER, TRADE_ERROR),
        '11110': (INVALID_ORDER, TRADE_ERROR),
        '11111': (INVALID_ORDER, TRADE_ERROR),
        '11112': (INVALID_ORDER, TRADE_ERROR),
        '11113': (INVALID_ORDER, TRADE_ERROR),
        '11114': (INVALID_ORDER, TRADE_ERROR),
        '11115': (INVALID_ORDER, TRADE_ERROR),
        '11116': (INVALID_ORDER, TRADE_ERROR),
        '11117': (INVALID_ORDER, TRADE_ERROR),
        '11118': (INVALID_ORDER, TRADE_ERROR),
        '11119': (INVALID_ORDER, TRADE_ERROR),
        '11120': (INVALID_ORDER, TRADE_ERROR),
        '11121': (INVALID_ORDER, TRADE_ERROR),
        '11122': (INVALID_ORDER, TRADE_ERROR),
        '11123': (INVALID_ORDER, TRADE_ERROR),
        '11124': (INVALID_ORDER, TRADE_ERROR),
        '11125': (INVALID_ORDER, TRADE_ERROR),
        '11126': (INVALID_ORDER, TRADE_ERROR),
        '11128': (INVALID_ORDER, TRADE_ERROR),
        '11129': (INVALID_ORDER, TRADE_ERROR),
        '11130': (INVALID_ORDER, TRADE_ERROR),
        '11131': (INVALID_ORDER, TRADE_ERROR),
        '11132': (INVALID_ORDER, TRADE_ERROR),
        '11133': (INVALID_ORDER, TRADE_ERROR),
        '11134': (INVALID_ORDER, TRADE_ERROR),
        '19999': (INVALID_ORDER, TRADE_ERROR),
        '30000': (INVALID_ORDER, TRADE_ERROR),
        '30018': (INVALID_ORDER, TRADE_ERROR),
        '34003': (PERMISSION_DENIED, GENERAL_ERROR),
        '35104': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '39996': (PERMISSION_DENIED, GENERAL_ERROR),
        '39997': (BAD_SYMBOL, GENERAL_ERROR),
        '401': (AUTHENTICATION, GENERAL_ERROR),
        '401 Insufficient privilege': (PERMISSION_DENIED, GENERAL_ERROR),
        '401 Request IP mismatch': (PERMISSION_DENIED, GENERAL_ERROR),
        '412': (INVALID_ORDER, TRADE_ERROR),
        '6001': (INVALID_ORDER, TRADE_ERROR),
        'Api key not found': (AUTHENTICATION, GENERAL_ERROR),
        'API Signature verification failed': (AUTHENTICATION, GENERAL_ERROR),
        'Failed to find api-key': (AUTHENTICATION, GENERAL_ERROR),
        'Missing required parameter': (INVALID_ORDER, TRADE_ERROR),
},
}

class PhemexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.redis_cache = resolve_cache(config)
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
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = PhemexSpotApi("", "", scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = PhemexSpotApi(self.api_key, self.secret, scraping=self.scraping, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        """Check if API response is successful"""
        if 'result' in json and json.get('error') is None:
            return True
        if 'code' in json and json.get('code') == 0:
            return True
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) > 0 and len(json['asks']) > 0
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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order' or func == 'batch_place_orders':
#             err = str(error).lower()
#             if 'insufficient' in err:
#                 return self.skip_message
#             if 'TE_NO_ENOUGH_AVAILABLE_BALANCE' in str(error):
#                 return self.skip_message
#             if 'TE_PLACE_ORDER_INSUFFICIENT' in str(error):
#                 return self.skip_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if 'not found' in err:
#                 return self.skip_message
#             if 'OM_ORDER_NOT_FOUND' in str(error):
#                 return self.skip_message
#             return self.skip_message
#         elif func == 'get_precision':
#             return {}
#         elif func == 'get_symbol_details':
#             return []
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, (self.error_waiting+5)))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Convert symbol format (BTC/USDT -> sBTCUSDT)"""
        return 's' + symbol
  

    def unreformat_symbol(self, symbol):
        """Convert symbol back to standard format (sBTCUSDT -> BTC/USDT)"""
        if symbol.startswith('s'):
            symbol = symbol[1:]
        # Insert slash before common quote currencies
        for quote in ['USDT', 'USDC', 'BTC', 'ETH', 'USD']:
            if symbol.endswith(quote):
                base = symbol[:-len(quote)]
                return f"{base}{quote}"
        return symbol

    def _price_scale(self, symbol):
        """Resolve a symbol's real priceScale (Phemex spot uses heterogeneous
        scales — e.g. several DOGE/SHIB pairs are not 8). Falls back to 8 if
        the product list is unreachable; previously 8 was hardcoded, which
        mis-scaled prices up to 100x for non-8 symbols."""
        if not isinstance(symbol, str) or not symbol:
            return 8
        if symbol.startswith('s'):
            symbol = symbol[1:]
        clean = symbol.replace('/', '')
        cached = getattr(self, '_price_scale_cache', None) or {}
        if clean in cached:
            return cached[clean]
        scale = 8
        try:
            details = self.get_precision(clean)
            if isinstance(details, dict) and clean in details:
                scale = int(float(details[clean].get('priceScale', 8)))
            else:
                products = self.get_symbol_details()
                items = products.get('data', {}).get('products', []) if isinstance(products, dict) else []
                for p in items:
                    if str(p.get('symbol', '')).lstrip('s') == clean:
                        scale = int(p.get('priceScale', 8))
                        break
        except Exception:
            scale = 8
        cached[clean] = scale
        self._price_scale_cache = cached
        return scale

    def scale_price(self, price, price_scale=8):
        """Scale price to Phemex format (priceEp) with proper rounding"""
        price_decimal = Decimal(str(price))
        scale_factor = Decimal(10 ** price_scale)
        scaled_price = price_decimal * scale_factor
        # Round to nearest integer
        return int(scaled_price.quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    def unscale_price(self, price_ep, price_scale=8):
        """Unscale price from Phemex format"""
        return float(price_ep) / (10 ** price_scale)

    def scale_qty(self, qty, qty_scale=8):
        """Scale quantity to Phemex format (qtyEv)"""
        qty_decimal = Decimal(str(qty))
        scale_factor = Decimal(10 ** qty_scale)
        scaled = qty_decimal * scale_factor
        return int(scaled.quantize(Decimal('1'), rounding=ROUND_DOWN))

    def unscale_qty(self, qty_ev, qty_scale=8):
        """Unscale quantity from Phemex format"""
        return float(qty_ev) / (10 ** qty_scale)

    # -------------------------------------------------------------------------
    # Market Data
    # -------------------------------------------------------------------------

    def get_bid_ask(self, symbol, delay=-1):
        """Get best bid and ask prices"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return bid, ask

        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            result = response.get('result', {})
            book = result.get('book', {})
            bids = book.get('bids', [])
            asks = book.get('asks', [])

            if not bids or not asks:
                return 0, 0

            # Get price scale from symbol details
            price_scale = self._price_scale(symbol)
            bid = self.unscale_price(bids[0][0], price_scale)
            ask = self.unscale_price(asks[0][0], price_scale)

            if bid >= ask:
                return 0, 0

            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {'bid': bid, 'ask': ask},
                delay
            )

            return bid, ask

        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        """Get orderbook depth"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

         

            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            book = response.get('result', {}).get('book', {})
            raw_bids = book.get('bids', [])[:limit]
            raw_asks = book.get('asks', [])[:limit]

            price_scale = self._price_scale(symbol)
            bids = sorted([[self.unscale_price(e[0], price_scale), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[self.unscale_price(e[0], price_scale), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids, "asks": asks}

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get current price (ask or bid)"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)

        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            result = response.get('result', {})
            book = result.get('book', {})
            bids = book.get('bids', [])
            asks = book.get('asks', [])

            if not bids or not asks:
                return 0

            # Phemex prices are scaled integers; unscale via the symbol's
            # real priceScale (heterogeneous across pairs).
            price_scale = self._price_scale(symbol)
            bid = self.unscale_price(bids[0][0], price_scale)
            ask = self.unscale_price(asks[0][0], price_scale)

            if bid >= ask:
                return 0

            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {'bid': bid, 'ask': ask},
                30
            )
            return ask if is_ask else bid

        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Get recent market trades"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_trades(params)

            if not self.is_success(response):
                raise Exception(response)

            # result = response.get('result', {})
            # trades = result.get('trades', [])

            # Get scales
            # symbol_info = self._get_symbol_info(symbol)
            # price_scale = symbol_info.get('priceScale', 8) if symbol_info else 8
            # qty_scale = symbol_info.get('qtyScale', 8) if symbol_info else 8

            # Format trades
            # formatted_trades = []
            # for trade in trades[:limit]:
            #     formatted_trades.append({
            #         'price': self.unscale_price(trade[2], price_scale),
            #         'qty': self.unscale_qty(trade[3], qty_scale),
            #         'time': trade[0] // 1000000,  # Convert from nanoseconds to milliseconds
            #         'side': trade[1]
            #     })

            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Unwrap Phemex's `{'error': null, 'result': {'trades': [...]}}` envelope.
            # Phemex returns each trade as a positional list:
            #   [timestamp_ns, side, price_scaled, size_scaled]
            trades = self.unwrap_trades_response(response, candidate_paths=[('result', 'trades')])
            if not isinstance(trades, list):
                return []

            price_scale = self._price_scale(symbol)
            price_factor = 10 ** price_scale

            normalized = []
            for entry in trades:
                try:
                    if isinstance(entry, (list, tuple)) and len(entry) >= 4:
                        # Phemex encodes price and size as scaled integers.
                        # The scale is per-asset and exposed via the
                        # `scale` field on instrument info; for BTCUSDT spot
                        # both price and size are encoded as
                        # ``value * 10**8``.
                        ts_ns, side_str, price_scaled, size_scaled = entry[:4]
                        is_buyer_maker = str(side_str).lower() in ('sell', 's')
                        ts_ms = int(int(ts_ns) // 1_000_000)
                        normalized.append({
                            'price': float(price_scaled) / price_factor,
                            'quantity': float(size_scaled) / 1e8,
                            'timestamp': ts_ms,
                            'is_buyer_maker': is_buyer_maker,
                        })
                    elif isinstance(entry, dict):
                        price = float(entry.get('price', entry.get('p', 0)))
                        quantity = float(entry.get('qty', entry.get('quantity',
                                           entry.get('size', 0))))
                        timestamp = int(entry.get('timestamp', entry.get('time',
                                           entry.get('ts', 0))))
                        is_buyer_maker = self.parse_buyer_maker(entry)
                        normalized.append({
                            'price': price,
                            'quantity': quantity,
                            'timestamp': timestamp,
                            'is_buyer_maker': is_buyer_maker,
                        })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, interval='60', start_time=None, end_time=None, limit=500):
        """Get kline/candlestick data"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'resolution': int(interval),
                'limit' : limit
            }
            if start_time:
                params['from'] = start_time
            if end_time:
                params['to'] = end_time

            response = self.session_unauth.get_klines(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=500):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            params = {
                'symbol': self.reformat_symbol(symbol),
                'resolution': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['from'] = start_ms // 1000
            if end_ms:
                params['to'] = end_ms // 1000

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {}) if isinstance(response, dict) else {}
            rows = data.get('rows', []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            normalized = []
            for c in rows:
                if isinstance(c, dict):
                    ts = int(c.get('timestamp', c.get('ts', 0)))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                    qv = float(c.get('turnover', 0))
                else:
                    ts = int(c[0])
                    o = float(c[3])
                    h = float(c[4])
                    l = float(c[5])
                    cl = float(c[6])
                    v = float(c[7]) if len(c) > 7 else 0.0
                    qv = float(c[8]) if len(c) > 8 else 0.0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # -------------------------------------------------------------------------
    # Account
    # -------------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        """Get account wallet balances"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key('')
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            response = self.session_auth.get_wallets({})

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
self._user_key(''),
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        """Get balance for a specific token"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
f"{self._user_key('')}-{token}"
            )
            if self._is_cache_valid(cache_dict, delay):
                total, available = cache_dict['value']
                return total, available

        try:
            response = self.get_account_wallet(delay)

            if not self.is_success(response):
                raise Exception(response)

            wallets = response.get('data', [])
            for wallet in wallets:
                if wallet.get('currency') == token:
                    # Get value scale
                    currencies = self.get_currencies()
                    currencies = currencies.get('data', {}).get('currencies', [])
                    value_scale = 8
                    for curr in currencies:
                        if curr.get('currency') == token:
                            value_scale = curr.get('valueScale', 8)
                            break

                    balance_ev = wallet.get('balanceEv', 0)
                    locked_ev = wallet.get('lockedTradingBalanceEv', 0) + wallet.get('lockedWithdrawEv', 0)

                    total = self.unscale_qty(balance_ev, value_scale)
                    available = self.unscale_qty(balance_ev - locked_ev, value_scale)

                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
f"{self._user_key('')}-{token}",
                        (total, available),
                        delay
                    )

                    return total, available

            return 0, 0

        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        """Calculate total assets in USDT"""
        total = 0
        usdt = 0
        assets = {}

        try:
            balances = self.get_account_wallet()

            if not self.is_success(balances):
                return total, usdt, assets

            wallets = balances.get('data', [])
            currencies = self.get_currencies()

            for wallet in wallets:
                currency = wallet.get('currency')
                if currency in skip_token:
                    continue

                balance_ev = wallet.get('balanceEv', 0)
                locked_trading = wallet.get('lockedTradingBalanceEv', 0)
                locked_withdraw = wallet.get('lockedWithdrawEv', 0)

                # Get value scale
                value_scale = 8
                for curr in currencies.get('data', {}).get('currencies', []):
                    if curr.get('currency') == currency:
                        value_scale = curr.get('valueScale', 8)
                        break

                amount = self.unscale_qty(balance_ev, value_scale)
                available = self.unscale_qty(balance_ev - locked_trading - locked_withdraw, value_scale)
                locked = self.unscale_qty(locked_trading + locked_withdraw, value_scale)

                if amount > 0:
                    assets[currency] = [amount, available, locked]

                    if currency == 'USDT':
                        usdt = available
                        total += amount
                    else:
                        # Convert to USDT
                        try:
                            symbol = f"{currency}USDT"
                            price = self.get_price(symbol, is_ask=False)
                            if price > 0:
                                total += amount * price
                        except Exception:
                            pass

        except Exception as e:
            self.log(f"Error in total_assets: {e}")

        return total, usdt, assets

    def get_currencies(self, delay=-1):
        """Get all currencies info"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                'all'
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            response = self.session_unauth.get_products({})

            if not self.is_success(response):
                raise Exception(response)

            # currencies = response.get('data', {}).get('currencies', [])

            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                'all',
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    # -------------------------------------------------------------------------
    # Symbol Details
    # -------------------------------------------------------------------------

    def get_symbol_details(self, delay=-1):
        """Get symbol details - returns list of symbol info (same struct as MEXC)"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            response = self.session_unauth.get_products({})

            if not self.is_success(response):
                raise Exception(response)

            # products = response.get('data', {}).get('products', [])
            # spot_products = [p for p in products if p.get('type') == 'Spot']

            # symbol_list = []
            # for product in spot_products:
            #     sym = self.unreformat_symbol(product.get('symbol'))
            #     symbol_info = {
            #         'symbol': sym,
            #         'baseCurrency': product.get('baseCurrency'),
            #         'quoteCurrency': product.get('quoteCurrency'),
            #         'priceScale': product.get('priceScale', 8),
            #         'qtyScale': product.get('baseQtyPrecision', 8),
            #         'minOrderValue': product.get('minOrderValue', 0),
            #         'maxOrderValue': product.get('maxOrderValue', 0),
            #         'status': product.get('status')
            #     }
            #     symbol_list.append(symbol_info)

            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                response,
                9999
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def _get_symbol_info(self, symbol):
        """Get single symbol info from symbol details list (for internal use)"""
        details = self.get_symbol_details()
        if isinstance(details, list):
            return next((x for x in details if x.get('symbol') == symbol), None)
        return None

    def get_tickers(self, delay=-1):
        """Get all tickers"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                'all'
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            response = self.session_unauth.get_all_tickers({})

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                'all',
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Phemex uses ``s``-prefixed symbols (``sBTCUSDT``) which the shared
        helper strips via ``symbol_prefix='s'``.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [
                self.normalize_ticker_record(r, symbol_prefix='s')
                for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Get trading precision for symbol(s) - same struct as MEXC"""
        current_function = inspect.currentframe().f_code.co_name

        def create_symbol_lookup(tickers):
            lookup = {}
            def add_items(items):
                for item in items:
                    sym = item.get('symbol', '')
                    key = self.unreformat_symbol(sym) if sym and str(sym).startswith('s') else sym
                    lookup[key] = item
            if isinstance(tickers, list):
                add_items(tickers)
            elif isinstance(tickers, dict) and 'result' in tickers:
                data = tickers.get('result', [])
                if isinstance(data, list):
                    add_items(data)
            return lookup

        def _to_ev(tick_size: str, tick_size_ev: int) -> int:
            return int(tick_size_ev / float(tick_size.split()[0]))

        def _process_symbol_info(info):
            ticker = symbol_lookup.get(info.get('symbol', ''), {})
            min_qty = 0
            price_scale = int(info.get('priceScale', 8))
            qty_scale = int(info.get('qtyScale', info.get('baseQtyPrecision', 8)))
            min_order_value = self.unscale_price( float(info.get('minOrderValueEv', 0)) , price_scale) 
            to_ev   = _to_ev(info['baseTickSize'],  info['baseTickSizeEv'])
            if ticker:
                try:
                    bid_ep = ticker.get('bidEp', ticker.get('bidPrice', 0))
                    bid_price = self.unscale_price(bid_ep, price_scale) if bid_ep else 0
                    if bid_price and bid_price > 0:
                        min_qty = (min_order_value + 0.1) / bid_price
                        min_qty = common.update_precision(min_qty, qty_scale)
                except (KeyError, ZeroDivisionError, ValueError):
                    min_qty = 0

            if min_qty == 0:
                min_qty = common.format_decimal_price(qty_scale)

            return {
                'mintradeAmount': min_order_value,
                'mintradingQty': float(min_qty),
                'minStepQty': common.format_decimal_price(info['baseQtyPrecision']),
                'minStepPrice': common.format_decimal_price(info['pricePrecision']),
                'qtyPrecision': qty_scale,
                'pricePrecision': info['pricePrecision'],
                'priceScale': float(info['priceScale']),
                'toEv': to_ev,
                'allowTradingAPI': info.get('status', '') in ['Listed', 'Online', 'ONLINE']
            }

        try:
            symbol_details = self.get_symbol_details(delay)
            config = {}
            tickers = self.get_tickers(9999)
            symbol_lookup = {}
            if self.is_success(tickers):
                symbol_lookup = create_symbol_lookup(tickers)

            # if not symbol_details or not isinstance(symbol_details, list):
            #     return config
            products = symbol_details.get('data', {}).get('products', [])
            spot_products = [p for p in products if p.get('type') == 'Spot']
            if symbol is None:
                for info in spot_products:
                    clear_symbol = self.unreformat_symbol(info['symbol'])
                    config[clear_symbol] = _process_symbol_info(info)
            else:
                for info in spot_products:
                    clear_symbol = self.unreformat_symbol(info['symbol'])
                    if clear_symbol == symbol:
                        config[symbol] = _process_symbol_info(info)
                        return config
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.PRECISIONS,
                    self._cache_key(),
                    symbol
                )
                if cache_dict and cache_dict.get('value'):
                    config[symbol] = cache_dict['value']
            return config
        except Exception as e:
            return self.log_error(e)

    # -------------------------------------------------------------------------
    # Trading
    # -------------------------------------------------------------------------

    def place_order(self, symbol, size, price, side, order_type='limit', time_in_force='GoodTillCancel', client_oid=''):
        """Place a new order"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            re_symbol = self.reformat_symbol(symbol)

            # Get symbol info for scaling
            # symbol_info = self._get_symbol_info(self.unreformat_symbol(symbol))
            # price_scale = 8
            # qty_scale = 8
            # size = 1550
            # self.scale_qty(size, qty_scale),
            if symbol not in self.symbol_details:
                self.symbol_details = self.get_precision(symbol)
            baseQtyEv = int(float(size) * self.symbol_details[symbol]['toEv'])     
            # priceEp   = int(price * self.symbol_details[symbol]['quoteTickSizeEv'])
            # baseQty=self.scale_qty(size, qty_scale)
            # baseQty = size* baseQtyEv
            params = { 
                'symbol': re_symbol,
                'side': side.capitalize(),
                'qtyType': 'ByBase',
                'baseQtyEv': baseQtyEv,
                'ordType': order_type.capitalize(),
                'timeInForce': time_in_force
            }
        
            if order_type.lower() == 'limit':
                params['priceEp'] = self.scale_price(price, self.symbol_details[symbol]['priceScale'])

            if client_oid:
                params['clOrdID'] = client_oid
            # print (params)
            response = self.session_auth.place_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id):
        """Cancel an order"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'orderID': order_id
            }

            response = self.session_auth.cancel_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids):
        """Cancel multiple orders"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            results = []
            for order_id in order_ids:
                result = self.cancel_order(symbol, order_id)
                results.append(result)
                sleep(0.1)

            return results

        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None):
        """Get order details"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            params = {'symbol': self.reformat_symbol(symbol)}

            if order_id:
                params['orderID'] = order_id
            elif client_oid:
                params['clOrdID'] = client_oid
            else:
                raise Exception("Either order_id or client_oid is required")

            response = self.session_auth.get_order(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        """Get all open orders"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        cache_key = self._user_key(symbol or 'all')

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']

        try:
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)

            response = self.session_auth.get_open_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                cache_key,
                response,
                delay
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, start_time=None, end_time=None, limit=100):
        """Get order history"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            params = {'symbol': self.reformat_symbol(symbol)}

            if start_time:
                params['start'] = int(start_time)
            if end_time:
                params['end'] = int(end_time)
            if limit:
                params['limit'] = limit

            response = self.session_auth.get_order_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol, start_time=None, end_time=None, limit=100):
        """Get trade history"""
        current_function = inspect.currentframe().f_code.co_name

        try:
            params = {'symbol': self.reformat_symbol(symbol)}

            if start_time:
                params['start'] = int(start_time)
            if end_time:
                params['end'] = int(end_time)
            if limit:
                params['limit'] = limit

            response = self.session_auth.get_trade_history(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            return self.log_error(e)

    # -------------------------------------------------------------------------
    # Helper Methods
    # -------------------------------------------------------------------------

    def create_client_oid(self, symbol, is_custom=False, name_strategy="PHEX"):
        """Create a client order ID"""
        if is_custom:
            return f"{name_strategy}{common.random_digits(10)}"
        return f"{symbol.replace('/', '')}{common.random_digits(10)}"

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        """Open a buy order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, 'buy', order_type='limit', time_in_force='PostOnly', client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        """Open a sell order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, 'sell', order_type='limit', time_in_force='PostOnly', client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        """Open a sell order, skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue

            ask_price = common.update_precision(float(ask_price), price_precision)

            response = self.get_open_orders(symbol)
            if not self.is_success(response):
                sleep(0.5)
                continue

            all_orders = response.get('data', {})
            count_same_price = 0

            for order in all_orders:
                order_symbol = order.get('symbol', '')
                if order_symbol not in [symbol, re_symbol]:
                    continue
                
                # Get price scale
                price_scale = self._price_scale(symbol)
                order_price = self.unscale_price(order.get('priceEp', 0), price_scale)
                
                if float(order_price) == float(ask_price):
                    count_same_price = count_same_price + 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "sell", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, 'sell', order_type='limit', time_in_force='PostOnly', client_oid=client_oid)
            sleep(1)

        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        """Open a buy order, skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue

            bid_price = common.update_precision(float(bid_price), price_precision)
            self.log(f'update price {bid_price}')
            response = self.get_open_orders(symbol)
            if not self.is_success(response):
                sleep(0.5)
                continue

            all_orders = response.get('data', {})
            count_same_price = 0

            for order in all_orders:
                order_symbol = order.get('symbol', '')
                if order_symbol not in [symbol, re_symbol]:
                    continue
                
                # Get price scale
                price_scale = self._price_scale(symbol)
                order_price = self.unscale_price(order.get('priceEp', 0), price_scale)
                
                if float(order_price) == float(bid_price):
                    count_same_price = count_same_price + 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "buy", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, 'buy', order_type='limit', time_in_force='PostOnly', client_oid=client_oid)
            sleep(1)

        return place_order

    def cancel_side_orders(self, symbol, side="buy", skip_price=0, skip_text_id=None, all_orders={}):
        """Cancel orders for a specific side"""
        if all_orders == {}:
            response = self.get_open_orders(symbol)
            if self.is_success(response):
                all_orders = response.get('data', {})
            else:
                all_orders = []

        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        # Get price scale
        price_scale = self._price_scale(symbol)
        for order in all_orders:
            order_symbol = order.get('symbol', '')
            if order_symbol not in [symbol, re_symbol]:
                continue
            if order.get('side', '').lower() != side.lower():
                continue
            if skip_text_id != None:
                if skip_text_id in str(order.get('clOrdID', '')):
                    continue
            
            order_price = self.unscale_price(order.get('priceEp', 0), price_scale)
            if float(order_price) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue
            orders_id.append(order.get('orderID'))

        if orders_id != []:
            for id in orders_id:
                self.cancel_order(symbol, id)
                sleep(0.5)
if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    
    import json
    import orjson
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['PHEMEX_MAIN']
    spot_client =PhemexSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
    })
    # print (spot_client.total_assets())
    print (spot_client.get_price("RNBWUSDT",True))
    print (spot_client.get_price("RNBWUSDT",False))
    # print(spot_client.get_open_orders())
    # print (spot_client.get_price('OPULUSDT'))
    # print (spot_client.get_bid_ask('ETHUSDT'))
    # print (spot_client.get_balance("USDT"))

    # print (spot_client.get_symbol_details())
    # print (spot_client.get_precision('ARIAIPUSDT'))
    # print (spot_client.get_open_orders('ETHUSDT'))

PhemexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
