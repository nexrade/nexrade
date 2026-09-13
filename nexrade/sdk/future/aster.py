import os
import sys
import requests
import time
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.aster import AsterFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
}


class AsterFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')      # User wallet address
        self.secret = config.get('secret')        # Signer wallet address
        self.passphrase = config.get('passphrase')  # Private key
        self.testnet = config.get('testnet', False)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)

        self._delays = {
            'get_bid_ask': 1, 'get_orderbook': 1, 'get_price': 1,
            'get_market_trades': 10, 'get_my_trades': 10, 'get_symbol_details': 10,
            'get_tickers': 10, 'get_precision': 10000, 'get_account_wallet': 100,
            'get_balance': 100, 'get_all_order': 100, 'get_open_orders': 10,
            'get_order': 30, 'get_history_orders': 100, 'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache: RedisCache = config.get('redis_cache', RedisCacheManager.get_instance(self.redis_index))

        self.session_unauth = AsterFutureApi("", "", "", self.timeout,
                                             scraping=self.scraping, testnet=self.testnet)
        self.session_auth = AsterFutureApi(self.api_key, self.secret, self.passphrase,
                                           self.timeout, proxies=self.proxies, testnet=self.testnet)

        if self.create_symbol_details:
            self.load_symbols()
        # Aster is a Binance-Futures-API clone with real account-level hedge
        # mode (POST /fapi/v3/positionSide/dual). Default to one-way, same
        # as nexrade's binance.py, unless the caller opts in.
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        """Check if API response is successful"""
        if not isinstance(json, dict):
            return True if isinstance(json, list) else False
        # Aster returns {"code": 200} for success
        if 'error' in json:
            return False
        if 'code' in json:
            return json.get('code') == 200 or json.get('code') == '200'
        # If no error/code, consider it success (for list responses)
        return True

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
        elif func == 'get_balance':
            return 0, 0
        elif func == 'place_order':
            if "insufficient" in str(error).lower():
                return self.skip_message
            if "position size" in str(error).lower():
                return self.skip_message
        elif func in ('cancel_order', 'cancel_orders'):
            if "not found" in str(error).lower():
                return self.skip_message

        if self.debug == False:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    def get_symbol_details(self, delay=-1):
        """Get exchange information (all symbols)"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_instruments_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Get precision details for all symbols.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def _process_symbol_info(item):
            # Get price precision
            price_precision = int(item.get('pricePrecision', 8))
            qty_precision = int(item.get('quantityPrecision', 8))

            # Get tick size from filters
            tick_size = 0.01
            min_qty = 0.001
            min_notional = 10.0

            filters = item.get('filters', [])
            for f in filters:
                if f.get('filterType') == 'PRICE_FILTER':
                    tick_size = float(f.get('tickSize', 0.01))
                elif f.get('filterType') == 'LOT_SIZE':
                    min_qty = float(f.get('minQty', 0.001))
                elif f.get('filterType') in ('MIN_NOTIONAL', 'NOTIONAL'):
                    # Binance-futures (and Aster, its clone) name the field
                    # `notional`; spot uses `minNotional`. Read both.
                    min_notional = float(f.get('notional', f.get('minNotional', 10.0)))

            return {
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': tick_size,
                'minStepQty': min_qty,
                'sizeMultiplier': min_qty,
                'mintradeUSDT': min_notional,
                'minLever': 1,
                'maxLever': 100,
                'maxtradingQty': None,
            }

        def _entries():
            for info in items:
                native = info.get('symbol', '')
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = [s for s in symbol_details.get('symbols', []) if isinstance(s, dict)]
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get current price (bid or ask) for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get('bids', [])
                asks = response.get('asks', [])

                bid = float(bids[0][0]) if bids else 0
                ask = float(asks[0][0]) if asks else 0

                if bid == 0 or ask == 0 or bid > ask:
                    return 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {'symbol': symbol, 'limit': 5}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bids = response.get('bids', [])
                asks = response.get('asks', [])

                bid = float(bids[0][0]) if bids else 0
                ask = float(asks[0][0]) if asks else 0

                if bid == 0 or ask == 0 or bid >= ask:
                    return 0, 0

                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                                         {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        """Get full orderbook for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Get normalized orderbook"""
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])

            bids = sorted([[float(b[0]), float(b[1])] for b in raw_bids],
                         key=lambda x: x[0], reverse=True)
            asks = sorted([[float(a[0]), float(a[1])] for a in raw_asks],
                         key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """Get all tickers"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        """Get normalized tickers for all symbols"""
        try:
            raw = self.get_tickers(delay)
            if not self.is_success(raw):
                return []
            
            records = raw if isinstance(raw, list) else []
            normalized = []
            for r in records:
                try:
                    normalized.append(self.normalize_ticker_record(r))
                except Exception:
                    continue
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=500, delay=-1):
        """Get recent market trades"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Get normalized market trades"""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            
            trades = response if isinstance(response, list) else []
            normalized = []
            for trade in trades[:limit]:
                try:
                    is_buyer_maker = trade.get('isBuyerMaker', False)
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', 0)),
                        'timestamp': int(trade.get('time', 0)),
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Get klines/candlestick data"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time) if start_time else None
            end_ms = self._to_ms(end_time) if end_time else None
            
            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': limit
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Get normalized klines"""
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time) if start_time else None
            end_ms = self._to_ms(end_time) if end_time else None
            
            params = {
                'symbol': symbol,
                'interval': native_tf,
                'limit': limit
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            
            candles = response if isinstance(response, list) else []
            normalized = []
            for c in candles:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),  # open
                    float(c[2]),  # high
                    float(c[3]),  # low
                    float(c[4]),  # close
                    float(c[5]),  # volume
                    float(c[7]) if len(c) > 7 else 0.0,  # quote volume
                    int(c[8]) if len(c) > 8 else 0  # trades count
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_account_wallet(self, delay=-1):
        """Get account wallet balance"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_wallet_balance(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        """Get all open positions"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_positions(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(raw)
            out = []
            for r in records:
                try:
                    rec = self.normalize_position_record(
                        r,
                        side_keys=('positionSide',),
                        side_map={'both': None, None: '', 'long': 'long', 'short': 'short'},
                        margin_mode_map={'crossed': 'cross'},
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        """Get historical position/PnL data"""
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': limit}
            if symbol:
                params['symbol'] = symbol
            if startTime:
                params['startTime'] = self._to_ms(startTime)
            if endTime:
                params['endTime'] = self._to_ms(endTime)
                
            response = self.session_auth.get_income(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        """Set leverage for a symbol"""
        try:
            params = {
                'symbol': symbol,
                'leverage': int(leverage)
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place a new order"""
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            side = side.upper()
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))

            # Map force to Aster time-in-force
            tif_map = {'post_only': 'GTX', 'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK'}
            tif = tif_map.get(force.lower(), 'GTC')

            params = {
                'symbol': symbol,
                'side': side,
                'type': orderType.upper(),
                'quantity': common.float_to_str(size),
                'timeInForce': tif,
                'newClientOrderId': clientOid
            }

            if orderType.lower() == 'limit':
                params['price'] = common.float_to_str(price)

            if hedged:
                # Aster is a Binance-Futures-API clone: positionSide (LONG/SHORT)
                # is required per-order in hedge mode via /fapi/v3/positionSide/dual,
                # and reduceOnly is rejected outright when positionSide is set.
                is_long_leg = (side == 'BUY') != reduce
                params['positionSide'] = 'LONG' if is_long_leg else 'SHORT'
            elif reduce:
                params['reduceOnly'] = 'true'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if "insufficient" in str(e).lower():
                return self.skip_message
            if "position size" in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        """Get open orders for a symbol"""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Get order details"""
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")
            
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel a single order"""
        try:
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['origClientOrderId'] = clientOid
            else:
                raise Exception("Need orderId or clientOid")
            
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            if "not found" in str(e).lower():
                return self.skip_message
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel all orders for a symbol"""
        try:
            params = {'symbol': symbol}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        """Cancel all orders across all symbols"""
        try:
            # Aster requires symbol, so get all open orders first
            all_symbols = set()
            positions = self.my_position(-1)
            if self.is_success(positions):
                for pos in (positions if isinstance(positions, list) else []):
                    symbol = pos.get('symbol')
                    if symbol:
                        all_symbols.add(symbol)
            
            # Cancel for each symbol
            results = []
            for symbol in all_symbols:
                result = self.cancel_orders(symbol)
                results.append(result)
            
            return {'status': 'ok', 'results': results}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Modify an existing order (cancel and recreate)"""
        try:
            # Aster doesn't have native modify, so cancel and recreate
            cancel_result = self.cancel_order(symbol, orderId, clientOid)
            if not self.is_success(cancel_result):
                return cancel_result
            
            # Get original order details
            order = self.get_order(symbol, orderId, clientOid, -1)
            if not self.is_success(order):
                return order
            
            side = order.get('side', 'BUY')
            reduce = order.get('reduceOnly', False)
            
            # Place new order
            return self.place_order(symbol, newSize, newPrice, side, reduce, clientOid=newClientOid)
        except Exception as e:
            return self.log_error(e)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
        """Place limit order with retry loop"""
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, reduce if is_long else not reduce)
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            sleep(1)
        return placeOrder

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        """Fill order with price chasing"""
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
            orderType = 'market'
        
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce, time_in_force, orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    def loop_cancel(self, symbol, orderid):
        """Cancel order with retry loop"""
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = order.get('status', '')
                if status in ['FILLED', 'CANCELED', 'REJECTED', 'EXPIRED']:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel orders on one side"""
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        
        orders_list = all_order if isinstance(all_order, list) else []
        
        if orders_id == [] or orders_id is None:
            orders_id = []
            for single_order in orders_list:
                order_symbol = single_order.get('symbol', '')
                order_side = single_order.get('side', '').upper()
                order_reduce = single_order.get('reduceOnly', False)
                order_price = float(single_order.get('price', 0))
                order_id = single_order.get('orderId')
                
                if order_symbol != symbol:
                    continue
                if order_side != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if order_price == skip_price:
                    continue
                orders_id.append(order_id)
        
        if orders_id != []:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
            sleep(1)

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        """Open position with limit order"""
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['FILLED', 'NEW', 'PARTIALLY_FILLED']:
                    break
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        """Close position with limit order"""
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status in ['FILLED', 'NEW', 'PARTIALLY_FILLED']:
                    break
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    @staticmethod
    def order_normalize(raw):
        """Normalize Aster order response to unified dict.

        Input:  flat dict {orderId, avgPrice, status, ...}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        if "orderId" not in raw:
            return None
        return {
            "orderId": raw.get("orderId"),
            "avgPrice": raw.get("avgPrice"),
            "status": raw.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Open position with aggressive fill"""
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                return orderStatus
            
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('price', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        """Close position with aggressive fill"""
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            
            order_id = placeOrder.get('orderId') if self.is_success(placeOrder) else None
            if not order_id:
                return orderStatus
            
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = orderStatus.get('status', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in ['CANCELED', 'REJECTED', 'EXPIRED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('price', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), order_id, None)
                    if replaceOrder == self.skip_message:
                        return orderStatus


if __name__ == "__main__":
    import env
