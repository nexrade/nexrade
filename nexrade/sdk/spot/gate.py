import inspect
import json
import orjson
import os
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
from time import sleep
from typing import Any, Dict
from nexrade.utils import common
from nexrade.sdk.errors import (
    INSUFFICIENT_FUNDS, INVALID_ORDER, INVALID_COST, INVALID_SIZE, INVALID_PRICE,
    RATE_LIMIT_EXCEEDED, AUTHENTICATION, BAD_SYMBOL, ORDER_NOT_FOUND, ORDER_CLOSED,
    PERMISSION_DENIED, NOT_SUPPORTED, OPERATION_FAILED,
    TRADE_ERROR, CANCEL_ERROR, GENERAL_ERROR,
)
from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.gate import GateSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.queue.gate import GateSpotQueueMixin, Q_OP_PLACE, Q_OP_CANCEL
EXCHANGE=os.path.splitext(os.path.basename(__file__))[0]


_TIMEFRAME_MAP = {
    '10s': '10s', '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '8h': '8h',
    '1d': '1d', '7d': '7d', '1w': '7d', '1M': '30d',
}


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Single source of truth for venue metadata + error policy.
#   type          : CEX | DEX
#   market_type   : SPOT | FUTURE | DELIVERY | DATA
#   supports_hedge / supports_testnet : capability flags
#   timeframes    : unified interval → venue-native interval
#   sentinels     : per-func data sentinel returned when the func's data path
#                   fails (never skip_message on a data func). The caller
#                   checks `_error_sentinel(func)` before classifying.
#   exceptions    : error key → (PRECISE_CLASS, COARSE_TYPE[, ...]).
#                   Matched → skip_message ; unmatched → sleep + retry.
#                   Numeric keys match token-anchored, text keys as
#                   case-insensitive substrings. One dict = whole policy.
EXCHANGE_INFO = {
    'exchange': 'gate',
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Sorted by first-registered match; dict order is match order.
    'exceptions': {
        # Balance / margin
        'balance_not_enough':           (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'trade_restricted':             (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'margin_balance_not_enough':    (INSUFFICIENT_FUNDS, TRADE_ERROR),
        # Params / sizing
        'invalid_param_value':          (INVALID_ORDER, TRADE_ERROR),
        'your order size':              (INVALID_ORDER, TRADE_ERROR),
        'the minimum is 1 usdt':        (INVALID_COST, TRADE_ERROR),
        'amount_too_little':            (INVALID_COST, TRADE_ERROR),
        'amount_too_much':              (INVALID_COST, TRADE_ERROR),
        'quantity_not_enough':          (INVALID_SIZE, TRADE_ERROR),
        'invalid_precision':            (INVALID_ORDER, TRADE_ERROR),
        'repeated_creation':            (INVALID_ORDER, TRADE_ERROR),
        'too_many_orders':              (INVALID_ORDER, TRADE_ERROR),
        'mixed_account_type':           (INVALID_ORDER, TRADE_ERROR),
        'price_threshold_exceeded':     (INVALID_PRICE, TRADE_ERROR),
        # Symbols
        'invalid_currency':             (BAD_SYMBOL, GENERAL_ERROR),
        'invalid_currency_pair':        (BAD_SYMBOL, GENERAL_ERROR),
        # Rate-limit / auth are global blocks
        'too_many_requests':            (RATE_LIMIT_EXCEEDED, GENERAL_ERROR),
        "'_http_status': 401":          (AUTHENTICATION, GENERAL_ERROR),
        'unauthorized':                 (AUTHENTICATION, GENERAL_ERROR),
        'authentication_failed':        (AUTHENTICATION, GENERAL_ERROR),
        'invalid_credentials':          (AUTHENTICATION, GENERAL_ERROR),
        'invalid_key':                  (AUTHENTICATION, GENERAL_ERROR),
        'invalid_signature':            (AUTHENTICATION, GENERAL_ERROR),
        'request_expired':              (AUTHENTICATION, GENERAL_ERROR),
        'ip_forbidden':                 (AUTHENTICATION, GENERAL_ERROR),
        'read_only':                    (PERMISSION_DENIED, GENERAL_ERROR),
        'forbidden':                    (PERMISSION_DENIED, GENERAL_ERROR),
        'account_locked':               (AUTHENTICATION, GENERAL_ERROR),
        'sub_account_locked':           (AUTHENTICATION, GENERAL_ERROR),
        # Order lifecycle
        'order_not_found':              (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order not found':              (ORDER_NOT_FOUND, CANCEL_ERROR),
        'client_id_not_found':          (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order_closed':                 (ORDER_CLOSED, CANCEL_ERROR),
        'order_cancelled':              (ORDER_CLOSED, CANCEL_ERROR),
        "already been cancelled":       (ORDER_CLOSED, CANCEL_ERROR),
    },
    # ORDER_POC_IMMEDIATE / POC_FILL_IMMEDIATELY / TOO_FAST / TOO_BUSY / SERVER_ERROR / INTERNAL
    # deliberately omitted -> retry (post-only immediate re-price / transient availability).
}



class GateSpotSdk(GateSpotQueueMixin, Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug',False)
        self.timeout= config.get('timeout', 15)
        self.logger= config.get('logger')
        self.proxies= config.get('proxies',{})
        self.scraping = config.get('scraping',requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
        self.redis_cache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting',self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error',None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self.testnet = config.get('testnet', False)
        # Transport for order mutations only:
        #   'queue'  — place / batch / cancel push to a Redis list;
        #                       call process_queue() to batch-execute them.
        #   'rest'(default)— send directly via the API-key-signed client.
        #   'agent'           — Gate agent interface (nexrade/api/gate/v4/agent.py).
        # Market-data reads always stay on the REST client.
        self.order_transport = (config.get('order_transport', 'rest') or 'rest').strip().lower()
        # Queue-transport tuning (only used when order_transport='queue'):
        #   queue_expire       — TTL (seconds) on the Redis order-queue key
        #                        refreshed on every enqueue.  Default 60.
        #   enable_deduplication — collapse duplicate place/cancel items
        #                        when draining.  Default True.
        self.queue_expire = int(config.get('queue_expire', 60))
        self.enable_deduplication = bool(config.get('enable_deduplication', True))
        self.queue_max_buy_per_symbol = int(config.get('queue_max_buy_per_symbol', 6))
        self.agent_token = config.get('agent_token')
        self._delays = {
            'get_bid_ask' : 10,
            'get_orderbook' : 1,
            'get_price': 1,
            'get_market_trades' : 10,
            'get_my_trades' : 10,
            'get_symbol_details' : 10,
            'get_tickers' : 10,
            'get_precision' : 10000,
            'get_account_wallet' : 100,
            'get_balance': 100,
            'get_all_orders': 100,
            'get_open_orders': 10,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = GateSpotApi("","",self.timeout,scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = GateSpotApi(self.api_key,self.secret,self.timeout,proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        self.session_agent = None
        if self.order_transport == 'agent':
            from nexrade.api.gate.v4.agent import GateAgentApi
            self.session_agent = GateAgentApi(
                oauth_token=self.agent_token,
                timeout=self.timeout,
                proxies=self.proxies,
                save_header=self.save_header,
                testnet=self.testnet,
            )
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self,json):
        if json is None:
            return False
        if type(json)==list:
            return True
        if 'id' in json and 'text' in json:
            return True
        if 'batch_order_results' in json:
            return True
        if 'batch_cancel_results' in json:
            return True
        if 'bids' in json and 'asks' in json:
            if len(json['bids']) > 0:
                return True
        if 'tx_id' in json:
            return True
        return False
    
    def log(self, message=""):
        """Short function for logging or printing messages."""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _order_session(self):
        """Transport used for order mutations (place / cancel / batch).

        Defaults to the API-key-signed REST client. Set ``order_transport='agent'``
        in config to route order flow through the Gate agent interface instead.
        Market-data reads always stay on the REST client.
        """
        if self.order_transport == 'agent' and self.session_agent is not None:
            return self.session_agent
        return self.session_auth

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#         if func=='get_price':
#             return 0
#         elif func=='get_bid_ask':
#             return 0,0
#         elif func=='place_order' or func =='batch_place_orders':
#             if "BALANCE_NOT_ENOUGH" in str(error):
#                 return self.skip_message
#             if "INVALID_PARAM_VALUE" in str(error):
#                 return self.skip_message
#             if "The minimum is 1 USDT" in str(error):
#                 return self.skip_message
#             if 'TOO_MANY_REQUESTS'  in str(error):
#                 return self.skip_message
#             if "'_http_status': 401" in str(error):
#                 return self.skip_message
#         elif func=='get_my_trades':
#             None
#         elif func=='get_market_trades':
#             None
#         elif func=='get_klines':
#             if "INVALID_CURRENCY" in str(error):
#                 return self.skip_message
#         elif func=='get_symbol_details':
#             None
#         elif func=='get_tickers':
#             None
#         elif func=='get_account_wallet':
#             None
#         elif func=='get_balance':
#             return 0,0
#
#         elif func=='cancel_order':
#             if "Order not found" in str(error):
#                 return self.skip_message
#             if "'_http_status': 401" in str(error):
#                 return self.skip_message
#         elif func=='cancel_orders':
#             if "Cancellation failed as the order is already been cancelled" in str(error):
#                 return self.skip_message
#             if "Order not found" in str(error):
#                 return self.skip_message
#             if "'_http_status': 401" in str(error):
#                 return self.skip_message
#         elif func=='get_order':
#             None
#         elif func=='get_open_orders':
#             None
#         elif func=='get_history_orders':
#             None
#
#
#         # Error internet should sleep 
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message

    def reformat_symbol(self,symbol):
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

    def get_bid_ask(self,symbol,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cache_dict=self.redis_cache.get_data(self.redis_cache.BEST_PRICE,self._cache_key(),symbol)
            if self._is_cache_valid(cache_dict, delay):
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '' or float(bid) >= float(ask):
                        return 0, 0
                    return bid,ask
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'currency_pair': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            if response['asks'] == [] or response['bids'] == []:
                return 0, 0
                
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

    def get_orderbook(self, symbol, limit=150, delay=-1):
        """
        Get orderbook data for a symbol with caching support.
        
        Args:
            symbol (str): Trading pair symbol
            limit (int): Depth of orderbook, default 150
            delay (int): Cache duration in seconds, default 0
        
        Returns:
            dict: Orderbook data or error response
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        # Check cache if delay is specified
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
            params = {
                'currency_pair': re_symbol,
                'limit': limit
            }
            
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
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
            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {'currency_pair': re_symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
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

                # Validate cached values
                if bid == '' or ask == '':
                    return 0
                if float(bid) >= float(ask):
                    return 0
                    
                return float(ask) if is_ask else float(bid)
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'currency_pair': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            if response['asks'] == [] or response['bids'] == []:
                return 0
                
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
    
    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        """
        Place a new order.

        Args:
            symbol (str): Trading pair symbol
            size (float/str): Order quantity
            price (float/str): Order price
            side (str): Order side - buy or sell
            order_type (str): Order type - default 'limit'
            force (str): Time in force - default 'gtc'
            client_oid (str): Client order ID - default empty
            account (str): Account type - default 'spot'

        Returns:
            dict: Order response or error response
        """
        current_function = inspect.currentframe().f_code.co_name

        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "currency_pair": re_symbol,
                "amount": common.float_to_str(size),
                "price": common.float_to_str(price),
                "side": side.lower(),
                "type": order_type,
                "time_in_force": force,
                "text": client_oid,
                "account": account
            }

            if self._queue_available():
                return self._enqueue_item(Q_OP_PLACE, params)

            response = self._order_session().create_order(params)

            if self.is_success(response):
                return response
            raise Exception(response)

        except Exception as e:
            return self.log_error(e)
    
    def get_my_trades(self, symbol,start_time,end_time,page =1, limit=1000, delay=-1):
        """
        Get market trades with caching support.
        
        Args:
            symbol (str): Trading pair symbol
            limit (int): Number of trades to return, default 1000
            delay (int): Cache duration in seconds, default 0
        
        Returns:
            dict: Market trades data or error response
        """
        current_function = inspect.currentframe().f_code.co_name
        try:
            
            params = {
                'limit': limit,
                'page': page
            }
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['currency_pair'] = re_symbol
            if start_time and end_time:
                params['from'] = start_time
                params['to'] = end_time
            response = self.session_auth.get_trade_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        """
        Get market trades with caching support.
        
        Args:
            symbol (str): Trading pair symbol
            limit (int): Number of trades to return, default 1000
            delay (int): Cache duration in seconds, default 0
        
        Returns:
            dict: Market trades data or error response
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        # Check cache if delay is specified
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
            params = {
                'currency_pair': re_symbol,
                'limit': limit
            }
            
            response = self.session_unauth.get_trades(params)
            
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,  # Fixed: Added missing symbol parameter
                response,
                30
            )
            return response
            
            
            
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Gate.io uses: price, amount, create_time_ms, side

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
                    # Gate.io timestamp might be in seconds or milliseconds
                    timestamp = float(trade.get('create_time_ms', trade.get('create_time', 0)))
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp = timestamp * 1000

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('amount', 0)),
                        'timestamp': int(timestamp),
                        'is_buyer_maker': trade.get('side', '').lower() == 'sell'
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """
        Get candlestick/kline data for a symbol.
        
        Args:
            symbol (str): Trading pair symbol
            timeframe (str): Candlestick interval
            start_time (int/float): Start timestamp
            end_time (int/float): End timestamp 
            limit (int): Number of records to return, default 200
        
        Returns:
            dict/None: Candlestick data if successful, None if error
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "currency_pair": re_symbol,
                "interval": timeframe,
                "from": int(start_time),
                "to": int(end_time),
                "limit": str(limit)  # Consider whether this really needs to be string
            }
            
            response = self.session_unauth.get_candlesticks(params)

            if not self.is_success(response):
                raise Exception(response)

            return response

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol) if '_' not in symbol else symbol
            params = {
                "currency_pair": re_symbol,
                "interval": native_tf,
                "limit": str(limit),
            }
            if start_ms:
                params["from"] = start_ms // 1000
            if end_ms:
                params["to"] = end_ms // 1000

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            normalized = []
            for c in response:
                ts = int(float(c[0]))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[5]),
                    float(c[3]),
                    float(c[4]),
                    float(c[2]),
                    float(c[6]) if len(c) > 6 else float(c[1]),
                    float(c[1]),
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        """
        Get currency pairs details with caching support.
        
        Args:
            delay (int): Cache duration in seconds, default 0
        
        Returns:
            dict: Symbol details data or error response
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        # Check cache if delay is specified
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            response = self.session_auth.get_currency_pairs({})
            if not self.is_success(response):
                raise Exception(response)
      
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                response,
                9999  # Consider making this a constant like LONG_CACHE_DURATION
            )
            return response
                
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """
        Get all tickers information with caching support.
        
        Args:
            delay (int): Cache duration in seconds, default 0
        
        Returns:
            dict: Tickers data or error response
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        # Check cache if delay is specified
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            response = self.session_unauth.get_tickers({})

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "",
                response,
                9999  # Consider making this a constant like LONG_CACHE_DURATION
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Gate uses ``currency_pair`` (e.g. ``BTC_USDT``) which is normalized
        to ``BTCUSDT`` by the shared helper.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [
                self.normalize_ticker_record(
                    r,
                    # Gate spot fields: high_24h / low_24h / base_volume /
                    # quote_volume / change_percentage (already a percent).
                    high_keys=('highPrice', 'high_24h', 'high', 'h'),
                    low_keys=('lowPrice', 'low_24h', 'low', 'l'),
                    vol_keys=('volume', 'base_volume', 'base_volume_24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'quote_volume', 'qv'),
                    change_pct_keys=('change_percentage', 'priceChangePercent'),
                    ts_keys=('timestamp', 'ts', 't'),
                ) for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self,symbol=None,delay=999):
        def _process_symbol_info(info):
            return {
                    'mintradeAmount':float(info['min_quote_amount']),
                    "mintradingQty": float(info['min_base_amount']),
                    'minStepQty':float(info['min_base_amount']),
                    'minStepPrice':common.format_decimal_price(int(info['precision'])),
                    'qtyPrecision':int(info['amount_precision']),
                    'pricePrecision':int(info['precision']),
            }
        symbol_details=self.get_symbol_details(delay)
        config={}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details:
                    config[info['id'].replace("_","")] = _process_symbol_info(info) 
            else:
                for info in symbol_details:
                    clear_symbol=info['id'].replace("_","")
                    if clear_symbol == symbol:
                        config[symbol] =_process_symbol_info(info)
                        return config
        return config
    
    def get_account_wallet(self,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.WALLET,self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return (cacheDict['value'])
        try:
            params = {}
            response=self.session_auth.get_account_info(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.WALLET,self._cache_key(),self._user_key(''),response,9999)
            return response
            
        except Exception as e:
            return self.log_error(e)
    

    def get_balance(self,token,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay >0 :
            # FIX: Use _user_key() to scope cache per account
            cacheDict=self.redis_cache.get_data(self.redis_cache.BALANCE,self._cache_key(),self._user_key(token))
            if self._is_cache_valid(cacheDict, delay):
                return float(cacheDict['value']['balance']),float(cacheDict['value']['available'])
        try:
            response=self.get_account_wallet(delay)
            if self.is_success(response):
                for item in response:
                    if item['currency'] ==token:
                        total = float(item['available'])+float(item['locked'])
                        available = float(item['available'])
                        result = {'balance': total, 'available': available}
                        # FIX: Use _user_key() to scope cache per account
                        self.redis_cache.save_data(self.redis_cache.BALANCE,self._cache_key(),self._user_key(token),result,9999)
                        return total,available
                return 0,0
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self,symbol,orderId,clientOid=None):
        try:
            re_symbol=self.reformat_symbol(symbol)
            params = {
                "currency_pair": re_symbol,
                "order_id": orderId
            }
            if clientOid!=None:
                print ("clientOid not support cancel")
            if self._queue_available():
                # Gate's single-cancel API takes the order id on the URL path,
                # so the batch cancel payload only needs id + currency_pair.
                batch_params = {
                    "id": str(orderId),
                    "currency_pair": re_symbol,
                }
                return self._enqueue_item(Q_OP_CANCEL, batch_params)
            placeOrder=self._order_session().cancel_order(params)

            if not self.is_success(placeOrder):
                raise Exception(placeOrder)
            return placeOrder

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self,symbol,orderId=[]):
        try:
            if len(orderId)>0:
                orderIdList = [{"id": str(id),"currency_pair":self.reformat_symbol(symbol)} for id in orderId]
            else:
                raise Exception("Null Id and Oid")
            if self._queue_available():
                results = [
                    self._enqueue_item(Q_OP_CANCEL, item) for item in orderIdList
                ]
                return {"queued": True, "results": results}
            response=self._order_session().cancel_orders(orderIdList)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self,symbol,orderId=None,clientOid=None,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            if orderId != None:
                cacheDict=self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId or clientOid) )
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            re_symbol=self.reformat_symbol(symbol)
            params = {
                "currency_pair":re_symbol,
                "order_id":orderId
            }
            response=self.session_auth.get_order(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId or clientOid),response,9999)
            return response
        except Exception as e:
            return self.log_error(e)
    
    def get_open_orders(self,symbol=None,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cache_dict=self.redis_cache.get_data(self.redis_cache.OPEN_ORDER,self._cache_key(),self._user_key(symbol or "all"))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
                
        try:
            params = {
                "status":'open'
            }
            if symbol:
                params['currency_pair'] = self.reformat_symbol(symbol)   
            response=self.session_auth.get_order_history(params)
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
    
    def get_all_orders(self,page=1,limit=100,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key(page or "all"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
    
            params = {
                'limit': limit,
                'page': page,
            }
            response=self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key(page or "all"),response,9999)
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    

    def get_history_orders(self,symbol,startTime,endTime,limit=100):
        try:
            re_symbol=self.reformat_symbol(symbol)
            params = {
                "currency_pair":re_symbol,
                "status":'finished',
                "from":startTime,
                "to":endTime,
            }
            response=self.session_auth.get_order_history(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def batch_place_orders(self,symbol,orderList):
        try:
            if self._queue_available():
                results = [
                    self._enqueue_item(Q_OP_PLACE, order) for order in orderList
                ]
                return {"queued": True, "results": results}
            response=self._order_session().batch_order(orderList)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return "t-"+name_strategy+str(common.random_digits(10))
        cleaned_symbol =common.convert_to_base64_short(symbol.replace("$",""))
        # return "t-"+clean_symbol+str(common.random_digits(10))
        return "t-"+f"{cleaned_symbol}{random_suffix}"[:28]  # Max 32 chars

    def open_buy(self,symbol,qty,price_precision,bid_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if bid_price==0:
                bid_price=self.get_price(symbol,False)
            if bid_price ==0:
                sleep(0.5)
                continue
            bid_price=common.update_precision(float(bid_price),price_precision)
            clientOid=self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,bid_price,"BUY",client_oid=clientOid)
            sleep(1)
        return placeOrder
    
    def open_sell(self,symbol,qty,price_precision,ask_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if ask_price==0:
                ask_price=self.get_price(symbol,True)
            if ask_price==0:
                sleep(0.5)
                continue
            ask_price=common.update_precision(float(ask_price),price_precision)
            clientOid=self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,ask_price,"SELL",client_oid=clientOid)
            sleep(1)
        return placeOrder
    
    def open_sell_skip_existing(self,symbol,qty,price_precision,ask_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol=self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
            if ask_price==0:
                ask_price=self.get_price(symbol,True)
            if float(ask_price)==0:
                sleep(1)
                continue
            ask_price=common.update_precision(float(ask_price),price_precision)
            all_order = self.get_all_orders()
            if not self.is_success(all_order):
                sleep(0.5)
                continue
            countSamePrice=0
            filter_symbol=[order for order in all_order if order['currency_pair'] == self.reformat_symbol(symbol)]
            if len(filter_symbol)>0:
                all_order = filter_symbol[0]['orders']
            else:
                all_order=[]
            for singleOrder in all_order:
                if singleOrder['currency_pair']  not in [symbol,re_symbol]:
                    continue
                if float(singleOrder['price'])==float(ask_price):
                    countSamePrice=countSamePrice+1
            if countSamePrice ==1:
                return self.skip_message
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_order)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,ask_price,"SELL",client_oid=client_oid)
            sleep(1)
        return placeOrder
    
    def open_buy_skip_existing(self,symbol,qty,price_precision,bid_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol=self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
            if bid_price==0:
                bid_price=self.get_price(symbol,False)
            if float(bid_price) ==0:
                sleep(0.5)
                continue
            bid_price=common.update_precision(float(bid_price),price_precision)
            all_order = self.get_all_orders()
            if not self.is_success(all_order):
                sleep(0.5)
                continue
            countSamePrice=0
            filter_symbol=[order for order in all_order if order['currency_pair'] == self.reformat_symbol(symbol)]
            if len(filter_symbol)>0:
                all_order = filter_symbol[0]['orders']
            else:
                all_order=[]
            for singleOrder in all_order:
                if singleOrder['currency_pair']  not in [symbol,re_symbol]:
                    continue
                if float(singleOrder['price'])==float(bid_price):
                    countSamePrice=countSamePrice+1
            if countSamePrice ==1:
                return self.skip_message
            
            self.cancel_side_orders(symbol,"BUY",0,skip_text_id,all_order)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,bid_price,"BUY",client_oid=client_oid)
            sleep(1)
        return placeOrder
    
    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        
        if all_orders=={}:
            all_orders = self.get_all_orders()
            if self.is_success(all_orders):
                filter_symbol=[order for order in all_orders if order['currency_pair'] == self.reformat_symbol(symbol)]
                if len(filter_symbol)>0:
                    all_orders = filter_symbol[0]['orders']
                else:
                    all_orders=[]
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        re_symbol=self.reformat_symbol(symbol)
        orders_id = []
        countSamePrice=0
        for singleOrder in all_orders:
            if singleOrder['currency_pair'] not in [symbol,re_symbol]:
                continue
            if singleOrder['side'].lower() !=side.lower():
                continue
            if  skip_text_id !=  None:
                if  skip_text_id in str(singleOrder['text']):
                    continue
            if float(singleOrder['price'])==skip_price and countSamePrice==0:
                countSamePrice=countSamePrice+1
                continue
            orders_id.append(singleOrder['id'])
        if orders_id!=[]:
            cancelStatus= self.error_message
            while cancelStatus == self.error_message:
                cancelStatus=self.cancel_orders(symbol,orders_id[:5])
                sleep(1)
    
    def total_assets(self,skip_token=[]):
        total=0
        usdt=0
        assets={}
        balances= self.get_account_wallet() 
        ticker = self.get_tickers()
        prices ={}
        if not self.is_success(ticker) or not self.is_success(balances) :
            return total, usdt, assets
        

        for item in ticker:
            symbol = item['currency_pair'].replace("_","")
            prices[symbol]=float(item['last'])

        for item in balances:
            currency = item['currency']
            if item['currency'] in skip_token:
                continue

            locked=float(item['locked'])
            free=float(item['available'])
            balance=locked+free
            if balance ==0:
                continue

            if currency =='USDT':
                total+=balance
                usdt=free
            else:
                symbol = f"{currency}USDT"
                price=prices.get(symbol,0)
                amount = price * balance
                assets[currency] = [amount,free,locked]
                total += amount
        return total,usdt,assets
    
    def get_subaccounts(self):
        try:
          
            response=self.session_auth.get_subaccounts()
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
        
    def transfer_subaccount(self,currency,sub_account_id,direction,amount):
        try:
            params={
                'currency': currency,
                'sub_account': sub_account_id,
                'direction': direction,
                'amount': common.float_to_str(amount)
            }
            response=self.session_auth.transfer_subaccount(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
        
     
    def get_currencies(self,delay=-1):
        """Get ticker information for all symbols"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_auth.get_currencies({})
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

    
        
    
if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    
    
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['GATE_MAIN']
    # print (spot_client.get_precision("BTCUSDT"))
    spot_client =GateSpotSdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'save_header': True
    })
    account_api_2 = orjson.loads(os.environ['BOT_ACCOUNT'])['GATE_SUB1']
    # print (spot_client.get_precision("BTCUSDT"))
    spot_client_2 =GateSpotSdk({
        'api_key':  account_api_2['API_KEY'],
        'secret': account_api_2['API_SECRET'],
        'save_header': True
    })
    # account= 'GATE_SUB1'
    print(spot_client.total_assets())

    raise

    # a=spot_client.get_subaccounts()
    # for sub_account in a:
    #     if sub_account['remark'].lower()  in account.lower() :
    #         rs=spot_client.transfer_subaccount('USDT',sub_account['user_id'],'to',1)
    #         print (rs)

    # print (spot_client.session_auth.get_rate_limit())
    # import requests
    # a=requests.get('https://api.ipify.org?format=json')
    # print (a.headers)
    # import requests
    
    # a=requests.get('https://api.ipify.org?format=json')
    # a=dict(a.headers)
    # print (a)
    # print ()
    print (spot_client_2.place_order("GTUSDT",0.04,17,'buy'))
    print (spot_client_2.session_auth.header)
    print (spot_client.place_order("GTUSDT",0.04,17,'buy'))
    print (spot_client.session_auth.header)
    # print (spot_client_2.session_auth.get_rate_limit())

  
    raise
    # g,b=spot_client.get_balance("KUBEUSDT")
    # print (spot_client.get_balance("MINT"))
    # a=spot_client.get_open_orders('NIZAUSDT')
    a=spot_client.get_tickers()
    for item in a:
        if item['currency_pair']=="RELAXBOY_USDT":
            print  ("FOUND")
    # for item in b:
    #     print (item)
    # # print (spot_client.cancel_orders("BERRYUSDT",[816132211494]))
    # raise
    # print (spot_client.cancel_orders())
    # print (spot_client.cancel_order('MASAUSDT','816132217938'))
    # print (b)
    # print (a)
    # orderbook=spot_client.get_orderbook("BTCUSDT","150")
    # print (orderbook)
    
GateSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
