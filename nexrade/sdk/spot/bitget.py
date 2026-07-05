import inspect
import os
import sys
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import requests
from time import sleep
from typing import Any, Dict
from datetime import datetime,timedelta
from nexrade.sdk.base import Base
import re
import random
from nexrade.api.bitget import BitgetSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
EXCHANGE=os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '1h', '4h': '4h', '6h': '6h', '12h': '12h',
    '1d': '1day', '3d': '3day', '1w': '1week', '1M': '1M',
}

class BitgetSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug',False)
        self.timeout= config.get('timeout', 10)
        self.logger= config.get('logger')
        self.proxies= config.get('proxies',{})
        self.scraping  = config.get('scraping',requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
        self.redis_cache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting',self.error_waiting)
        self.handle_error = config.get('handle_error',None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
        self.testnet = config.get('testnet', False) 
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
            'get_all_orders': 60,
            'get_open_orders': 10,
            'get_order' : 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.session_unauth = BitgetSpotApi("","","",self.timeout,scraping=self.scraping,save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BitgetSpotApi(self.api_key,self.secret,self.passphrase,self.timeout,proxies=self.proxies,save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details == True:
            self.symbol_details = self.get_precision()


    def is_success(self,json):
        if json == None:
            return False
        if 'code' in json:
            if json['code'] =='00000':
                return True
        return False
    
    def log(self, message=""):
        """Short function for logging or printing messages."""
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
        if func=='get_price':
            return 0
        elif func=='get_bid_ask':
            return 0,0
        elif func=='place_order':
            
            if "43009" in str(error):
                return self.skip_message
            if "43001" in str(error):
                return self.skip_message
            if "41114" in str(error):
                return self.skip_message
            if "41113" in str(error):
                return self.skip_message
            if "43115" in str(error):
                return self.skip_message
            if "45110" in str(error):
                return self.skip_message
            if "43012" in str(error):
                return self.skip_message
            if "40808" in str(error):
                return self.skip_message
            if "41103" in str(error):
                return self.skip_message
            if "43119" in str(error):
                return self.skip_message
            if "43113" in str(error):
                return self.skip_message
            if "43008" in str(error):
                return self.skip_message
         
        elif func=='get_my_trades':
            None
        elif func=='get_market_trades':
            None
        elif func=='get_klines':
            if "40309" in str(error):
                return self.skip_message
        elif func=='get_history_fills':
            if "40309" in str(error):
                return self.skip_message
            if "40034" in str(error):
                return self.skip_message
        elif func=='get_symbol_details':
            None
        elif func=='get_tickers':
            if 'Connection broken' in str(error):
                return self.skip_message
            None
        elif func=='get_account_wallet':
            None
        elif func=='get_balance':
            return 0,0
        elif func=='cancel_order':
            if "43001" in str(error):
                return self.skip_message
        elif func=='cancel_orders':
            if "43001" in str(error):
                return self.skip_message

        elif func=='get_order':
            None
        elif func=='get_open_orders':
            None
        elif func=='get_history_orders':
            None
        elif func=='batch_place_orders':
            if "43001" in str(error):
                return self.skip_message
        if self.debug == False:
            sleep(random.randint(self.error_waiting, self.error_waiting*2))
        return self.error_message
    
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
            params={'symbol':symbol}
            response=self.session_unauth.spot_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
            if response['data']['asks'] == [] or response['data']['bids'] == []:
                return 0, 0
                
            bid = float(response['data']['bids'][0][0])
            ask = float(response['data']['asks'][0][0])
            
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

    def get_orderbook(self,symbol,limit=150,type='step0',delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.ORDERBOOK,self._cache_key(),symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params={'symbol':symbol,'type':type,'limit':limit}
            response=self.session_unauth.spot_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.ORDERBOOK,self._cache_key(),symbol,response,30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': symbol, 'type': 'step0', 'limit': limit}
            response = self.session_unauth.spot_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            bids = sorted([[float(p), float(q)] for p, q in response['data']['bids']], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(p), float(q)] for p, q in response['data']['asks']], key=lambda x: x[0])
            return {"bids": bids, "asks": asks}
        except Exception as e:
            return self.log_error(e)

    def get_price(self,symbol,is_ask=True,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cache_dict=self.redis_cache.get_data(self.redis_cache.BEST_PRICE,self._cache_key(),symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                # Validate cached values
                if bid == '' or ask == '':
                    return 0
                if float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            params={'symbol':symbol}
            response=self.session_unauth.spot_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)   
           
            if response['data']['asks'] == [] or response['data']['bids'] == []:
                return 0
                
            bid = float(response['data']['bids'][0][0])
            ask = float(response['data']['asks'][0][0])
            
            if bid >= ask:
                return 0
            self.redis_cache.save_data(self.redis_cache.BEST_PRICE,self._cache_key(),symbol,{"bid": bid, "ask": ask},30)
            if is_ask:
                return ask
            else:
                return bid
        except Exception as e:
            return self.log_error(e)
     

    def place_order(self,symbol,size,price,side,orderType='limit',force='gtc',client_oid=''):
        try: 
            params = {
                "symbol": symbol,
                "size": common.float_to_str(size),
                "side": side.lower(),
                "price":common.float_to_str(price),
                "clientOid":client_oid,
                "orderType": orderType,
                'force': force,
            }
            # respon=self.order.orders(symbol,quantity,side.lower(),"limit","normal",price,orderLinkId)
            response=self.session_auth.spot_place_order(params)
            if self.is_success(response):
                return response 
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_market_trades(self,symbol,limit=100,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.MY_TRADES,self._cache_key(),symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params={'symbol':symbol,'limit':limit}
            response=self.session_unauth.spot_recent_fills(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.MY_TRADES,self._cache_key(),symbol,response,30)
            return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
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
            # Unwrap Bitget's `{'code': '00000', 'data': [...]}` envelope
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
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

    def get_market_trades_old(self,symbol,limit=1000,idLessThan=None,startTime=None,endTime=None,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.MARKET_TRADES,self._cache_key(),symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params={'symbol':symbol,'limit':limit,'idLessThan':idLessThan,'startTime':startTime,'endTime':endTime}
            response=self.session_unauth.spot_market_fills(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.MARKET_TRADES,self._cache_key(),symbol,response,30)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)


    def get_klines(self,symbol,timeframe,start_time,end_time,limit=200):
        try:
            params = {
                "symbol": symbol,
                "granularity": timeframe,
                "startTime": str(start_time),
                "endTime": str(end_time),
                'limit':str(limit),
            }
            response = self.session_unauth.spot_candles(params)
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

            params = {
                "symbol": symbol,
                "granularity": native_tf,
                "limit": str(limit),
            }
            if start_ms:
                params["startTime"] = str(start_ms)
            if end_ms:
                params["endTime"] = str(end_ms)

            response = self.session_unauth.spot_candles(params)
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
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

   
    def get_symbol_details(self,delay=-1):
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS,self._cache_key(),"")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response=self.session_auth.spot_symbols(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS,self._cache_key(),"",response,9999)
            return response
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    
    def get_precision(self,symbol=None,delay=999):
        def _process_symbol_info(info):
            return {
                    'mintradeAmount':float(info['minTradeUSDT']),
                    "mintradingQty": float(info['minTradeAmount']),
                    'minStepQty':common.format_decimal_price(float(info['quantityPrecision'])),
                    'minStepPrice':common.format_decimal_price(float(info['pricePrecision'])),
                    'qtyPrecision':int(info['quantityPrecision']),
                    'pricePrecision':int(info['pricePrecision']), 
            }
        symbol_details=self.get_symbol_details(999)
        config={}
        if self.is_success(symbol_details):
            if symbol is None:
                for info in symbol_details['data']:
                    config[info['symbol']] = _process_symbol_info(info) 
            else:
                for info in symbol_details['data']:
                    if info['symbol'] == symbol:
                        config[info['symbol']] =_process_symbol_info(info)
                        return config
        return config
    
    def get_tickers(self,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.TICKER,self._cache_key(),"")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}

            response = self.session_unauth.spot_tickers(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(self.redis_cache.TICKER,self._cache_key(),"",response,9999)
            return response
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

    def get_account_wallet(self,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay >0 :
            cacheDict=self.redis_cache.get_data(self.redis_cache.WALLET,self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                "productType": "USDT-FUTURES",
            }
            response=self.session_auth.spot_account_assets(params)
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
            cache_dict=self.redis_cache.get_data(self.redis_cache.BALANCE,self._cache_key(),self._user_key(token))
            if self._is_cache_valid(cache_dict, delay):
                return float(cache_dict['value']['balance']), float(cache_dict['value']['available'])
        try:
            response=self.get_account_wallet(delay)
            if self.is_success(response):
                for item in response['data']:
                    if item['coin'] ==token:
                        result=(float(item['available'])+float(item['frozen'])),float(item['available'])
                        # FIX: Use _user_key() to scope cache per account
                        self.redis_cache.save_data(self.redis_cache.BALANCE,self._cache_key(),self._user_key(token),{'balance': result[0], 'available': result[1]},100)
                        return result
                return 0,0
            raise Exception(response)

        except Exception as e:
            return self.log_error(e)
    
    def cancel_order(self,symbol,orderId,clientOid):
        try:
            params = {
                "symbol": symbol,
            }
            if orderId!=None:
                params['orderId']=str(orderId)
            elif orderId!=None:
                params['clientOid']=str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            placeOrder=self.session_auth.spot_cancel_order(params)
            if self.is_success(placeOrder):
                return placeOrder
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def cancel_orders(self,symbol,orderId=[],clientOid=[],batchMode='single'):
        try:
            if len(orderId)>0:
                orderIdList = [{"orderId": str(id),"symbol":symbol} for id in orderId]
            elif len(clientOid)>0:
                orderIdList = [{"orderId": str(id),"symbol":symbol} for id in clientOid]
            else:
                raise Exception("Null Id and Oid")
            params={'symbol':symbol,'orderList':orderIdList,'batchMode':batchMode}
            #    arrayOrder=[]
            # for id in orderIds:
            #     arrayOrder.append({"orderId":id})
            # params={}
            # params['symbol']=symbol
            # params['orderList']=arrayOrder
            response=self.session_auth.spot_batch_cancel_order(params)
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
            if orderId != None or clientOid!= None:
                cacheDict=self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId or clientOid) )
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {}
            if orderId!=None:
                params['orderId']=str(orderId)
            elif clientOid!=None:
                params['clientOid']=str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response=self.session_auth.spot_order_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL,self._cache_key(),self._user_key(orderId or clientOid),response,9999)
                return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def get_open_orders(self,symbol=None,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.OPEN_ORDER,self._cache_key(),self._user_key(symbol or "all"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['symbol']=symbol
            response=self.session_auth.spot_unfilled_orders(params)
            # self.log(response)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.OPEN_ORDER,self._cache_key(),self._user_key(symbol or "all"),response,9999)
                return response
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    
    def get_all_orders(self,delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay>0:
            cacheDict=self.redis_cache.get_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key("all"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        id_less= None
        try:
            params = {
                "limit":1000
            }
            merge_all_order = {'code': '00000', 'msg': 'success', 'requestTime': 1761043227953, 'data':[]}
            while True:
                if id_less:
                    params['idLessThan']=id_less
                all_orders=self.session_auth.spot_unfilled_orders(params)
                if not self.is_success(all_orders):
                    # Log error or handle failure
                    break
                merge_all_order['data'].extend(all_orders['data'])
                # Check if we've received all orders
                if len(all_orders['data']) < 100:  # Or use your limit value
                    # print (f"MERGE {len(merge_all_order['data'])}")
                    merge_all_order['requestTime'] = all_orders['requestTime']
                    break
                # Set next page cursor
                id_less = all_orders['data'][-1]['orderId']
                sleep(0.5)

            if self.is_success(merge_all_order):
                self.redis_cache.save_data(self.redis_cache.ALL_ORDER,self._cache_key(),self._user_key("all"),merge_all_order,9999)
                return merge_all_order
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def get_history_orders(self,symbol,start_time,end_time,limit=100):
        try:
            params={'startTime':start_time,'endTime':end_time,'limit':limit}
            if symbol:
                params['symbol']=symbol
            response=self.session_auth.spot_history_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
        
    def get_my_trades(self,symbol,startTime,endTime,limit=100):
        try:
            params={'symbol':symbol,'startTime':startTime,'endTime':endTime,'limit':limit}
            response=self.session_auth.spot_fills(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def batch_place_orders(self,symbol,orderList,batchMode='single'):
        try:
            params={'symbol':symbol,'orderList':orderList,'batchMode':batchMode}
            response=self.session_auth.spot_batch_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)
    
    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"  
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"
    def open_buy(self,symbol,qty,pricePrecision,bid_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if bid_price==0:
                bid_price=self.get_price(symbol,False)
            if bid_price ==0:
                sleep(0.5)
                continue
            bid_price=common.update_precision(float(bid_price),pricePrecision)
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
            count_same_price=0
            for singleOrder in all_order['data']:
                if singleOrder['symbol']  not in [symbol]:
                    continue
                if float(singleOrder['priceAvg'])==float(ask_price):
                    count_same_price += 1
                    # return
            if count_same_price ==1:
                return self.skip_message
              
            self.cancel_side_orders(symbol,"SELL",0,skip_text_id,all_order)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,ask_price,"SELL",client_oid=client_oid)
            sleep(1)
        return placeOrder

    def open_buy_skip_existing(self,symbol,qty,price_precision,bid_price=0,client_oid=None,skip_text_id=None):
        placeOrder = self.error_message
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
            for singleOrder in all_order['data']:
                if singleOrder['symbol']  not in [symbol]:
                    continue
                if float(singleOrder['priceAvg'])==float(bid_price):
                    countSamePrice=countSamePrice+1
            if countSamePrice ==1:
                return self.skip_message
            self.cancel_side_orders(symbol,"BUY",0,skip_text_id,all_order)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            placeOrder =self.place_order(symbol,qty,bid_price,"BUY",client_oid=client_oid)
            sleep(1)
        return placeOrder
    
    def cancel_side_orders(self,symbol,side="BUY",skip_price=0,skip_text_id=None,all_order={}):
        if all_order=={}:
            all_order = self.get_all_orders()
        if not self.is_success(all_order):
            sleep(0.5)
            return self.skip_message
        # self.log(all_order)
        orders_id= [] 
        count_same_price=0
        for singleOrder in all_order['data']:
            if singleOrder['symbol'] not in [symbol]:
                continue
            if singleOrder['side'].upper() !=side.upper():
                continue
            if  skip_text_id !=  None:
                if  skip_text_id in str(singleOrder['clientOid']):
                    continue
            if float(singleOrder['priceAvg'])==skip_price and count_same_price==0:
                count_same_price=count_same_price+1
                continue
            orders_id.append(singleOrder['orderId'])
        if orders_id!=[]:
            cancel_status= self.error_message
            while cancel_status == self.error_message:
                cancel_status=self.cancel_orders(symbol,orders_id[:5])
                sleep(1)
    
    def total_assets(self,skip_token=[]):
        total=0
        usdt=0
        assets={}
        delist ={}
        balances= self.get_account_wallet()
        ticker = self.get_tickers()
        prices ={}

        if not self.is_success(ticker) or not self.is_success(balances):
            return total, usdt, assets

        for item in ticker['data']:
            prices[item['symbol']]=float(item['lastPr'])
    
        for item in balances['data']:
            if item['coin'] in skip_token:
                continue
            locked=float(item['frozen'])
            free=float(item['available'])
            balance=locked+free
            if balance ==0:
                continue
            if item['coin'] =='USDT':
                total+=balance
                usdt= free
            else:
                symbol=item['coin']+'USDT'
                price=prices.get(symbol,0)
                amount = price * balance
                assets[item['coin']] =  [amount,free,locked]
                total += amount
             
        return total,usdt,assets
    
    def transfer_currency(self,currency,fromType,toType,amount):
        try:
            params={
                'coin': currency,
                'fromType': fromType,
                'toType': toType,
                'amount': common.float_to_str(amount)
            }
            response=self.session_auth.spot_transfer(params)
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
    
    # bitget_future=BitgetFutureSdk(
    #     {
    #         'api_key':  os.environ.get('API_KEY_FUTURE_BITGET_MAIN'),
    #         'secret': os.environ.get('API_SECRET_FUTURE_BITGET_MAIN'),
    #         'passphrase': os.environ.get('PASSPHRASE_FUTURE_BITGET_MAIN'),
    #         'debug': True,
    #     }
    # )
    # # print (bitget_future.get_account_wallet(0))
    def find_orders_with_same_symbol_and_price(orders):
        # Create dictionary to group orders by symbol and price
        grouped_orders = {}
        
        for order in orders:
            symbol = order.get('symbol')
            price = order.get('priceAvg')
            
            if symbol and price:  # Ensure both symbol and price exist
                key = (symbol, price)
                
                if key not in grouped_orders:
                    grouped_orders[key] = []
                    
                grouped_orders[key].append(order)
        
        # Filter groups that have more than one order
        same_symbol_price_groups = {k: v for k, v in grouped_orders.items() if len(v) > 1}
        
        return same_symbol_price_groups

    def print_same_symbol_price_orders(orders):
        same_symbol_price_groups = find_orders_with_same_symbol_and_price(orders)
        
        if not same_symbol_price_groups:
            print("No orders with the same symbol and price found.")
            return
        
        print(f"Found {len(same_symbol_price_groups)} groups of orders with the same symbol and price:")
        print("=" * 80)
        
        for (symbol, price), order_group in same_symbol_price_groups.items():
            print(f"\nSymbol: {symbol}, Price: {price}")
            print("-" * 60)
            
            for i, order in enumerate(order_group, 1):
                print(f"Order {i}:")
                print(f"  Order ID: {order.get('orderId')}")
                print(f"  Client OID: {order.get('clientOid')}")
                print(f"  Size: {order.get('size')}")
                print(f"  Price: {order.get('priceAvg')}")
                print(f"  Side: {order.get('side')}")
                print(f"  Status: {order.get('status')}")
                print(f"  Created Time: {datetime.fromtimestamp((int(order.get('cTime')))/1000)}")
            
            print("-" * 60)
    print ("SUB ACCOUNT")
    import json
    account_api=json.loads(os.environ['BOT_ACCOUNT'])['BITGET_MAIN']
    spot=BitgetSpotSdk(
        {
            'api_key': account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'passphrase': account_api['PASSPHRASE'],
            'debug': True,
        }
    )
    a=spot.total_assets()
    print(a)
    # print (spot.get_currencies())

    # print (a)
    # a=spot.get_open_orders("AQTUSDT",0)
    # print (a)
    # print(spot.open_buy_skip_existing('NODEUSDT',50,5))
    # a= ()

    id_less= None
    # merge_all_order=
    merge_all_order ={'code': '00000', 'ret_msg': 'OK', 'data': [], 'ext_code': '', 'ext_info': None, 'time_now': '1669355151.347004'}

    while True:
        break
        if spot.is_success(all_orders):
            print (len(all_orders['data']))
            merge_all_order['data'] = merge_all_order['data']+all_orders['data']
            if (len(all_orders['data']))<100:
                break
            id_less=all_orders['data'][-1]['orderId']
            print (all_orders['data'][-1]['orderId'])
            # print (all_orders['data'][0]['orderId'])
        sleep(1)
    g=spot.get_all_orders(0)
    # print (g)
    # print_same_symbol_price_orders(g['data'])
    # for item in merge_all_order['data']:
    #     print (item)
    
    raise
    print (len(a['data']))
    # raise
    for order in a['data']:
        print (order)
        print (order['orderId'])
    # print (spot.get_precision())
    # print (spot.get_precision("BTCUSDT"))
    raise
    # print (spot.get_account_wallet())
    # price=spot.get_balance("CAPS")
    # print (price)

    # raise
    # b= float(spot.get_price('WILDUSDT',False))
    # print (b)
    # raise
    # a=float(spot.get_price('ARCAUSDT',True))
    
    # a=spot.get_tickers()
    # a=spot.total_assets()
    # print (a)
    for item in a['data']:
        # print (item)
        print (f'{item['clientOid']} price: {float(item['priceAvg'])} amount:{float(item['priceAvg'])*float(item['size'])} at {datetime.fromtimestamp(float(item['uTime']) / 1000)}')
    
    print ("MAIN ACCOUNT")
    account_api=json.loads(os.environ['BOT_ACCOUNT'])['BITGET_MAIN_TEST']
    spot=BitgetSpotSdk(
        {
            'api_key': account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'passphrase': account_api['PASSPHRASE'],
            'debug': True,
        }
    )

    for item in a['data']:
        print (f'{item['clientOid']} side: {item['side']}price: {float(item['priceAvg'])} amount:{float(item['priceAvg'])*float(item['size'])} at {datetime.fromtimestamp(float(item['uTime']) / 1000)}')
    
    # tickers=spot.get_tickers()
    # market_summary =analyze.analyze_market_summary(tickers['data'])
    # print (market_summary)
    # print (a)
    # orderStatus = bitget_future.get_order("MOCAUSDT", "1255449554497187850")
    # print(orderStatus)
    raise
