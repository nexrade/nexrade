import inspect
import json
import os
import sys
import requests
import uuid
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
from nexrade.api.bybit import BybitSpotApi,BybitFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': 'D', '1w': 'W', '1M': 'M',
}

class BybitSpotSdk(Base):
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
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self.testnet = config.get('testnet', False)
        # Opt-in: correct signed timestamps against Bybit's server clock to
        # avoid retCode 10002 on a drifting machine. Off = original behavior.
        self.enable_time_sync = config.get('enable_time_sync', False)
        self._delays={
            'get_bid_ask' : 1,
            'get_orderbook' : 1,
            'get_price': 1,
            'get_market_trades' : 10,
            'get_my_trades' : 10,
            'get_symbol_details' : 10,
            'get_tickers' : 10,
            'get_precision' : 10000,
            'get_account_wallet' : 100,
            'get_balance': 100,
            'get_all_orders': 10,
            'get_open_orders': 11,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = BybitSpotApi("", "", self.timeout, scraping=self.scraping, testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        self.session_auth = BybitSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if not json or not isinstance(json, dict):
            return False
        if 'ret_code' in json and json['ret_code'] != 0:
            return False
        if 'result' not in json:
            return False
        result = json['result']
        if isinstance(result, list) and len(result) > 0:
            return True
        if isinstance(result, dict) and len(result) > 0:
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
        elif func=='get_balance':
            return 0,0
        elif func == 'place_order' or func =='batch_place_orders':
            if "Order value exceeded lower limit" in str(error):
                return self.skip_message
            if "Sell order price cannot be lower than" in str(error):
                return self.skip_message
            if "Buy order price cannot be higher than" in str(error):
                return self.skip_message
            if "Insufficient balance" in str(error):
                return self.skip_message
            if "Low available balance" in str(error):
                return self.skip_message
            if "Order quantity exceeded lower limit" in str(error):
                return self.skip_message
            if "Amount less than minAmount" in str(error):
                return self.skip_message
            if "max available is less amount" in str(error):
                return self.skip_message
        elif func=='cancel_order':
            if "Order does not exist" in str(error):
                return self.skip_message
            if "Request parameter error" in str(error):
                return self.skip_message
            if "Order is already canceled" in str(error):
                return self.skip_message
        elif func=='cancel_orders':
            if "Order does not exist" in str(error):
                return self.skip_message
            if "Request parameter error" in str(error):
                return self.skip_message
            if "Order is already canceled" in str(error):
                return self.skip_message
        
        if self.debug == False:
            sleep(random.randint(self.error_waiting, (self.error_waiting+10)*2))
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
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            orderbook = response['result']
            if not orderbook['b'] or not orderbook['a']:
                return 0, 0
            
            bid = float(orderbook['b'][0][0])
            ask = float(orderbook['a'][0][0])
            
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
            params = {
                'symbol': symbol,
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
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['result']['b']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['result']['a']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                'symbol': symbol,
                'interval': timeframe,
                'from': int(start_time),
                'to': int(end_time),
                'limit': limit
            }

            response = self.session_unauth.get_klines(params)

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

            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': limit,
            }
            if start_ms:
                params['from'] = start_ms // 1000
            if end_ms:
                params['to'] = end_ms // 1000

            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('result', {}).get('list', [])
            normalized = []
            for c in candles:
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
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='gtc', client_oid='', account='spot'):
        try:
            params = {
                'category':'spot',
                'symbol': symbol,
                'orderType': order_type.capitalize(),
                'side': side.capitalize(),
                'qty': common.float_to_str(size),
                'timeInForce': force.upper(),
                'orderLinkId': client_oid
            }
            
            if order_type.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            
            response = self.session_auth.create_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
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
            
            if not self.is_success(response):
                raise Exception(response)
            
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        try:
            params = {
                'symbol': symbol,
                'startTime': start_time,
                'endTime': end_time,
                'limit': limit
            }
            
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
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
                    if bid == '' or ask == '':
                        return 0
                    if float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)
        
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            orderbook = response['result']
            if not orderbook['b'] or not orderbook['a']:
                return 0
            
            bid = float(orderbook['b'][0][0])
            ask = float(orderbook['a'][0][0])
            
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

            # Unwrap Bybit's `{'retCode': 0, 'result': {'list': [...]}}` envelope
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('result', 'list')])

            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Handle common field variations
                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp', trade.get('ts', trade.get('T', 0)))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')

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

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        try:
            params = {
                'category':'spot',
                'symbol': symbol
            }
            if order_id:
                params['orderId'] = order_id
            if client_oid:
                params['orderLinkId'] = client_oid
                
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, order_id=[], client_oid=[]):
        try:
            if len(order_id) > 0:
                order_list = [{"symbol": symbol, "orderId": str(id)} for id in order_id]
            elif len(client_oid) > 0:
                order_list = [{"symbol": symbol, "orderLinkId": str(id)} for id in client_oid]
            else:
                raise Exception("Null Id and Oid")
            params={
                'category':'spot',
                "request": order_list
            }
            response = self.session_auth.cancel_batch_orders(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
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
            response = self.session_unauth.get_instruments()
            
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

    def get_precision(self, symbol=None, delay=999):
        def _process_symbol_info(info):
            lot_filter = info['lotSizeFilter']
            price_filter = info['priceFilter']
            return {
                    'mintradeAmount': float(lot_filter['minOrderAmt']),
                    'mintradingQty': float(lot_filter['minOrderQty']),
                    'minStepQty': float(lot_filter['basePrecision']),
                    'minStepPrice': float(price_filter['tickSize']),
                    'qtyPrecision': common.get_precision_float(lot_filter['basePrecision']),
                    'pricePrecision':common.get_precision_float(price_filter['tickSize'])
            }
           
            
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['result']['list']:
                    config[info['symbol']] = _process_symbol_info(info)
            else:
                for info in symbol_details['result']['list']:
                    if info['symbol'] == symbol:
                        config[info['symbol']] =_process_symbol_info(info)
                        return config
        return config

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"  
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"
    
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

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        
        if not self.is_success(tickers) or not self.is_success(balances):
            return total, usdt, assets
        for item in tickers['result']['list']:
            prices[item['symbol']] = float(item['lastPrice'])
                
      
        for account in balances['result']['list']:
            for coin in account['coin']:
                if coin['coin'] in skip_token:
                    continue
                balance = float(coin['walletBalance'])
                if balance ==0:
                    continue
                
                locked = float(coin['locked'])
                
                
                free = balance-locked

                if coin['coin'] == 'USDT':
                    total += balance
                    usdt = balance
                else:
                    symbol = f"{coin['coin']}USDT"
                    price = prices.get(symbol,0)
                    amount = price * balance
                    assets[coin['coin']] = [amount,free,locked]
                    total += amount
                        
        return total, usdt, assets
        
    def get_my_trades(self, symbol,start_time,end_time,cursor=None,limit=100):
        current_function = inspect.currentframe().f_code.co_name
        
        try:
            params = {
                'limit': limit,
                'category': 'spot',
                'startTime' : start_time,
                'endTime' : end_time,
            }

            if symbol:
                params['symbol'] = symbol
            if cursor:
                params['cursor'] = cursor
            response = self.session_auth.get_execution_trade(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)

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
            response = self.session_unauth.get_tickers({})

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

    def get_ticker_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bybit wraps tickers in ``{"result": {"list": [...]}}``; the shared
        ``unwrap_tickers_response`` handles this envelope.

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
            params = {
                'accountType': 'UNIFIED',
            }
        
            response = self.session_auth.get_wallet_balance(params)
            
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
            
            for account in response['result']['list'][0]['coin']:
                
                if account['coin'] == token:
                    wallet_balance = float(account['walletBalance'])
                    available = wallet_balance- float(account['locked'])
                    result = (wallet_balance, available)
                    
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        {'balance': wallet_balance, 'available': available},
                        9999
                    )
                    return result
            
            return 0, 0
            
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_key = self._user_key(order_id or client_oid)
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            params = {'symbol': symbol}
            
            if order_id:
                params['orderId'] = order_id
            elif client_oid:
                params['orderLinkId'] = client_oid
            
            response = self.session_auth.get_order(params)
            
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

    def batch_place_orders(self, symbol, order_list):
        try:
            for order in order_list:
                order['symbol'] = symbol
            params={
                'request': order_list,
                'category': 'spot'
            }
            response = self.session_auth.batch_orders(params)
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response
            
        except Exception as e:
            return self.log_error(e)

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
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
            for single_order in all_orders['result']['list']:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
                
            count_same_price = 0
            for single_order in all_orders['result']['list']:
                if single_order['symbol'] != symbol:
                    continue
                if float(single_order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
            
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_order={}):
        if not all_order:
            all_order = self.get_open_orders(symbol)
            
        if not self.is_success(all_order):
            sleep(0.5)
            return self.skip_message
            
        orders_id= [] 
        count_same_price = 0
        for single_order in all_order['result']['list']:
            if single_order['symbol'] != symbol:
                continue
            if single_order['side'].upper() != side.upper():
                continue
            order_link_id = single_order.get('orderLinkId', '')
            if  skip_text_id !=  None:
                if  skip_text_id in str(order_link_id):
                    continue
            if float(single_order['price']) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
     
            orders_id.append(single_order['orderId'])
                    
        if orders_id:
            if len(orders_id)>1:
                cancel_status = self.error_message
                while cancel_status == self.error_message:
                    cancel_status = self.cancel_orders(symbol, orders_id[:5])
                    sleep(1)
            else:
                self.cancel_order(symbol, orders_id[0])

    def transfer_currency(self, currency, fromType, toType, amount):
        """Transfer assets between Bybit account wallets (SPOT, CONTRACT,
        UNIFIED, etc.). Uses the v5 inter-transfer endpoint with JSON-body
        signing. fromType/toType are Bybit account-type strings — callers
        may pass 'CONTRACT'/'SPOT'/'UNIFIED' directly; the SDK does not
        remap them since Bybit's accepted values differ from other exchanges.
        A unique transferId is generated per call to satisfy the idempotency
        requirement.

        Note: is_success() checks the legacy ``ret_code`` key, but v5 asset
        endpoints return ``retCode`` (camelCase). Check both so a successful
        transfer is never misidentified as a failure."""
        try:
            params = {
                'transferId': str(uuid.uuid4()),
                'coin': currency,
                'fromAccountType': fromType,
                'toAccountType': toType,
                'amount': common.float_to_str(amount),
            }
            response = self.session_auth.inter_transfer(params)
            if self.is_success(response) or response.get('retCode') == 0:
                return response
            raise Exception(response)
        except Exception as e:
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

    # ── Custom handle_error override test ─────────────────────────────────────
    # Signature: (func, error, params=None, *args, **kwargs)
    def my_handle_error(func, error, params=None, *args, **kwargs):
        print(f"  [CUSTOM] func={func!r}  error={error}  params={params}")
        if func == 'get_price':
            return 0
        if func == 'get_bid_ask':
            return 0, 0
        if func == 'get_balance':
            return 1110, 110
        return "error"   # SDK error sentinel

    spot_client = BybitSpotSdk({
        'api_key':  'FAKE_KEY',
        'secret':   'FAKE_SECRET',
        'debug':    True,                    # skip random sleep on error
        # 'handle_error': my_handle_error,     # ← inject custom handler
    })

    print("=== Testing handle_error override ===\n")

    print("[get_price]      →", spot_client.get_price("BTCUSDT"))
    print("[get_bid_ask]    →", spot_client.get_bid_ask("BTCUSDT"))
    print("[get_balance]    →", spot_client.get_balance("USDT"))
    print("[place_order]    →", spot_client.place_order("BTCUSDT", 0.001, 50000, "BUY"))
    print("[get_open_orders]→", spot_client.get_open_orders("BTCUSDT"))
    print("[get_order]      →", spot_client.get_order("BTCUSDT", order_id="123"))


    print("\n=== Done ===")

  



