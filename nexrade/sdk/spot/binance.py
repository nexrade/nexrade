import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.utils.redis_cache import RedisCache
from nexrade.utils import common
from nexrade.api.binance import BinanceSpotApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}


class BinanceSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
        self.redis_cache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting',self.error_waiting)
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
        self.session_unauth = BinanceSpotApi("", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BinanceSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if  self.create_symbol_details == True:
            self.symbol_details = self.get_precision()
    def is_success(self, json):
        if isinstance(json, dict) and 'code' in json:
            return False
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) > 0
        if isinstance(json, list):
            if len(json) > 0:
                if 'orderId' in json[0]:  # orders
                    return True
                if len(json[0]) >= 8:  # klines
                    return True
                if 'symbol' in json[0]:  # symbol details
                    return True
                if 'price' in json[0]:  # tickers
                    return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    
    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        if self.is_show_error:
            mess = f"*ERROR* {func} | {error}"
            if html_error := self.extract_html_error(error):
                mess += f" | html_error={html_error}"
            if params:
                mess += f" | params={params}"
            self.log(mess)
        if func == 'get_price':
            return 0
        elif func == 'get_bid_ask':
            return 0, 0
        elif func == 'place_order':
            err = str(error).lower()
            if "insufficient balance" in err:
                return self.skip_message
            if "min notional" in err:
                return self.skip_message
            if "lot size" in err:
                return self.skip_message
            if "price out of bounds" in err:
                return self.skip_message

        elif func == 'get_my_trades':
            None
        elif func == 'get_market_trades':
            None
        elif func == 'get_klines':
            None
        elif func == 'get_symbol_details':
            None
        elif func == 'get_tickers':
            None
        elif func == 'get_account_wallet':
            None
        elif func == 'get_balance':
            return 0, 0
        elif func == 'cancel_order':
            err = str(error).lower()
            if "order does not exist" in err:
                return self.skip_message
            if "unknown order" in err:
                return self.skip_message
        elif func == 'cancel_orders':
            err = str(error).lower()
            if "order does not exist" in err:
                return self.skip_message
            if "unknown order" in err:
                return self.skip_message
        elif func == 'get_order':
            None
        elif func == 'get_open_orders':
            None
        elif func == 'get_history_orders':
            None
        elif func == 'batch_place_orders':
            None
        elif func == 'total_assets':
            None
        elif func == 'open_buy_skip_existing':
            None
        elif func == 'open_sell_skip_existing':
            None
        elif func == 'cancel_side_orders':
            None
            
        # Error internet should sleep 
        if self.debug==False:
            sleep(random.randint(self.error_waiting, self.error_waiting*2))
        return self.error_message

    def get_bid_ask(self, symbol, delay=-1):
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
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
                
            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])
            
            if bid >= ask:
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
            params = {'symbol': symbol, 'limit': limit}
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
            params = {'symbol': symbol, 'limit': limit}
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
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)

        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                raise Exception(response)

            bid = float(response['bids'][0][0])
            ask = float(response['asks'][0][0])

            if bid >= ask:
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

    def place_order(self, symbol, size, price, side, order_type='LIMIT', time_in_force='GTC', client_oid=''):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
            params = {
                "symbol": symbol,
                "side": side.upper(),
                "type": order_type.upper(),
                "quantity": str(size),
                "newClientOrderId": client_oid
            }
            
            if order_type.upper() == 'LIMIT':
                params["timeInForce"] = time_in_force
                params["price"] = str(price)
            
            response = self.session_auth.create_order(params)
            
            if 'orderId' in response:
                return response
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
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
            response = self.session_unauth.get_exchange_info()
            
            if 'symbols' in response:
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS,
                    self._cache_key(),
                    "",
                    response['symbols'],
                    9999
                )
                return response['symbols']
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    # Continue implementing other methods following the same pattern...
    # Including get_tickers, get_klines, get_account_wallet, get_balance,
    # cancel_order, get_order, get_open_orders, etc.
    
    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(info):
            filters = {f['filterType']: f for f in info['filters']}
            lot_size = filters.get('LOT_SIZE', {})
            price_filter = filters.get('PRICE_FILTER', {})

            return {
                'mintradeAmount': float(lot_size.get('minQty', 0)),
                'mintradingQty': float(lot_size.get('minQty', 0)),
                'minStepQty': float(lot_size.get('stepSize', 0)),
                'minStepPrice': float(price_filter.get('tickSize', 0)),
                'qtyPrecision': info['baseAssetPrecision'],
                'pricePrecision': info['quotePrecision']
            }

        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details:
                    config[info['symbol']] = _process_symbol_info(info)
            else:
                for info in symbol_details:
                    if info['symbol'] == symbol:
                        config[info['symbol']] = _process_symbol_info(info)
                        return config
        return config

    def get_tickers(self, delay=-1):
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
            response = self.session_unauth.get_ticker_24h()

            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER,
                    self._cache_key(),
                    "",
                    response,
                    9999
                )
                return response

            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                "symbol": symbol,
                "interval": timeframe,
                "startTime": int(start_time * 1000),
                "endTime": int(end_time * 1000),
                "limit": limit
            }

            response = self.session_unauth.get_candlesticks(params)

            if self.is_success(response):
                return response

            raise Exception(response)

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

            params = {
                "symbol": symbol,
                "interval": native_tf,
                "limit": limit,
            }
            if start_ms:
                params["startTime"] = start_ms
            if end_ms:
                params["endTime"] = end_ms

            response = self.session_unauth.get_candlesticks(params)
            if not isinstance(response, list):
                return self.error_message

            normalized = []
            for c in response:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[5]),
                    float(c[7]) if len(c) > 7 else 0.0,
                    int(c[8]) if len(c) > 8 else 0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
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
            response = self.session_auth.get_account_info()
            
            if 'balances' in response:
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

    def get_balance(self, token, delay=-1):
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
            
            if 'balances' in response:
                for balance in response['balances']:
                    if balance['asset'] == token:
                        total = float(balance['free']) + float(balance['locked'])
                        available = float(balance['free'])
                        result = (total, available)
                        
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            {'balance': total, 'available': available},
                            9999
                        )
                        return result
                return 0, 0
            
            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def get_currencies(self, delay=-1):
        """Get coin info (deposit/withdraw enabled per network) for all coins"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                self._user_key('')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_auth.get_currencies({})

            if isinstance(response, list) and len(response) > 0 and 'coin' in response[0]:
                self.redis_cache.save_data(
                    self.redis_cache.STATE_CURRENCIES,
                    self._cache_key(),
                    self._user_key(''),
                    response,
                    99999
                )
                return response

            raise Exception(response)

        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, order_id, client_oid=None):
        try:
            params = {
                "symbol": symbol,
                "orderId": order_id
            }
            if client_oid:
                params['origClientOrderId'] = client_oid
                
            response = self.session_auth.cancel_order(params)
            
            if 'orderId' in response:
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_key = order_id or client_oid
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(cache_key)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {"symbol": symbol}
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['origClientOrderId'] = client_oid
            
            response = self.session_auth.get_order(params)
            
            if 'orderId' in response:
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(order_id or client_oid),
                    response,
                    9999
                )
                return response
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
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
            params = {}
            if symbol:
                params['symbol'] = symbol
                
            response = self.session_auth.get_open_orders(params)
            
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER,
                    self._cache_key(),
                    self._user_key(symbol or 'all'),
                    response,
                    9999
                )
                return response
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {
                "symbol": symbol,
                "startTime": int(start_time * 1000),
                "endTime": int(end_time * 1000),
                "limit": limit
            }
            
            response = self.session_auth.get_all_orders(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        
        if self.is_success(tickers):
            for ticker in tickers:
                prices[ticker['symbol']] = float(ticker['lastPrice'])
                
        if 'balances' in balances:
            for balance in balances['balances']:
                if balance['asset'] in skip_token:
                    continue
                    
                total_balance = float(balance['free']) + float(balance['locked'])
                if total_balance <= 0:
                    continue
                    
                if balance['asset'] == 'USDT':
                    total += total_balance
                    usdt = float(balance['free'])
                else:
                    symbol = f"{balance['asset']}USDT"
                    if symbol in prices:
                        asset_value = prices[symbol] * total_balance
                        assets[balance['asset']] = asset_value
                        total += asset_value
                        
        return total, usdt, assets

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            # Ensure name_strategy only contains valid characters
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]  # Max 32 chars

        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]  # Max 32 chars
    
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
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def get_my_trades(self, symbol, limit=1000, delay=-1):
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
            params = {
                'symbol': symbol,
                'limit': limit
            }
            
            response = self.session_auth.get_trade_history(params)
            
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_TRADES,
                    self._cache_key(),
                    symbol,
                    response,
                    30
                )
                return response
                
            raise Exception(response)
            
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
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
            params = {
                'symbol': symbol,
                'limit': limit
            }
            
            response = self.session_unauth.get_trades(params)
            
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES,
                    self._cache_key(),
                    symbol,
                    response,
                    30
                )
                return response
                
            raise Exception(response)
            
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
            trades = self.get_market_trades(symbol, limit)

            if not self.is_success(trades) or not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': bool(trade.get('isBuyerMaker', False))
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        try:
            if len(order_ids) > 0:
                # Binance doesn't have true batch cancellation, so we cancel one by one
                responses = []
                for order_id in order_ids:
                    params = {
                        "symbol": symbol,
                        "orderId": order_id
                    }
                    response = self.session_auth.cancel_order(params)
                    responses.append(response)
                return responses
            elif len(client_oids) > 0:
                responses = []
                for client_oid in client_oids:
                    params = {
                        "symbol": symbol,
                        "origClientOrderId": client_oid
                    }
                    response = self.session_auth.cancel_order(params)
                    responses.append(response)
                return responses
            else:
                raise Exception("Null Id and Oid")
                
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol, order_list, batch_mode='single'):
        try:
            # Binance doesn't support true batch orders in spot, so we place them one by one
            responses = []
            for order in order_list:
                response = self.session_auth.create_order(order)
                responses.append(response)
            return responses
                
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, orders_id=[]):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "SELL", orders_id, ask_price)
            
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, orders_id=[]):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "BUY", orders_id, bid_price)
            
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", orders_id=[], skip_price=0, skip_text_id="LOCKTR", all_orders={}):
        if all_orders == {}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
            
        if orders_id == []:
            count_same_price = 0
            for single_order in all_orders:
                if single_order['symbol'] != symbol:
                    continue
                if single_order['side'].upper() != side.upper():
                    continue
                if 'clientOrderId' in single_order:
                    if not symbol in str(single_order['clientOrderId']):
                        continue
                    if skip_text_id in str(single_order['clientOrderId']):
                        continue
                if float(single_order['price']) == skip_price and count_same_price == 0:
                    count_same_price += 1
                    continue
             
                orders_id.append(single_order['orderId'])
                    
        if orders_id != []:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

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
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order
if __name__ == "__main__":
    # import env
    import time
    # import pandas as pd
    import numpy as np
    
    # from private.builder import create_scraping
    spot_client =BinanceSpotSdk({

        # 'scraping':create_scraping(False),
    })
    print (spot_client.get_tickers())
    raise
    print (spot_client.get_price("XRPUSDT"))
    start_time = int(time.time()) - 14000
    end_time = int(time.time())
    eth_candles = spot_client.get_klines("ETHUSDT", "5m", start_time, end_time, 90)
    print (eth_candles)
    raise
    orderbook=spot_client.get_orderbook("BTCUSDT","100")
    
    print (orderbook)

    print (spot_client.get_price("BTCUSDT"))
