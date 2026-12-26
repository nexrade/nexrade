import inspect
import os
import re
import sys

from pathlib import Path

from nexrade.utils import common
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
import time
from typing import Any, Dict, Tuple
from datetime import datetime, timedelta
import random
from nexrade.api.coinbase import CoinbaseSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '60', '5m': '300', '15m': '900', '30m': '1800',
    '1h': '3600', '2h': '7200', '6h': '21600',
    '1d': '86400',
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
        'INSUFFICIENT_FUNDS': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INVALID_FUNDS': (OPERATION_FAILED, TRADE_ERROR),
        'Order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
            # derived labels (skip on match):
        'authentication_error': (AUTHENTICATION, GENERAL_ERROR),
        'expired_token': (AUTHENTICATION, GENERAL_ERROR),
        'identity_verification_required': (AUTHENTICATION, GENERAL_ERROR),
        'Insufficient balance in source account': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Insufficient funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'INSUFFICIENT_FUND': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Invalid API Key': (AUTHENTICATION, GENERAL_ERROR),
        'Invalid order id': (INVALID_ORDER, TRADE_ERROR),
        'Invalid Passphrase': (AUTHENTICATION, GENERAL_ERROR),
        'invalid signature': (AUTHENTICATION, GENERAL_ERROR),
        'INVALID_ARGUMENT': (INVALID_ORDER, TRADE_ERROR),
        'invalid_authentication_method': (AUTHENTICATION, GENERAL_ERROR),
        'invalid_scope': (AUTHENTICATION, GENERAL_ERROR),
        'invalid_token': (AUTHENTICATION, GENERAL_ERROR),
        'jumio_face_match_verification_required': (AUTHENTICATION, GENERAL_ERROR),
        'jumio_verification_required': (AUTHENTICATION, GENERAL_ERROR),
        'NotFound': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'Order already done': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order with this orderID was not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'PERMISSION_DENIED': (PERMISSION_DENIED, GENERAL_ERROR),
        'personal_details_required': (AUTHENTICATION, GENERAL_ERROR),
        'PREVIEW_INSUFFICIENT_FUND': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'PREVIEW_STOP_PRICE_ABOVE_LAST_TRADE_PRICE': (INVALID_ORDER, TRADE_ERROR),
        'price too precise': (INVALID_ORDER, TRADE_ERROR),
        'price too small': (INVALID_ORDER, TRADE_ERROR),
        'Product not found': (INVALID_ORDER, TRADE_ERROR),
        'revoked_token': (AUTHENTICATION, GENERAL_ERROR),
        'size is too small': (INVALID_ORDER, TRADE_ERROR),
        'Trading pair not available': (PERMISSION_DENIED, GENERAL_ERROR),
        'two_factor_required': (AUTHENTICATION, GENERAL_ERROR),
        'unauthorized': (AUTHENTICATION, GENERAL_ERROR),
        'UNSUPPORTED_ORDER_CONFIGURATION': (INVALID_ORDER, TRADE_ERROR),
        'unverified_email': (AUTHENTICATION, GENERAL_ERROR),
},
}

class CoinbaseSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        
        # Cache delays for different endpoints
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
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = 'coinbase'
        self.testnet = config.get('testnet', False)
        self.redis_index = config.get('redis_index', 0)
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}

        # Initialize API clients
        self.session_unauth = CoinbaseSpotApi(None, None, None, self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = CoinbaseSpotApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies, testnet=self.testnet)

    def reformat_symbol(self, symbol: str) -> str:
        """Convert symbol format BTCUSDT -> BTC-USDT"""
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"-\1", symbol)

    def is_success(self, json: Dict) -> bool:
        """Check if API response indicates success"""
        if isinstance(json, list) and len(json) > 0:
            return True
        if isinstance(json, dict):
            if 'bids' in json and 'asks' in json:
                return len(json['bids']) > 0
            if not ('message' in json or 'error' in json):
                return True
            if 'data' in json:
                return True
        return False

    def get_bid_ask(self, symbol: str, delay: int = 0) -> Tuple[float, float]:
        """Get best bid/ask prices for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_product_order_book(re_symbol, {'level': 1})
            
            if not self.is_success(response):
                raise Exception(response)
                
            # if not response['bids'] or not response['asks']:
            #     return 0, 0
                
            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])
            
            if bid >= ask:
                return 0, 0

            # Save to cache
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            
            return bid, ask
            
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol: str, limit: int = 50, delay: int = 0) -> Dict:
        """Get order book for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_product_order_book(re_symbol, {'level': 2})

            if not self.is_success(response):
                raise Exception(response)

            # Save to cache
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response,
                30
            )

            return response

        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            response = self.session_unauth.get_product_order_book(re_symbol, {'level': 2})

            if not self.is_success(response):
                return self.error_message

            bids = response.get('bids', [])
            asks = response.get('asks', [])

            normalized_bids = [[float(entry[0]), float(entry[1])] for entry in bids[:limit]]
            normalized_asks = [[float(entry[0]), float(entry[1])] for entry in asks[:limit]]

            normalized_bids.sort(key=lambda x: x[0], reverse=True)
            normalized_asks.sort(key=lambda x: x[0])

            return {"bids": normalized_bids, "asks": normalized_asks}

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol: str, is_ask: bool = True, delay: int = 0) -> float:
        """Get price for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_product_order_book(re_symbol, {'level': 1})

            if not self.is_success(response):
                raise Exception(response)

            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])

            if bid >= ask:
                return 0

            # Save to cache
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return ask if is_ask else bid

        except Exception as e:
            return self.log_error(e)
          
    def place_order(self, symbol: str, size: str, price: str, side: str, 
                   order_type: str = 'limit', time_in_force: str = 'GTC',
                   client_oid: str = '') -> Dict:
        """Place a new order"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "product_id": re_symbol,
                "side": side.lower(),
                "type": order_type,
                "time_in_force": time_in_force
            }

            if order_type == 'limit':
                params.update({
                    "size": str(size),
                    "price": str(price)
                })
            else:  # Market order
                if side.lower() == 'buy':
                    params['funds'] = str(price)
                else:
                    params['size'] = str(size)

            if client_oid:
                params['client_oid'] = client_oid

            response = self.session_auth.create_order(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def log(self, message=""):
        """Logging utility function"""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         """Default error handler for API calls"""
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
#             if "INSUFFICIENT_FUNDS" in str(error):
#                 return self.skip_message
#             if "INVALID_FUNDS" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_order':
#             if "Order not found" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             if "Order not found" in str(error):
#                 return self.skip_message
#
#         if self.debug == False:
#             time.sleep(self.error_waiting)
#         return self.error_message
    def get_my_trades(self, symbol: str, limit: int = 100, delay: int = 0) -> Dict:
        """Get list of user's trades"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(), 
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'product_id': re_symbol,
                'limit': limit
            }
            response = self.session_auth.get_fills(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_exchange_rates(self, currency: str, delay: int = 0) -> Dict:

        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function,99)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.EXCHANGE_RATES,
                self._cache_key(),
                currency
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            params = {'currency': currency}
            response = self.session_unauth.get_exchange_rates( params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.EXCHANGE_RATES,
                self._cache_key(),
                currency,
                response,
                300
            )
            return response
            
        except Exception as e:
            return self.log_error(e)


    def get_currencies(self, delay: int = -1) -> Dict:
        """Get currencies with per-network online/offline status (public).

        Response: list of {id, status, supported_networks: [{id, name, status}, ...]}
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 99)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_unauth.get_currencies({})

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "",
                response,
                99999
            )
            return response

        except Exception as e:
            return self.log_error(e)


    def get_market_trades(self, symbol: str, limit: int = 100, delay: int = 0) -> Dict:
        """Get list of market trades"""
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
            re_symbol = self.reformat_symbol(symbol)
            params = {'limit': limit}
            response = self.session_unauth.get_trades(re_symbol, params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Coinbase: {trade_id, side, size, price, time}

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Parse ISO timestamp to milliseconds
                    timestamp = 0
                    if 'time' in trade:
                        from datetime import datetime
                        time_str = trade['time']
                        if isinstance(time_str, str):
                            dt = datetime.fromisoformat(time_str.replace('Z', '+00:00'))
                            timestamp = int(dt.timestamp() * 1000)

                    side = trade.get('side', '').lower()

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('size', 0)),
                        'timestamp': timestamp,
                        'is_buyer_maker': side == 'sell'
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol: str, timeframe: str, start_time: int, end_time: int, limit: int = 300) -> Dict:
        """Get historical candlestick data"""
        try:
            # Coinbase symbols are already dash-separated (BTC-USD) — don't
            # re-reformat or the dash doubles (BTC--USD → 404).
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                'granularity': timeframe,
                # Coinbase expects Unix timestamps (seconds), not ISO-8601
                # strings. Callers pass ms — convert then // 1000.
                'start': self._to_ms(start_time) // 1000,
                'end': self._to_ms(end_time) // 1000
            }
            response = self.session_unauth.get_candles(re_symbol, params)

            if not self.is_success(response):
                raise Exception(response)
            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=300):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {'granularity': native_tf, 'limit': limit}
            if start_ms:
                params['start'] = str(start_ms // 1000)
            if end_ms:
                params['end'] = str(end_ms // 1000)

            response = self.session_unauth.get_candles(re_symbol, params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('candles', []) if isinstance(response, dict) else response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                if isinstance(c, dict):
                    ts = int(c.get('start', 0))
                    o = float(c.get('open', 0))
                    h = float(c.get('high', 0))
                    l = float(c.get('low', 0))
                    cl = float(c.get('close', 0))
                    v = float(c.get('volume', 0))
                else:
                    ts = int(c[0])
                    l = float(c[1])
                    h = float(c[2])
                    o = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, 0.0, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay: int = 0) -> Dict:
        """Get trading pair details"""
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
            response = self.session_unauth.get_products()
            
            if not self.is_success(response):
                raise Exception(response)
                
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
        

            
    def get_precision(self, symbol: str = None, delay: int = 999) -> Dict:
        """Get symbol precision details
        Args:
            symbol (str, optional): Specific symbol to get precision for. Defaults to None (all symbols).
            delay (int, optional): Cache delay in seconds. Defaults to 999.

        Returns:
            Dict: Dictionary of precision configs by symbol
            Example:
            {
                'BTCUSDT': {
                    'mintradeAmount': 1.0,          # Minimum trade amount allowed
                    'mintradingQty': 0.00000001,    # Minimum trading quantity
                    'minStepQty': 0.00000001,       # Minimum quantity increment
                    'minStepPrice': 0.01,           # Minimum price increment
                    'qtyPrecision': 8,              # Decimal places for quantity
                    'pricePrecision': 2             # Decimal places for price
                }
            }
        """
        symbol_details = self.get_symbol_details(delay)

        config = {}

        if self.is_success(symbol_details):
            for info in symbol_details:
                # Skip if required fields missing
                if not all(k in info for k in ['id', 'base_increment', 'quote_increment']):
                    continue

                current_symbol = info['id'].replace("-", "")

                # Get fields with defaults
                min_market_funds = info.get('min_market_funds', '1')
                base_increment = info.get('base_increment', '0.00000001')

                try:
                    config[current_symbol] = {
                        'mintradeAmount': float(min_market_funds),
                        'mintradingQty': float(base_increment),
                        'minStepQty': float(info['base_increment']),
                        'minStepPrice': float(info['quote_increment']),
                        'qtyPrecision': len(str(float(info['base_increment'])).split('.')[-1]),
                        'pricePrecision': len(str(float(info['quote_increment'])).split('.')[-1])
                    }

                    # If specific symbol requested, return early when found
                    if symbol and current_symbol == symbol:
                        return config
                except (ValueError, KeyError):
                    # Skip symbols with invalid numeric values
                    continue

        return config

    def get_tickers(self,product_id, delay: int = 0) -> Dict:

        """Get ticker data for all symbols"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                product_id
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:


            ticker = self.session_unauth.get_product_ticker(product_id)


            if not ticker:
                raise Exception("No valid tickers")

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                product_id,
                ticker,
                30
            )
            return ticker

        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, product_id='BTC-USD', delay: int = 0):
        """
        Return a single 24h ticker for ``product_id`` in the unified schema.

        Coinbase's ``get_tickers`` accepts one ``product_id`` and returns a
        single ticker record (not a list). ``get_tickers_normalize`` follows
        the same per-product signature; default product is ``BTC-USD`` so
        the call works without arguments (the unified schema still wants a
        list back, so we wrap the single record).

        Returns:
            list[dict]: single-element list in the unified schema, or empty
                list on error.
        """
        try:
            ticker = self.get_tickers(product_id, delay)
            # Coinbase uses 'price' for last and 'product_id' for the symbol.
            rec = self.normalize_ticker_record(
                ticker,
                symbol_keys=('product_id', 'symbol'),
                last_keys=('price', 'lastPrice', 'last'),
            )
            return [rec] if rec else []
        except Exception as e:
            return self.log_error(e) or []

    def get_account_wallet(self, delay: int = 0) -> Dict:
        """Get account wallet information"""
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
            response = self.session_auth.get_accounts()
            
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET,
                    self._cache_key(),
self._user_key(''),
                    response,
                    9999
                )
                return response
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token: str, delay: int = 0) -> Tuple[float, float]:
        """Get balance for specific token"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            accounts = self.get_account_wallet()
            
            if not self.is_success(accounts):
                raise Exception(accounts)
                
            for account in accounts:
                if account['currency'] == token:
                    balance = float(account['balance'])
                    available = float(account['available'])
                    result = (balance, available)
                    
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        result,
                        9999
                    )
                    return result
                    
            return 0, 0
            
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol: str, order_id: str, client_oid: str = None) -> Dict:
        """Cancel a single order"""
        try:
            response = self.session_auth.cancel_order(order_id)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol: str, order_ids: list = None, client_oids: list = None) -> Dict:
        """Cancel multiple orders"""
        try:
            if not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.strip():
                raise ValueError('symbol is required')
            # Validate both lists before sending any cancellation.
            orders, clients = [], []
            for values, targets in ((order_ids, orders), (client_oids, clients)):
                if values is None:
                    continue
                if not isinstance(values, (list, tuple)):
                    values = [values]
                for oid in values:
                    if type(oid) is int and oid > 0:
                        oid = str(oid)
                    if (not isinstance(oid, str) or not oid.strip() or oid != oid.strip()
                            or oid in ('.', '..') or any(c in oid for c in '/?#\\')):
                        raise ValueError('invalid cancellation ID')
                    targets.append(oid)
            if any(not re.fullmatch(r'[A-Za-z0-9_-]+', oid) for oid in orders):
                raise ValueError('invalid order ID in URL path')
            if clients:
                return self.unsupported_method('cancel_orders(client_oids)')
            if orders:
                for oid in orders:
                    result = self.cancel_order(symbol, oid)
                    if result in (self.error_message, self.skip_message) or not self.is_success(result):
                        return result
                return result
                return results[-1] if isinstance(results, list) else results

            params = {'product_id': self.reformat_symbol(symbol)}
            response = self.session_auth.cancel_all(params)
            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol: str, order_id: str = None, client_oid: str = None, delay: int = 0) -> Dict:
        """Get information about an order"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0 and order_id:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            if client_oid:
                order_id = f"client:{client_oid}"
                
            response = self.session_auth.get_order(order_id)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol: str = None, delay: int = 0) -> Dict:
        """Get list of open orders"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            # Repeated keys: the legacy API wants status=open&status=pending;
            # a dict with a list value would be stringified as "['open', 'pending']".
            params = [('status', 'open'), ('status', 'pending')]
            if symbol:
                params.append(('product_id', self.reformat_symbol(symbol)))

            response = self.session_auth.get_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol: str, start_time: int, end_time: int, limit: int = 100) -> Dict:
        """Get historical orders"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = [
                ('product_id', re_symbol),
                ('status', 'done'),
                ('start_date', datetime.fromtimestamp(start_time).isoformat()),
                ('end_date', datetime.fromtimestamp(end_time).isoformat()),
                ('limit', limit),
            ]
            response = self.session_auth.get_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol: str, order_list: list, batch_mode: str = 'single') -> Dict:
        """Place multiple orders"""
        try:
            responses = []
            for order in order_list:
                order['product_id'] = self.reformat_symbol(symbol)
                response = self.session_auth.create_order(order)
                if self.is_success(response):
                    responses.append(response)
                else:
                    raise Exception(response)
            return responses
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        # if is_custom:
        #     return f"{name_strategy}{random_suffix}"  
        # _cleaned_symbols = symbol.replace("$", "")
        # return f"{_cleaned_symbols}{random_suffix}"
        if is_custom:
            # Ensure name_strategy only contains valid characters
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]  # Max 32 chars
        
        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]  # Max 32 chars
    
    def open_buy(self, symbol: str, qty: float, price_precision: int, bid_price: float = 0) -> Dict:
        """Place buy order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                time.sleep(0.5)
                continue

            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            time.sleep(1)
            
        return place_order

    def open_sell(self, symbol: str, qty: float, price_precision: int, ask_price: float = 0) -> Dict:
        """Place sell order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                time.sleep(0.5)
                continue

            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            time.sleep(1)
            
        return place_order

    def open_sell_skip_existing(self, symbol: str, qty: float, price_precision: int, ask_price: float = 0, client_oid: str = None, skip_text_id: str = None) -> Dict:
        """Place sell order skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                time.sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                time.sleep(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if order['product_id'] not in [symbol, re_symbol]:
                    continue
                if float(order['price']) == float(ask_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "sell", 0, skip_text_id or "LOCKTR", all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            time.sleep(1)

        return place_order

    def open_buy_skip_existing(self, symbol: str, qty: float, price_precision: int, bid_price: float = 0, client_oid: str = None, skip_text_id: str = None) -> Dict:
        """Place buy order skipping if similar order exists"""
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)

        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                time.sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                time.sleep(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if order['product_id'] not in [symbol, re_symbol]:
                    continue
                if float(order['price']) == float(bid_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "buy", 0, skip_text_id or "LOCKTR", all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            time.sleep(1)

        return place_order

    def cancel_side_orders(self, symbol: str, side: str = "buy", skip_price: float = 0, skip_text_id: str = "LOCKTR", all_orders: Dict = None) -> None:
        """Cancel all orders for a side. ``all_orders=None`` means "fetch the
        open-order list", matching the other spot SDKs."""
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)

        if not self.is_success(all_orders):
            time.sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0
        for order in all_orders:
            if order['product_id'] not in [symbol, re_symbol]:
                continue
            if order['side'].lower() == side.lower():
                if 'client_oid' in order:
                    if symbol.replace("$", "") not in str(order['client_oid']):
                        continue
                    if skip_text_id and skip_text_id in str(order['client_oid']):
                        continue

            if float(order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue

            if order['side'].upper() == side.upper():
                orders_id.append(order['id'])

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                time.sleep(1)

    def total_assets(self, skip_token: list = []) -> Tuple[float, float, Dict]:
        """Get total assets value"""
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        if not self.is_success(balances):
            return total, usdt, assets
            
        tickers = {}
        all_tickers = self.get_tickers()
        if self.is_success(all_tickers):
            for ticker in all_tickers:
                tickers[ticker['product_id'].replace('-', '')] = float(ticker['price'])
                
        for balance in balances:
            currency = balance['currency']
            if currency in skip_token:
                continue
                
            if currency == 'USD':
                balance_val = float(balance['balance'])
                total += balance_val
                usdt = float(balance['available'])
            else:
                symbol = f"{currency}USD"
                amount = tickers.get(symbol, self.get_price(symbol)) * float(balance['balance'])
                assets[currency] = amount
                total += amount
                
        return total, usdt, assets

if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    from utils import indicator,req
    from private import builder
    # from 
    spot_client =CoinbaseSpotSdk({
        'scraping' : builder.create_scraping(False)
    })
    a=spot_client.get_price("ETHUSD")
    print (a)

CoinbaseSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
