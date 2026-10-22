import inspect
import json
import orjson
import os
import sys


import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from time import sleep
from typing import Any, Dict
from datetime import datetime,timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
import re
import random
from nexrade.api.gate import GateSpotApi,GateDeliveryApi
from nexrade.utils import common
# from utils.database import Database
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
EXCHANGE=os.path.splitext(os.path.basename(__file__))[0]

class GateDeliverySdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')

        self.debug = config.get('debug',False)
        self.timeout= config.get('timeout', 10)
        self.database_url= config.get('database_url', "")
        self.logger= config.get('logger')
        self.redis_index = config.get('redis_index', 0)
        self.proxies= config.get('proxies',{})
        self.scraping = config.get('scraping',requests)
        self.handle_error = config.get('handle_error',None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self._delays={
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
            'get_order' : 30,
            'get_history_orders': 100,
            'total_assets': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'DELIVERY'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = GateDeliveryApi("","",self.timeout,scraping=self.scraping)
        self.session_auth = GateDeliveryApi(self.api_key,self.secret,self.timeout,proxies=self.proxies)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self,json):
        # Gate.io specific success checks
        if isinstance(json, dict):
            # Any ``label`` key is an error envelope. The full set of Gate.io
            # error labels is documented at
            # https://www.gate.io/docs/developers/apiv4/#error-codes
            if 'label' in json:
                return False
            # Most successful responses are dicts without error fields
            return True

        # Handle list responses (orders, positions, etc.)
        if isinstance(json, list):
            # Empty lists are still successful responses
            return True

        # For backward compatibility with other exchanges
        if 'bids' in json and 'asks' in json:
            return len(json['bids']) > 0
        if isinstance(json, list) and len(json) > 0:
            if 'create_time' in json[0]:
                return True
            if len(json[0]) == 8:  # kline
                return True
            if 'id' in json[0]:  # symbol_detail
                return True
            if 'currency_pair' in json[0]:  # ticker
                return True

        return False


    def log(self, message=""):
        """Short function for logging or printing messages."""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _default_handle_error(self,func,error,*args, **kwargs):
        venue = f"{getattr(self, 'exchange', '')}-{getattr(self, 'market_type', '')}"
        mess =f"*ERROR* {func} | {venue} | {error} {kwargs} {args}"
        self.log(mess)
        if func=='get_price':
            return 0
        elif func=='get_bid_ask':
            return 0,0
        elif func=='place_order':
            err = str(error).lower()
            if "BALANCE_NOT_ENOUGH" in str(error):
                return self.skip_message
            if "INVALID_PARAM_VALUE" in str(error):
                return self.skip_message
            if "The minimum is 1 USDT" in str(error):
                return self.skip_message
            if "invalid size with close-order" in str(error):
                return self.skip_message
            if "Insufficient" in str(error) or "balance" in err:
                return self.skip_message
            if "No position" in str(error) or "position is available" in str(error):
                return self.skip_message
            if "minimum" in err:
                return self.skip_message
            if "leverage" in err:
                return self.skip_message
        elif func=='get_my_trades':
            None
        elif func=='get_market_trades':
            None
        elif func=='get_klines':
            None
        elif func=='get_symbol_details':
            None
        elif func=='get_tickers':
            None
        elif func=='get_account_wallet':
            None
        elif func=='get_balance':
            None
        elif func=='cancel_order':
            if "Order not found" in str(error):
                return self.skip_message
        elif func=='cancel_orders':
            if "Order not found" in str(error):
                return self.skip_message
        elif func=='get_order':
            None
        elif func=='get_open_orders':
            None
        elif func=='get_history_orders':
            None
        elif func=='batch_place_orders':
            None

        # Error internet should sleep
        if self.debug == False:
            sleep(random.randint(self.error_waiting, self.error_waiting*2))
        return self.error_message

    def my_position(self,delay=-1):
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.MY_POSITION,self._cache_key(),self._user_key(''))
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            # Gate.io returns all positions in one call
            response=self.session_auth.list_positions()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION,self._cache_key(),self._user_key(''),response,30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self,symbol,limit=150,precision='step0',delay=-1):
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.ORDERBOOK,self._cache_key(),symbol)
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return cacheDict['value']
        try:
            # Gate.io uses contract parameter and limit for orderbook
            params = {'contract': symbol, 'limit': limit}
            response=self.session_unauth.get_order_book(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK,self._cache_key(),symbol,response,30)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def get_orderbook_normalize(self, symbol, limit=20):
        """Canonical-shape orderbook: {"bids": [[p, q], ...], "asks": [[p, q], ...]}."""
        try:
            params = {'contract': symbol, 'limit': limit}
            response = self.session_unauth.get_order_book(params)
            if not self.is_success(response):
                return self.error_message
            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])
            bids = sorted(
                [[float(b['p']), float(b['s'])] for b in raw_bids],
                key=lambda x: x[0], reverse=True,
            )[:limit]
            asks = sorted(
                [[float(a['p']), float(a['s'])] for a in raw_asks],
                key=lambda x: x[0],
            )[:limit]
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self,symbol,limit=100,delay=-1):
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.MARKET_TRADES,self._cache_key(),symbol)
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return cacheDict['value']
        try:
            # Gate.io get_trades takes a params dict (not positional args).
            # Passing ``limit=`` as a kwarg raises
            # ``got an unexpected keyword argument 'limit'`` and the SDK
            # silently returns the error_message sentinel — the caller
            # sees an empty list and the live tape is invisible.
            response = self.session_unauth.get_trades({
                'contract': symbol,
                'limit': limit,
            })
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES,self._cache_key(),symbol,response,60)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message


    def get_price(self,symbol,is_ask=True,delay=-1):
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.BEST_PRICE,self._cache_key(),symbol)
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] =='':
                        return 0
                    if float(cacheDict['value']['bid'])>float(cacheDict['value']['ask']):
                        return 0
                    if is_ask:
                        return float(cacheDict['value']['ask'])
                    else:
                        return float(cacheDict['value']['bid'])
        try:
            # Gate.io ticker returns last price, but we need orderbook for bid/ask
            params = {'contract': symbol, 'limit': 10}
            response=self.session_unauth.get_order_book(params)
            if self.is_success(response):
                if not response.get('asks') or not response.get('bids'):
                    return 0
                if len(response['asks'][0]['p']) == 0 or len(response['bids'][0]['p']) == 0:
                    return 0
                bid=float(response['bids'][0]['p'])
                ask=float(response['asks'][0]['p'])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE,self._cache_key(),symbol,{"bid": bid, "ask": ask},30)
                if is_ask:
                    return ask
                else:
                    return bid
        except Exception as e:
            return self.log_error(e)
        return 0

    def get_market_trades_normalize(self, symbol, limit=500):
        """Canonical market-trades shape: [{price, quantity, timestamp, is_buyer_maker}, ...].

        Gate.io delivery uses signed `size` (positive=buy, negative=sell).
        """
        try:
            trades = self.get_market_trades(symbol, limit)
            if not self.is_success(trades) or not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    timestamp = float(trade.get('create_time_ms', trade.get('create_time', 0)))
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp *= 1000
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': abs(float(trade.get('size', 0))),
                        'timestamp': int(timestamp),
                        'is_buyer_maker': trade.get('side', '').lower() == 'sell',
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            self.log_error(e)
            return []

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field canonical kline shape consumed by nexrade.indicators.

        Gate.io delivery returns each kline as a dict with keys
        ``{t, o, h, l, c, v}`` (newer endpoints) or as a positional array
        ``[ts, o, h, l, c, vol, ...]`` (legacy endpoints). We accept both.

        Gate.io delivery's ``interval`` parameter accepts ``1m``, ``5m``,
        ``15m``, ``30m``, ``1h``, ``4h``, ``1d``, ``7d`` — NOT minute-
        only or ``Nm``-style. Hour/day timeframes are already in canonical
        form (``1h``, ``1d``, ``7d``) and must not be re-formatted.
        """
        try:
            timeframe_map = {
                '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
                '1h': '1h', '4h': '4h', '8h': '8h',
                '1d': '1d', '7d': '7d',
            }
            if timeframe not in timeframe_map:
                return self.error_message
            # Granularity in minutes — used to compute the rolling window.
            granularity_minutes = {
                '1m': 1, '5m': 5, '15m': 15, '30m': 30,
                '1h': 60, '4h': 240, '8h': 480,
                '1d': 1440, '7d': 10080,
            }
            start_ms = self._to_ms(start_time) or int(datetime.now().timestamp() * 1000) - granularity_minutes[timeframe] * 60 * 1000 * int(limit)
            end_ms = self._to_ms(end_time) or int(datetime.now().timestamp() * 1000)
            params = {
                'contract': symbol,
                'interval': timeframe_map[timeframe],
                'from_time': int(start_ms / 1000),
                'to_time': int(end_ms / 1000),
            }
            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message
            normalized = []
            for c in response:
                if isinstance(c, dict):
                    # Newer endpoint shape: {t, o, h, l, c, v}.
                    if 't' not in c or 'o' not in c:
                        continue
                    ts = int(c.get('t', 0))
                    if ts < 10 ** 11:
                        ts *= 1000
                    normalized.append([
                        ts,
                        float(c.get('o', 0)),
                        float(c.get('h', 0)),
                        float(c.get('l', 0)),
                        float(c.get('c', 0)),
                        float(c.get('v', 0)),
                        float(c.get('a', c.get('amount', 0)) or 0),
                        0,
                    ])
                elif isinstance(c, list) and len(c) >= 6:
                    # Legacy shape: [ts, o, h, l, c, vol, ...]
                    ts = int(c[0])
                    if ts < 10 ** 11:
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

    def get_tickers_normalize(self, delay=-1):
        """Unified nexrade ticker schema for Gate.io delivery contracts."""
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                symbol = r.get('contract')
                if symbol:
                    r = {**r, 'symbol': self.clean_symbol(symbol)}
                # Gate already returns change_percentage as a percent value
                # (e.g. "-1.44" = -1.44%); previously rescaled ×100, inflating
                # the change 100x.
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol', 'contract'),
                    vol_keys=('volume', 'volume_24h_base', 'volume_24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'volume_24h_quote', 'qv'),
                    change_pct_keys=('change_percentage', 'priceChangePercent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            self.log_error(e)
            return []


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
            return f"t-{cleaned_strategy}{random_suffix}"[:29]  # Max 30 chars

        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"t-{cleaned_symbol}{random_suffix}"[:29]  # Max 30 chars
    '''Support hedge-mode'''
    def place_order(self,symbol,size,price,side,reduce,force='post_only',orderType='limit',marginMode='crossed',clientOid=None):

        try:
            # Gate.io uses different parameter mapping
            # size: positive for buy, negative for sell
            if side.lower() == 'sell':
                order_size = -abs(int(size))
            else:
                order_size = abs(int(size))

            # Convert time in force
            tif_map = {
                'post_only': 'gtc',
                'gtc': 'gtc',
                'ioc': 'ioc',
                'fok': 'fok'
            }
            tif = tif_map.get(force, 'gtc')

            # Set client OID
            if clientOid is None:
                clientOid=self.create_client_oid(symbol)

            # Gate.io uses create_order method
            params = {
                'contract': symbol,
                'size': order_size,
                'tif': tif,
                'text': clientOid,
                'is_reduce_only': reduce,
                'is_close': reduce
            }
            if orderType == 'limit':
                params['price'] = str(price)
            print (params)
            response = self.session_auth.create_order(params)

            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            # Handle common errors
            return self.log_error(e)


    def get_order(self,symbol,orderId=None,clientOid=None,delay=-1):
        if delay>0:
            if orderId != None or clientOid!= None:
                cacheDict=self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId or clientOid) )
                if cacheDict and 'timestamp' in cacheDict:
                    if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                       return cacheDict['value']
        try:
            if orderId is not None:
                response=self.session_auth.get_order(str(orderId))
            else:
                raise Exception("Order ID required for Gate.io")
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId),response,300)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def get_pending_orders(self,symbol,delay=-1):
            if delay>0:
                cacheDict=self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS,self._cache_key(),symbol)
                if cacheDict and 'timestamp' in cacheDict:
                    if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                        return cacheDict['value']
            try:
                params={
                    'contract':symbol,
                    'status':'open',
                    'limit': '100'
                }
                response=self.session_auth.list_orders(params)
                if self.is_success(response):
                    self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS,self._cache_key(),symbol,response,60)
                    return response
            except Exception as e:
                return self.log_error(e)
            return self.error_message

    def cancel_orders(self,symbol,orderId=[],clientOid=[]):
        try:
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")

            results = []

            if len(orderId) > 0:
                for oid in orderId:
                    result = self.session_auth.cancel_order(str(oid))
                    results.append(result)
            else:
                raise Exception("Gate.io cancel by clientOid not supported")

            # Return success if at least one cancellation succeeded
            for result in results:
                if self.is_success(result):
                    return {'code': '200000', 'data': results}

            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, params=None):
        """Cancel all open orders (adapted for Gate)"""
        try:
            if params is None:
                params = {}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            self.log(f"⚠️ Error canceling orders: {e}")
            return self.error_message

    def set_leverage(self,symbol,leverage,is_closs=True):
        try:

            params={
                # 'leverage': leverage,
                'contract': symbol,

            }
            if is_closs:
                params['cross_leverage_limit']= leverage
                params['leverage'] = 0
            else:
                params['leverage']= leverage
            response = self.session_auth.update_position_leverage(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self,delay=-1):
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS,self._cache_key(),"")
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            response=self.session_unauth.get_contracts()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS,self._cache_key(),"",response,9999)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def get_tickers(self,delay=-1):
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.TICKER,self._cache_key(),"")
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            response = self.session_unauth.get_tickers()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER,self._cache_key(),"",response,9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_klines(self,symbol,timeframe,start_time,end_time,limit=200):
        try:
            # Convert timeframe string to minutes for Gate.io
            timeframe_map = {
                '1m': 1, '5m': 5, '15m': 15, '30m': 30,
                '1h': 60, '2h': 120, '4h': 240, '6h': 360, '8h': 480, '12h': 720,
                '1d': 1440, '1w': 10080
            }

            granularity = timeframe_map.get(timeframe, 1)

            # Convert timestamps to seconds (Gate.io expects seconds)
            from_time = int(start_time / 1000)
            to_time = int(end_time / 1000)

            # Gate.io API doesn't allow limit when from_time and to_time are specified
            # So we only pass limit if from_time and to_time are not provided
            # In our case, we always provide from_time and to_time, so we don't pass limit
            candlestick_params = {
                'contract': symbol,
                'interval': str(granularity) + 'm',  # Gate.io uses '5m', '1h', etc.
                'from_time': from_time,
                'to_time': to_time
            }

            # Only add limit if we're not using from_time/to_time (which we always are in this SDK)
            # limit is not added to avoid API error

            response = self.session_unauth.get_candlesticks(candlestick_params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def get_precision(self,symbol_details=None):
        if symbol_details is None:
            symbol_details=self.get_symbol_details(999)
        config={}
        if self.is_success(symbol_details):
            for info in symbol_details:
                symbol = info.get('name', info.get('symbol', ''))
                if 'FHE' in  symbol:
                    None

                # Gate.io uses different field names for delivery futures
                config[symbol]={
                    'minTradeUSDT': float(info.get('quanto_multiplier', 1))*float(info.get('index_price', 1)) ,
                    'minLever': int(info.get('leverage_min', 1)),
                    'maxLever': int(info.get('leverage_max', 100)),
                    'maxTradingQty': float(info.get('order_size_max', 1000000)),
                    'minStepQty': float(info.get('quanto_multiplier', 0.1)),
                    'minStepPrice': float(info.get('order_price_round', 0.1)),
                    'qtyPrecision': len(common.float_to_str(info.get('quanto_multiplier', '0.1')).split('.')[-1]),
                    'pricePrecision': len(common.float_to_str(info.get('order_price_round', '0.1')).split('.')[-1]),
                    'sizeMultiplier': float(info.get('quanto_multiplier', 1)),
                    'tickSize': float(info.get('tick_size', 0.1)),
                    'orderSizeMin': float(info.get('order_size_min', 1)),
                    'orderSizeMax': float(info.get('order_size_max', 1000000)),
                    'expire_time': info.get('expire_time', 0),  # Delivery futures expiration time
                    'settle_time': info.get('settle_time', 0),  # Settlement time
                    'is_settled': info.get('is_settled', False)  # Whether contract has settled
                }
        return config

    def get_account_wallet(self,delay=-1):
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.WALLET,self._cache_key(),self._user_key(''))
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            response=self.session_auth.get_account()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET,self._cache_key(),self._user_key(''),response,9999)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def loop_cancel(self,symbol, orderid):
            cancel_status= self.error_message
            while cancel_status == self.error_message:
                order=self.get_order(symbol,orderid)
                if self.is_success(order):
                    if order.get('status') == 'cancelled':
                        break
                cancel_status = self.cancel_orders(symbol, [orderid])
                if self.is_success(cancel_status):
                    break
                sleep(1)

    def cancel_side_orders(self,symbol,reduce=False,side='BUY',orders_id=[],skip_price=0,all_order={}):
        skipNewOrder=False
        if all_order=={}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id=[]
            # Gate.io returns list directly, not in 'entrustedList'
            if isinstance(all_order, list):
                orders = all_order
            elif  isinstance(all_order, list):
                orders = all_order
            else:
                orders = []

            for single_order in orders:
                # Gate.io: positive size = buy, negative size = sell
                order_size = single_order.get('size', 0)
                order_is_buy = order_size > 0
                order_side = 'BUY' if order_is_buy else 'SELL'
                order_reduce = single_order.get('is_reduce_only', False)

                if single_order.get('contract') != symbol:
                    continue
                if order_side.upper() != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if float(single_order.get('price', 0)) == skip_price:
                    continue
                orders_id.append(single_order.get('id'))
        if orders_id:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

    def loop_order_limit(self,symbol:str,qty:float,side:str,reduce:bool,price_precision:int,is_long:bool,temp_price=None):
        placeOrder = self.error_message
        currentPrice=0
        while placeOrder == self.error_message:
            currentPrice= self.get_price(symbol,reduce if is_long else not reduce )
            if currentPrice==0:
                sleep(0.5)
                continue
            currentPrice= common.compare_price(is_long,reduce,temp_price,currentPrice)
            currentPrice=common.update_precision(float(currentPrice),(price_precision))
            placeOrder = self.place_order(symbol,qty,currentPrice,side,reduce)
            sleep(1)
        return placeOrder

    def open_position_limit(self,symbol,qty,price_precision,price,is_long):
        side = "buy" if is_long else "sell"
        reduce =False
        placeOrder=self.loop_order_limit(symbol,qty,side,reduce,price_precision,is_long,price)
        orderStatus = self.error_message
        while True:
            if placeOrder==self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['open', 'finished']:
                    break
                elif status in ['cancelled']:
                    placeOrder=self.loop_order_limit(symbol,qty,side,reduce,price_precision,is_long,None)
        return orderStatus

    def close_position_limit(self,symbol,qty,price_precision,ask_price,is_long):
        side = "Buy" if is_long else "Sell" # bitget side reverse not like bybit
        reduce =True
        placeOrder=self.loop_order_limit(symbol,qty,side,reduce,price_precision,is_long,ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder==self.skip_message:
                break
            sleep(1)

            if self.is_success(placeOrder):
                orderStatus = self.get_order(symbol, placeOrder['id'])
                if self.is_success(orderStatus):
                    status = orderStatus.get('status', '')
                    if status in ['open', 'finished']:
                        break
                    elif status in ['cancelled']:
                        placeOrder=self.loop_order_limit(symbol,qty,side,reduce,price_precision,is_long,None)
        return orderStatus

    def modify_order(self,symbol,newPrice,newSize,orderId=None,clientOid=None,newClientOid=None):
        # Gate.io doesn't support order modification - cancel and recreate
        try:
            if not orderId:
                raise Exception("Order ID required for Gate.io")
            old_order = self.session_auth.get_order(str(orderId))
            if not self.is_success(old_order):
                return self.error_message
            cancel_result = self.session_auth.cancel_order(str(orderId))
            if not self.is_success(cancel_result):
                return self.error_message
            side = 'sell' if int(old_order.get('size', 0)) < 0 else 'buy'
            reduce = bool(old_order.get('is_reduce_only', False))
            tif = old_order.get('tif', 'gtc')
            return self.place_order(symbol,newSize,newPrice,side,reduce,tif,'limit',clientOid=newClientOid)
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self,symbol:str,qty:float,side:str,reduce:bool,price_precision:int,is_long:bool,is_market=True):
        placeOrder = self.error_message
        currentPrice=0
        time_in_force='post_only'
        is_ask= reduce if is_long else not reduce
        orderType='limit'
        if is_market:
            is_ask=not is_ask
            time_in_force="gtc"
            orderType='market'
        while placeOrder == self.error_message:
            currentPrice= self.get_price(symbol,is_ask)
            if currentPrice==0:
                sleep(0.4)
                continue
            currentPrice=common.update_precision(float(currentPrice),price_precision)
            placeOrder = self.place_order(symbol,qty,currentPrice,side,reduce,time_in_force,orderType)
            if placeOrder ==self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                # if placeOrder['result']['order_status']=='Cancelled':
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    def open_position_fill(self,symbol,qty,price_precision,is_long,is_market=True):
        side = "buy" if is_long else "sell"
        reduce =False
        placeOrder=self.loop_order_fill(symbol,qty,side,reduce,price_precision,is_long,is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder ==self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'finished':
                    return orderStatus
                elif status in ['cancelled']:
                    placeOrder=self.loop_order_fill(symbol,qty,side,reduce,price_precision,is_long,is_market)
                    continue
                tempPrice=self.get_price(symbol,is_ask)
                if tempPrice==0:
                    sleep(0.05)
                    continue
                if placeOrder.get('id') and float(tempPrice)!=float(orderStatus['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice),common.float_to_str(qty),placeOrder['id'],None,str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self,symbol,qty,price_precision,is_long,is_market=True):
        side = "Buy" if is_long else "Sell" # bitget side reverse not like bybit
        reduce =True
        placeOrder=self.loop_order_fill(symbol,qty,side,reduce,price_precision,is_long,is_market)
        orderStatus =self.error_message
        is_ask= reduce if is_long else not reduce
        is_ask= not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder==self.skip_message:
                break
            orderStatus = self.get_order(symbol, placeOrder['id'])
            if self.is_success(orderStatus):
                tempStatus = orderStatus.get('status', '')
                if tempStatus == 'finished':
                    break
                elif tempStatus in ['cancelled']:
                    placeOrder=self.loop_order_fill(symbol,qty,side,reduce,price_precision,is_long,is_market)
                    continue
                tempPrice=self.get_price(symbol,is_ask)
                if tempPrice==0:
                    sleep(0.4)
                    continue
                if placeOrder.get('id') and float(tempPrice)!=float(orderStatus['price']):
                    replaceOrder = self.modify_order(symbol, tempPrice,qty,placeOrder['id'],None,str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_settlement_history(self,symbol=None,limit=100,delay=-1):
        """Get delivery futures settlement history"""
        if delay >0 :
            cache_key = self._user_key(symbol) if symbol else self._user_key("all")
            cacheDict=self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION,self._cache_key(),cache_key)
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            params = {'limit': limit}
            if symbol:
                params['contract'] = symbol
            response = self.session_auth.get_settlements(params)
            if self.is_success(response):
                cache_key = self._user_key(symbol) if symbol else self._user_key("all")
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION,self._cache_key(),cache_key,response,9999)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message

    def get_historical_position(self,symbol=None,limit=100,delay=-1):
        if delay >0 :
            cache_key = self._user_key(symbol) if symbol else self._user_key("all")
            cacheDict=self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION,self._cache_key(),cache_key)
            if cacheDict and 'timestamp' in cacheDict:
                if cacheDict['timestamp']+timedelta(seconds=delay)>=datetime.now():
                    return (cacheDict['value'])
        try:
            params = {'limit': limit}
            if symbol:
                params['contract'] = symbol
            response = self.session_auth.get_position_close(params)
            if self.is_success(response):
                cache_key = self._user_key(symbol) if symbol else self._user_key("all")
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION,self._cache_key(),cache_key,response,9999)
                return response
        except Exception as e:
            return self.log_error(e)
        return self.error_message


if __name__ == "__main__":
    import env
   
    import time
    import pandas as pd
    import numpy as np
    from  utils import indicator
    
    account_api = orjson.loads(os.environ['NEXRADE_ACCOUNT'])['GATE_MAIN']
    # print (spot_client.get_precision("BTCUSDT"))
    spot_client =GateDeliverySdk({
        'api_key':  account_api['API_KEY'],
        'secret': account_api['API_SECRET'],
        'save_header': True
    })

    print (spot_client.get_account_wallet())
