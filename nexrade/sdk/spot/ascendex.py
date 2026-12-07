
import inspect
import os
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
import re
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
import random
from nexrade.api.ascendex.v1.spot import AscendEXSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.utils import common

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': '1d', '1w': '1w', '1M': '1m',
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
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'order notional cannot be less than 5': (OPERATION_FAILED, TRADE_ERROR),
        'trying to cancel non-open order': (OPERATION_FAILED, CANCEL_ERROR),
            # derived labels:
        '1900': (INVALID_ORDER, TRADE_ERROR),
        '2100': (AUTHENTICATION, GENERAL_ERROR),
        '5002': (BAD_SYMBOL, GENERAL_ERROR),
        '6001': (BAD_SYMBOL, GENERAL_ERROR),
        '6010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '60060': (INVALID_ORDER, TRADE_ERROR),
        '600503': (INVALID_ORDER, TRADE_ERROR),
        '100001': (INVALID_ORDER, TRADE_ERROR),
        '100002': (INVALID_ORDER, TRADE_ERROR),
        '100003': (INVALID_ORDER, TRADE_ERROR),
        '100004': (INVALID_ORDER, TRADE_ERROR),
        '100005': (INVALID_ORDER, TRADE_ERROR),
        '100006': (INVALID_ORDER, TRADE_ERROR),
        '100007': (INVALID_ORDER, TRADE_ERROR),
        '100008': (BAD_SYMBOL, GENERAL_ERROR),
        '100009': (AUTHENTICATION, GENERAL_ERROR),
        '100010': (INVALID_ORDER, TRADE_ERROR),
        '100011': (INVALID_ORDER, TRADE_ERROR),
        '100012': (INVALID_ORDER, TRADE_ERROR),
        '100013': (INVALID_ORDER, TRADE_ERROR),
        '150001': (INVALID_ORDER, TRADE_ERROR),
        '200001': (AUTHENTICATION, GENERAL_ERROR),
        '200010': (AUTHENTICATION, GENERAL_ERROR),
        '200014': (PERMISSION_DENIED, GENERAL_ERROR),
        '200015': (PERMISSION_DENIED, GENERAL_ERROR),
        '300001': (INVALID_ORDER, TRADE_ERROR),
        '300002': (INVALID_ORDER, TRADE_ERROR),
        '300003': (INVALID_ORDER, TRADE_ERROR),
        '300004': (INVALID_ORDER, TRADE_ERROR),
        '300005': (INVALID_ORDER, TRADE_ERROR),
        '300006': (INVALID_ORDER, TRADE_ERROR),
        '300007': (INVALID_ORDER, TRADE_ERROR),
        '300008': (INVALID_ORDER, TRADE_ERROR),
        '300009': (INVALID_ORDER, TRADE_ERROR),
        '300011': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '300012': (BAD_SYMBOL, GENERAL_ERROR),
        '300013': (INVALID_ORDER, TRADE_ERROR),
        '300014': (INVALID_ORDER, TRADE_ERROR),
        '300020': (INVALID_ORDER, TRADE_ERROR),
        '300021': (AUTHENTICATION, GENERAL_ERROR),
        '300031': (INVALID_ORDER, TRADE_ERROR),
        '310001': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '310002': (INVALID_ORDER, TRADE_ERROR),
        '310003': (INVALID_ORDER, TRADE_ERROR),
        '310004': (BAD_SYMBOL, GENERAL_ERROR),
        '310005': (INVALID_ORDER, TRADE_ERROR),
},
}

class AscendexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.account_group = config.get('account_group', '1')
        self.account_category = config.get('account_category', 'cash')  # 'cash' or 'margin'
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.is_show_error = config.get('is_show_error', True)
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
            'get_order': 30,
            'get_history_orders': 100,
            'total_assets': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        
        self.session_unauth = AscendEXSpotApi(
            "", "", 
            self.account_group,
            self.timeout, 
            scraping=self.scraping,
            proxies=self.proxies,
            save_header=self.save_header,
            testnet=self.testnet
        )
        self.session_auth = AscendEXSpotApi(
            self.api_key, 
            self.secret,
            self.account_group,
            self.timeout, 
            proxies=self.proxies,
            save_header=self.save_header,
            testnet=self.testnet
        )

        # Initialize symbol details
        if self.create_symbol_details:
            self.load_symbols()
    
    def is_success(self, json):
        """
        Check if AscendEX API response is successful
        
        AscendEX responses typically have:
        - code: 0 for success, non-zero for errors
        - data: response data
        """
        if isinstance(json, dict):
            # Check for code field
            if 'code' in json:
                return json['code'] == 0
            # Some responses might not have code field but have data
            if 'data' in json or 'result' in json:
                return True
            return False
        
        # List responses are typically successful
        if isinstance(json, list):
            return True
        
        return False
    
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
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order' or func == 'batch_place_orders':
#             err = str(error).lower()
#             if "balance" in err or "insufficient" in err:
#                 return self.skip_message
#             if "invalid" in err:
#                 return self.skip_message
#             if "order notional cannot be less than 5" in err:
#                 return self.skip_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#             if "trying to cancel non-open order"  in err:
#                 return self.skip_message
#
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting*2))
#         return self.error_message    
    def reformat_symbol(self, symbol):
        """Convert symbol format to AscendEX format (BTC/USDT)"""
        if '/' in symbol:
            return symbol
        # Convert BTCUSDT to BTC/USDT
        return re.sub("(USDT|USDC|BTC|ETH|USD)$", r"/\1", symbol)
    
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
                bid = cache_dict['value']['bid']
                ask = cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        
        try:

            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_orderbook(params)
           
            if not self.is_success(response):
                raise Exception(response)
            
            data = response.get('data', {}).get('data', {})
            bids = data.get('bids', [])
            asks = data.get('asks', [])
            
            if not bids or not asks:
                return 0, 0
            
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0, 0
            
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
        """Get orderbook for a symbol"""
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
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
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
            re_symbol = self.reformat_symbol(symbol) if '/' not in symbol else symbol
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {}).get('data', {})
            raw_bids = data.get('bids', [])[:limit]
            raw_asks = data.get('asks', [])[:limit]

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids, "asks": asks}

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get current price"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    if cache_dict['value']['bid'] == '' or cache_dict['value']['ask'] == '':
                        return 0
                    if float(cache_dict['value']['bid']) >= float(cache_dict['value']['ask']):
                        return 0
                    return float(cache_dict['value']['ask'] if is_ask else cache_dict['value']['bid'])
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
                
            # if not response['bids'] or not response['asks']:
            #     return 0
                
            data = response.get('data', {}).get('data', {})
            bids = data.get('bids', [])
            asks = data.get('asks', [])
            
            if not bids or not asks:
                return 0

            bid = float(bids[0][0])
            ask = float(asks[0][0])

            if bid <= 0 or ask <= 0 or bid >= ask:
                return 0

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

    
    def get_my_trades(self, symbol, start_time, end_time, page=1, limit=1000, delay=-1):
        """
        Get user's trade history (executed orders)
        
        Args:
            symbol: Trading pair symbol
            start_time: Start time in milliseconds
            end_time: End time in milliseconds
            page: Page number (not used in AscendEX, kept for compatibility)
            limit: Number of trades to return
            delay: Cache duration in seconds
        
        Returns:
            dict: Original API response with user's trade history
        """
        
        try:
            params={
                'account_category': self.account_category,
                'startTime': start_time,
                'endTime': end_time,
                'limit': min(limit, 1000)
            }
            if symbol:
                reformat_symbol = self.reformat_symbol(symbol)
                params['symbol'] = reformat_symbol
            # Use v2 order history endpoint for more detailed data
            response = self.session_auth.get_order_history_v2(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def get_market_trades(self, symbol, limit=1000, delay=-1):
        """Get recent market trades"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        symbol = self.reformat_symbol(symbol)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            response = self.session_unauth.get_trades({
                'symbol': symbol,
                'limit': limit
            })
            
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

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Unwrap Ascendex's `{'code': 0, 'data': {'m': ..., 'data': [...]}}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data', 'data')])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Ascendex uses short keys: p/q/ts/bm
                    price = float(trade.get('p', trade.get('price', 0)))
                    quantity = float(trade.get('q', trade.get('qty',
                                       trade.get('quantity',
                                       trade.get('size',
                                       trade.get('amount', trade.get('sz', 0)))))))
                    timestamp = int(trade.get('ts', trade.get('time', trade.get('timestamp', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'bm' in trade:
                        is_buyer_maker = bool(trade['bm'])

                    normalized.append({
                        'price': price,
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Get candlestick data"""
        try:
            symbol = self.reformat_symbol(symbol)
            
            # Map timeframe to AscendEX interval
            interval_map = {
                '1m': '1', '1': '1',
                '5m': '5', '5': '5',
                '15m': '15', '15': '15',
                '30m': '30', '30': '30',
                '1h': '60', '60': '60',
                '2h': '120', '120': '120',
                '4h': '240', '240': '240',
                '6h': '360', '360': '360',
                '1d': '1d', 'd': '1d',
                '1w': '1w', 'w': '1w',
                '1M': '1m', 'M': '1m'
            }
            interval = interval_map.get(timeframe, timeframe)
            
            kline_params = {
                'symbol': symbol,
                'interval': interval,
                'n': limit
            }
            if start_time:
                kline_params['from'] = start_time
            if end_time:
                kline_params['to'] = end_time
            
            response = self.session_unauth.get_klines(kline_params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            kline_params = {
                'symbol': re_symbol,
                'interval': native_tf,
                'n': limit,
            }
            if start_ms:
                kline_params['from'] = start_ms
            if end_ms:
                kline_params['to'] = end_ms

            response = self.session_unauth.get_klines(kline_params)
            if not self.is_success(response):
                return self.error_message

            data = response.get('data', []) if isinstance(response, dict) else []
            normalized = []
            for c in data:
                if isinstance(c, dict):
                    bar = c.get('data', c)
                    ts = int(bar.get('ts', 0))
                    o = float(bar.get('o', 0))
                    h = float(bar.get('h', 0))
                    l = float(bar.get('l', 0))
                    cl = float(bar.get('c', 0))
                    v = float(bar.get('v', 0))
                else:
                    ts = int(c[0])
                    o = float(c[1])
                    h = float(c[2])
                    l = float(c[3])
                    cl = float(c[4])
                    v = float(c[5]) if len(c) > 5 else 0.0
                if ts < 10**12:
                    ts *= 1000
                normalized.append([ts, o, h, l, cl, v, 0.0, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # -------------------------------------------------------------------------
    # Symbol/Contract Details
    # -------------------------------------------------------------------------

    def get_symbol_details(self, delay=-1):
        """Get all product details"""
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
            response = self.session_unauth.get_products({
                'account_category': self.account_category
            })
            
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
    
    def get_tickers(self, delay=-1):
        """Get all tickers"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            response = self.session_unauth.get_ticker({})  # No symbol for all tickers

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "",
                response,
                9999
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [self.normalize_ticker_record(r) for r in records]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Get precision details for symbols"""
        def _process_symbol_info(info):
            return {
     
                'mintradeAmount': float(info.get('minNotional', 0)),
                'mintradingQty': float(info.get('lotSize', 0)),
                'minStepQty': float(info.get('lotSize', 0)),
                'minStepPrice': float(info.get('tickSize', 0)),
                'qtyPrecision': int(info.get('qtyScale', 0)),
                'pricePrecision': int(info.get('priceScale', 0)),
                'allowTradingAPI': info.get('statusCode', 'Normal') =='Normal'
            }
        
        config = {}
        if symbol:
            # symbol = self.reformat_symbol(symbol)
            response = self.get_symbol_details(delay=delay)
            if self.is_success(response):
                symbol_details = response.get('data', [])
                for info in symbol_details:
                    if info.get('symbol').replace("/","") == symbol:
                        config[symbol] = _process_symbol_info(info)
                        break
        else:
            response = self.get_symbol_details(delay=delay)
            if self.is_success(response):
                symbol_details = response.get('data', [])
                for info in symbol_details:
                    symbol_name = info.get('symbol').replace('/','')
                    config[symbol_name] = _process_symbol_info(info)
        return config
    
    # -------------------------------------------------------------------------
    # Account Management
    # -------------------------------------------------------------------------
    
    def get_account_wallet(self, delay=-1):
        """Get account wallet balance"""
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
            response = self.session_auth.get_balance({
                'account_category': self.account_category,
                'showAll': False
            })
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
self._user_key(''),
                response,
                9999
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
                self._user_key(token)
            )
            if self._is_cache_valid(cache_dict, delay):
                return float(cache_dict['value']['balance']), float(cache_dict['value']['available'])
        
        try:
            response = self.get_account_wallet(delay)
            
            if not self.is_success(response):
                raise Exception(response)
            
            balances = response.get('data', [])
            
            for balance in balances:
                if balance.get('asset') == token:
                    total = float(balance.get('totalBalance', 0))
                    available = float(balance.get('availableBalance', 0))
                    result = {'balance': total, 'available': available}
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        result,
                        9999
                    )
                    return total, available
            
            return 0, 0
            
        except Exception as e:
            return self.log_error(e)
    
    # -------------------------------------------------------------------------
    # Trading
    # -------------------------------------------------------------------------
    
    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='cash'):
        """
        Place a new order
        
        Args:
            symbol: Trading symbol
            size: Order quantity
            price: Limit price
            side: 'buy' or 'sell'
            order_type: 'limit' or 'market'
            force: 'gtc', 'ioc', 'fok'
            client_oid: Client order ID
            account: 'cash' or 'margin'
        """
        
        try:
            symbol = self.reformat_symbol(symbol)
            
            params = {
                'symbol': symbol,
                'time': int(datetime.now().timestamp() * 1000),
                'orderQty': common.float_to_str(size),
                'side': side.lower(),
                'orderType': order_type.lower(),
                'account': account
            }
            
            if order_type.lower() == 'limit':
                params['orderPrice'] = common.float_to_str(price)
            
            # Map force to timeInForce
            time_in_force_map = {
                'gtc': 'GTC',
                'ioc': 'IOC',
                'fok': 'FOK',
                'post_only': 'Post'
            }
            if force.lower() in time_in_force_map:
                if force.lower() == 'post_only':
                    params['postOnly'] = True
                else:
                    params['timeInForce'] = time_in_force_map.get(force.lower(), 'GTC')
            
            if client_oid:
                params['id'] = client_oid
            
            response = self.session_auth.place_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            sleep(0.1)
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def cancel_order(self, symbol, orderId, clientOid=None):
        """Cancel an order"""
        try:
            symbol = self.reformat_symbol(symbol)
            
            params = {
                'symbol': symbol,
                'orderId': orderId,
                'time': int(datetime.now().timestamp() * 1000),
                'account': self.account_category
            }
            
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            sleep(0.1)
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def cancel_orders(self, symbol, orderId=[]):
        """Cancel multiple orders"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            orders = []
            for oid in orderId:
                orders.append({
                    'symbol': re_symbol,
                    'orderId': oid,
                    'time': int(datetime.now().timestamp() * 1000)
                })
            response = self.session_auth.batch_cancel_orders({
                'orders': orders,
                'account_category': self.account_category
            })
            if not self.is_success(response):
                raise Exception(response)
            return response
  
            
        except Exception as e:
            return self.log_error(e)
    
    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Get order details by checking open orders"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        try:
            # AscendEX doesn't have a direct get single order endpoint
            # We need to get all open orders and filter
            response = self.get_open_orders(symbol, delay=delay)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def get_open_orders(self, symbol=None, delay=-1):
        """Get all open orders"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            response = self.session_auth.get_open_orders({
                'account_category': self.account_category
            })
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.ALL_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def get_history_orders(self, symbol, startTime, endTime, limit=100):
        """Get order history"""
        try:
            symbol = self.reformat_symbol(symbol)
            
            response = self.session_auth.get_order_history({
                'account_category': self.account_category,
                'symbol': symbol,
                'limit': limit
            })
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    def batch_place_orders(self, symbol, orders):
        """Place multiple orders at once"""
        try:
            reformat_symbol = self.reformat_symbol(symbol)
            
            print (orders)
            response = self.session_auth.batch_place_orders({
                'orders': orders,
                'account_category': self.account_category
            })
            if not self.is_success(response):
                raise Exception(response)
          
            return response
            
        except Exception as e:
            return self.log_error(e)
    
    # -------------------------------------------------------------------------
    # Helper Methods
    # -------------------------------------------------------------------------
    
    def create_client_oid(self, symbol, is_custom=False, name_strategy="ASCX"):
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
            place_order = self.place_order(symbol, qty, bid_price, 'buy', order_type='limit', force='post_only', client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, 'sell', order_type='limit', force='post_only', client_oid=client_oid)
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
            
            all_orders = response
            count_same_price = 0
            
            for order in all_orders['data']:
                order_symbol = order.get('symbol', '')
                if order_symbol not in [symbol, re_symbol]:
                    continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price = count_same_price + 1
             
            if count_same_price == 1:
                return self.skip_message
            
            self.cancel_side_orders(symbol, "sell", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, 'sell', order_type='limit', force='post_only', client_oid=client_oid)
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
            
            response = self.get_open_orders(symbol)
            if not self.is_success(response):
                sleep(0.5)
                continue
            
            all_orders = response
            count_same_price = 0
            
            for order in all_orders['data']:
                order_symbol = order.get('symbol', '')
                if order_symbol not in [symbol, re_symbol]:
                    continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price = count_same_price + 1
            
            if count_same_price == 1:
                return self.skip_message
            
            self.cancel_side_orders(symbol, "buy", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, 'buy', order_type='limit', force='post_only', client_oid=client_oid)
            sleep(1)
        
        return place_order
    
    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        """Cancel orders for a specific side"""
        if all_orders == {}:
            all_orders = self.get_open_orders(symbol)
   
        
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        
        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0
        
        for order in all_orders['data']:
            order_symbol = order.get('symbol', '')
            if order_symbol not in [symbol, re_symbol]:
                continue
            if order.get('side', '').lower() != side.lower():
                continue
            if skip_text_id != None:
                if skip_text_id in str(order.get('id', '')):
                    continue
            if float(order.get('price', 0)) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue
            orders_id.append(order.get('orderId'))
        
        if orders_id != []:
            for id in orders_id:
                self.cancel_order(symbol, id)
                sleep(0.5)
    
    def total_assets(self, skip_token=[]):
        """Calculate total assets in USDT"""
        total = 0
        usdt = 0
        assets = {}
        
        try:
            response = self.get_account_wallet(delay=0)
            
            if not self.is_success(response):
                return total, usdt, assets
            balances = response.get('data', [])
            
            for balance in balances:
                asset = balance.get('asset')
                if asset in skip_token:
                    continue
                
                total_balance = float(balance.get('totalBalance', 0))
                available_balance = float(balance.get('availableBalance', 0))
                locked = total_balance - available_balance
                
                if total_balance <= 0:
                    continue
                
                if asset == 'USDT':
                    total += total_balance
                    usdt = available_balance
                else:
                    # Get price in USDT
                    try:
                        symbol = f"{asset}/USDT"
                        price = self.get_price(symbol, is_ask=False, delay=10)
                        if price > 0:
                            amount = price * total_balance
                            assets[asset] = [amount, available_balance, locked]
                            total += amount
                    except Exception:
                        pass
            
            return total, usdt, assets
            
        except Exception as e:
            return self.log_error(e)
    
    def get_currencies(self, delay=-1):
        """Get all supported assets/currencies"""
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
            response = self.session_unauth.get_assets({})
            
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
    # import env
    # import json
    import orjson
    # # Example usage
    # from private import builder
    # account_api = orjson.loads(os.environ['BOT_ACCOUNT'])['ASCENDEX_MAIN']
    ascendex_client = AscendexSpotSdk(
        {
            'api_key':  account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'account_group':  account_api['GROUP'],
            'debug': True,
            'create_symbol_details': True,
            'scraping': builder.create_scraping()
        }
    )
    # products = ascendex_client.get_symbol_details(0)
    print(ascendex_client.get_price('ETHUSDT',delay=0))
    print(ascendex_client.total_assets())
    # print (ascendex_client.get_account_wallet())
    # print (ascendex_client.get_balance('ETH'))
    # print (ascendex_client.get_open_orders('BTCUSDT'))

AscendexSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
