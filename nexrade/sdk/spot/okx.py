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
from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.okx import OkxSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '2h': '2H', '4h': '4H', '6h': '6Hutc', '12h': '12Hutc',
    '1d': '1Dutc', '3d': '3Dutc', '1w': '1Wutc', '1M': '1Mutc',
}

class OkxSpotSdk(Base):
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
        self.session_unauth = OkxSpotApi("", "", "", self.timeout, scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = OkxSpotApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if  self.create_symbol_details == True:
            self.symbol_details = self.get_precision()
    def is_success(self, json):
        if isinstance(json, dict):
            if json.get('code') == '0' or json.get('code') == 0:
                return True
            if 'bids' in json and 'asks' in json:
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
        elif func == 'place_order' or func == 'batch_place_orders':
            err = str(error).lower()
            if "insufficient balance" in err:
                return self.skip_message
            if "51008" in  str(error):
                return self.skip_message

            if "51020" in  str(error):
                return self.skip_message
            
        elif func in ['get_my_trades', 'get_market_trades', 'get_klines', 
                     'get_symbol_details', 'get_tickers', 'get_account_wallet',
                       'get_order', 'get_open_orders', 'get_history_orders']:
            pass
        elif func == 'cancel_order' or func == 'cancel_orders':
            err = str(error).lower()
            if "order not found" in err:
                return self.skip_message
            if 'order cancellation failed as the order has been filled, canceled or does not exist' in str(error):
                return self.skip_message
            if 'cancellation failed as the order is already been cancelled' in str(error):
                return self.skip_message
        
        if self.debug==False:
            sleep(random.randint(self.error_waiting, self.error_waiting*2))
        return self.error_message

    def reformat_symbol(self, symbol):
        regex = r"(USDT|USDC|BTC|ETH|USD|TRY)$"
        subst = "-\\g<1>"
        return re.sub(regex, subst, symbol, 0, re.MULTILINE)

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
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            asks = response.get('data', [{}])[0].get('asks', [])
            bids = response.get('data', [{}])[0].get('bids', [])
            
            if not asks or not bids:
                return 0, 0
                
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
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
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'instId': re_symbol,
                'sz': limit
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
            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {'instId': re_symbol, 'sz': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(e[0]), float(e[1])] for e in response['data'][0]['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in response['data'][0]['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, order_type='limit', force='normal', client_oid='', account='cash'):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "tdMode": account,
                "side": side.lower(),
                "ordType": order_type,
                "sz": common.float_to_str(size),
                "clOrdId": client_oid
            }
            
            if order_type == 'limit':
                params["px"] = common.float_to_str(price)
            response = self.session_auth.create_order(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'instId': re_symbol,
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
            # Unwrap OKX's `{'code': '0', 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Handle common field variations
                    price = float(trade.get('price', trade.get('p', trade.get('px', 0))))
                    quantity = float(trade.get('qty', trade.get('quantity', trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp', trade.get('ts', trade.get('T', 0)))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's' or side == 'ask')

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
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": timeframe,
                "before": str(start_time),
                "after": str(end_time),
                "limit": str(limit)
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

            re_symbol = self.reformat_symbol(symbol) if '-' not in symbol else symbol
            params = {
                "instId": re_symbol,
                "bar": native_tf,
                "limit": str(limit),
            }
            if start_ms:
                params["before"] = str(start_ms)
            if end_ms:
                params["after"] = str(end_ms)

            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message

            candles = response.get('data', [])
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
                    float(c[7]) if len(c) > 7 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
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
            params = {"instType": "SPOT"}
            response = self.session_unauth.get_instruments(params)
            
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
            params = {"instType": "SPOT"}
            response = self.session_unauth.get_tickers(params)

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

        OKX returns ``{"data": [...]}`` with ``instId`` like ``BTC-USDT``;
        the dash is stripped during normalization so the unified symbol is
        ``BTCUSDT``.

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
        def _process_symbol_info(info):
            return {
                'mintradeAmount': 1.1,
                'mintradingQty': float(info['minSz']),
                'minStepQty': float(info['lotSz']),
                'minStepPrice': float(info['tickSz']),
                'qtyPrecision': common.get_precision_float(float(info['lotSz'])),
                'pricePrecision': common.get_precision_float(float(info['tickSz'])),
        }
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    if not info['tickSz']:
                        continue
                    config[info['instId'].replace("-","")] = _process_symbol_info(info) 
            else:
                for info in symbol_details['data']:
                    clear_symbol=info['instId'].replace("-","")
                    if clear_symbol == symbol:
                        config[symbol] =_process_symbol_info(info)
                        return config
        return config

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
            response = self.session_auth.get_account_balance()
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
            balance=0
            available=0
            for item in response['data'][0]['details']:
                if item['ccy'] == token:
                    balance = float(item['cashBal'])
                    available = float(item['availBal'])
                    break
            self.redis_cache.save_data(
                    self.redis_cache.BALANCE,
                    self._cache_key(),
                    self._user_key(token),
                    {'balance': balance, 'available': available},
                    9999
                )
            return balance,available
           
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "ordId": orderId
            }
            if clientOid:
                params["clOrdId"] = clientOid
                
            response = self.session_auth.cancel_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            if orderId:
                cache_dict = self.redis_cache.get_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(orderId or clientOid)
                )
                if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "ordId": orderId
            }
            if clientOid:
                params["clOrdId"] = clientOid
                
            response = self.session_auth.get_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId or clientOid),
                response,
                9999
            )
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
            params = {"instType": "SPOT"}
            if symbol:
                params["instId"] = self.reformat_symbol(symbol)
                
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

    def get_history_orders(self, symbol, startTime, endTime, limit=100):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "instType": "SPOT",
                "begin": str(startTime),
                "end": str(endTime),
                "limit": str(limit)
            }
            
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        prices = {}
        
        if not self.is_success(ticker) or not self.is_success(balances) :
            return total, usdt, assets
        
        for item in ticker['data']:
            prices[item['instId'].replace('-', '')] = float(item['last'] if item['last']!='' else 0 )
        
       
        for item in balances['data'][0]['details']:
            currency = item['ccy']
            if currency in skip_token:
                continue
            locked=float(item['frozenBal'])
            free=float(item['availBal'])
            balance=locked+free
            if balance ==0:
                continue
            if currency == 'USDT':
                total+=balance
                usdt=free
            else:
                symbol = f"{currency}USDT"
                price=prices.get(symbol,0)
                amount = price * balance
                assets[currency] = [amount,free,locked]
                total += amount
                    
        return total, usdt, assets
    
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
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", client_oid=clientOid)
            sleep(1)
        return placeOrder
        
    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", client_oid=clientOid)
            sleep(1)
        return placeOrder

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for singleOrder in all_orders['data']:
                if singleOrder['instId'] not in [symbol, re_symbol]:
                    continue
                if float(singleOrder['px']) == float(ask_price):
                    count_same_price = count_same_price + 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL",0,skip_text_id,all_orders)
            
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return placeOrder

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders()
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            countSamePrice = 0
            for singleOrder in all_orders['data']:
                if singleOrder['instId'] not in [symbol, re_symbol]:
                    continue
                if float(singleOrder['px']) == float(bid_price):
                    countSamePrice = countSamePrice + 1
            if countSamePrice == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY",0,skip_text_id,all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return placeOrder

    def cancel_side_orders(self, symbol, side="BUY",skip_price=0,skip_text_id=None,all_orders={}):
        if all_orders=={}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_ids = []

        count_same_price = 0
        for singleOrder in all_orders['data']:
            if singleOrder['instId'] not in [symbol, re_symbol]:
                continue
            if singleOrder['side'].lower() != side.lower():
                continue
  
            if  skip_text_id !=  None:
                if  skip_text_id in str(singleOrder['clOrdId']):
                    continue
            if float(singleOrder['px']) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue
        
            orders_ids.append(singleOrder['ordId'])

        if orders_ids:
            if len(orders_ids)>1:
                cancelStatus= self.error_message
                while cancelStatus == self.error_message:
                    cancelStatus=self.cancel_orders(symbol,orders_ids[:5])
                    sleep(0.5)
            else:
                cancelStatus = self.cancel_order(symbol, orders_ids[0])
                sleep(1)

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
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            asks = response.get('data', [{}])[0].get('asks', [])
            bids = response.get('data', [{}])[0].get('bids', [])
            
            if not asks or not bids:
                return 0
                
            bid = float(bids[0][0])
            ask = float(asks[0][0])
            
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

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                # OKX requires sending each cancellation as a separate object in a list
                params = [{
                    "instId": self.reformat_symbol(symbol),
                    "ordId": str(oid)
                } for oid in orderId]
            elif len(clientOid) > 0:
                params = [{
                    "instId": self.reformat_symbol(symbol),
                    "clOrdId": str(coid)
                } for coid in clientOid]
            else:
                raise Exception("Null Id and Oid")

            # OKX has a batch cancel endpoint that accepts multiple orders
            # params = {
            #     "ordersData": orders_list
            # }
            response = self.session_auth.batch_cancel_order(params)
            
            if self.is_success(response):
                return response
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)


    def batch_place_orders(self, symbol, orderList):
        try:
            # Transform order list to OKX format
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "ordersData": orderList
            }
            response = self.session_auth.batch_place_order(params)
            
            if not self.is_success(response):
                raise Exception(response)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_my_trades(self, symbol,start_time, end_time ,before =None, limit=1000, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']
        
        try:
            
            params = {
                'instType': 'SPOT',
                'limit': str(limit),
                'state': 'filled',
            }
            if symbol:
                re_symbol = self.reformat_symbol(symbol)
                params['instId'] =re_symbol
            if start_time and end_time:
                params['begin'] =start_time
                params['end'] =end_time
                #  'instId': re_symbol,
            if before:
                params['before'] =before
            response = self.session_auth.get_order_history(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol),
                response,
                30
            )
            return response
            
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
    import env
    import time
    import pandas as pd
    import numpy as np
    
    import json
    account_api=json.loads(os.environ['BOT_ACCOUNT'])['OKX_MAIN']
    spot_client =OkxSpotSdk( {
        'api_key': account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'passphrase': account_api['PASSPHRASE']
        }
        )
    a=spot_client.total_assets()
    # print (a)
    # print (spot_client.get_market_trades("BTCUSDT"))
    # orderbook=spot_client.get_orderbook("BTCUSDT")
    
    # print (orderbook)