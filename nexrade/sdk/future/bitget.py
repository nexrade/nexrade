import math
import os
import sys

import requests
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.bitget import BitgetFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_INTERVAL_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '4h': '4H', '6h': '6H', '12h': '12H',
    '1d': '1D', '3d': '3D', '1w': '1W', '1M': '1M',
}


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
    'supports_hedge': 'true',
    'supports_testnet': 'true',
    'timeframes': _INTERVAL_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'Exceeded the maximum settable leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'less than the minimum amount': (INVALID_COST, TRADE_ERROR),
        'less than the minimum order quantity': (INVALID_COST, TRADE_ERROR),
        'No position to close': (POSITION_NOT_FOUND, TRADE_ERROR),
        'Not enough position is available': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not support API trade': (NOT_SUPPORTED, TRADE_ERROR),
        'Null Id and Oid': (OPERATION_FAILED, CANCEL_ERROR),
        'The order amount exceeds the balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'This symbol does not support position opening operation': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class BitgetFutureSdk(Base):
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
            'get_all_orders': 60,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = BitgetFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = BitgetFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        if json is None:
            return False
        if 'code' in json:
            if json['code'] == '00000':
                return True
        if 'msg' in json:
            if json['msg'] == 'success':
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
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func=='get_balance':
#             return 0,0
#         elif func == 'place_order':
#             if "The order amount exceeds the balance" in str(error):
#                 return self.skip_message
#             if "Not enough position is available" in str(error):
#                 return self.skip_message
#             if "No position to close" in str(error):
#                 return self.skip_message
#             if "less than the minimum amount" in str(error):
#                 return self.skip_message
#             if "less than the minimum order quantity" in str(error):
#                 return self.skip_message
#             if "This symbol does not support position opening operation" in str(error):
#                 return self.skip_message
#             if "Exceeded the maximum settable leverage" in str(error):
#                 return self.skip_message
#             if "not support API trade" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             if "Null Id and Oid" in str(error):
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'productType': 'USDT-FUTURES', 'marginCoin': 'USDT'}
            response = self.session_auth.mix_all_position(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''), response, 30)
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
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('data',)],
            )
            out = []
            for r in records:
                try:
                    # Bitget: size is unsigned; side is explicit holdSide (long/short).
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('total', 'openTotalPos', 'size'),
                        side_from_sign=False,
                        side_keys=('holdSide', 'side'),
                        side_map={'long': 'long', 'short': 'short'},
                        entry_keys=('openPriceAvg', 'openAvgPrice', 'avgPrice'),
                        mark_keys=('markPrice', 'mark_price'),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealizedPL', 'unrealisedPnl'),
                        notional_keys=('marketValue', 'positionValue', 'notional'),
                        margin_mode_keys=('marginMode',),
                        margin_mode_map={'crossed': 'cross'},
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []


    def get_orderbook(self, symbol, limit=150, precision='step0', delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'limit': limit, 'precision': precision}
            if precision == 'step0':
                del params['precision']
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'limit': limit}
            response = self.session_unauth.mix_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('data', {}).get('bids', [])
            raw_asks = response.get('data', {}).get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
            }
            response = self.session_unauth.mix_funding_rate(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 0, "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('data')
            if isinstance(data, list):
                data = next((row for row in data if isinstance(row, dict)
                             and row.get('symbol', symbol) == symbol), None)
            if not isinstance(data, dict) or data.get('fundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(data['fundingRate']),
                'next_funding_time': self._next_funding_ms(data.get('nextUpdate')),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
                "limit": limit,
            }
            response = self.session_auth.mix_fills(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Bitget Futures wraps trades in `{'code': '00000', 'data': [...]}`.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('size', trade.get('qty',
                                  trade.get('quantity', trade.get('amount', 0)))))
                    timestamp = int(trade.get('ts', trade.get('time',
                                  trade.get('timestamp', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's' or side == 'ask')

                    normalized.append({
                        'price': price,
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'marginCoin': 'USDT'}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                if response['data']['asks'] == [] or response['data']['bids'] == []:
                    return 0
                if float(response['data']['bids'][0][0]) > float(response['data']['asks'][0][0]):
                    return 0
                bid = float(response['data']['bids'][0][0])
                ask = float(response['data']['asks'][0][0])
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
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
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'marginCoin': 'USDT'}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                if not response['data']['asks'] or not response['data']['bids']:
                    return 0, 0
                bid = float(response['data']['bids'][0][0])
                ask = float(response['data']['asks'][0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"  
        _cleaned_symbols = symbol.replace("$", "")
        return f"{_cleaned_symbols}{random_suffix}"
    
    '''Support hedge-mode'''
    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='crossed', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            leg_side = side.lower()  # 'buy' = long leg, 'sell' = short leg (callers already send it this way)
            prefix = 'MARKET'
            if force == 'post_only' and reduce or force == 'gtc' and not reduce:
                prefix = 'LIMIT'
            if clientOid is None:
                clientOid = prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol) + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            params = {
                "symbol": symbol,
                "size": str(size),
                "price": str(price),
                "clientOid": clientOid,
                "force": force,
                "orderType": orderType,
                "marginCoin": "USDT",
                "marginMode": marginMode,
                "productType": "USDT-FUTURES",
            }
            if reduce:
                if hedged:
                    # hedge-mode: side keeps leg identity, tradeSide carries close
                    params['side'] = leg_side
                    params['tradeSide'] = 'close'
                else:
                    # one-way mode: flip leg identity to the literal closing action
                    params['side'] = 'sell' if leg_side == 'buy' else 'buy'
                    params['reduceOnly'] = 'YES'
            else:
                params['side'] = leg_side
                if hedged:
                    params['tradeSide'] = 'open'
            response = self.session_auth.mix_place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
            }
            if orderId is not None:
                params['orderId'] = str(orderId)
            elif clientOid is not None:
                params['clientOid'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.mix_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.mix_orders_pending(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                orderIdList = [{"orderId": str(id)} for id in orderId]
            elif len(clientOid) > 0:
                orderIdList = [{"clientOid": str(id)} for id in clientOid]
            else:
                raise Exception("Null Id and Oid")
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'marginCoin': 'USDT', 'orderIdList': orderIdList}
            response = self.session_auth.mix_batch_cancel_orders(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {
                "symbol": symbol,
                "marginCoin": "USDT",
                "leverage": str(leverage),
                "productType": "USDT-FUTURES",
            }
            response = self.session_auth.mix_set_leverage(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            response = self.session_auth.mix_contracts(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            response = self.session_unauth.mix_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bitget mix tickers use short field names (``lastPr``, ``bidPr``,
        ``askPr``, ``open24h``, ``high24h``, ``low24h``, ``baseVolume``,
        ``quoteVolume``, ``change24h``) and the canonical ``symbol`` key.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.

        Include funding_rate and next_funding_time (epoch ms) only when the
        same native contract has a finite rate and an upcoming settlement.
        """
        try:
            def _funding():
                try:
                    response = self.session_unauth.mix_funding_rate({'productType': 'USDT-FUTURES'})
                    if not self.is_success(response):
                        return {}
                    return {q['symbol']: q for q in response.get('data') or []
                            if isinstance(q, dict) and isinstance(q.get('symbol'), str)
                            and q['symbol']}
                except Exception:
                    # Keep the book available if the supplementary feed fails.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    last_keys=('lastPrice', 'lastPr', 'last', 'price'),
                    bid_keys=('bidPrice', 'bidPr', 'bestBidPrice', 'bid'),
                    ask_keys=('askPrice', 'askPr', 'bestAskPrice', 'ask'),
                    open_keys=('openPrice', 'open24h', 'open'),
                    high_keys=('highPrice', 'high24h', 'high'),
                    low_keys=('lowPrice', 'low24h', 'low'),
                    vol_keys=('volume', 'baseVolume', 'v'),
                    quote_vol_keys=('quoteVolume', 'qv', 'quote_volume'),
                    change_keys=('priceChange', 'change24h', 'change'),
                    change_pct_keys=('priceChangePercent', 'change24h',
                                     'changePct', 'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if not rec:
                    continue
                normalized.append(rec)
                native = r.get('symbol')
                quote = funding.get(native) if isinstance(native, str) else None
                if not quote:
                    continue
                payment = self._next_funding_ms(quote.get('nextUpdate'))
                rate = quote.get('fundingRate')
                if not payment or isinstance(rate, bool):
                    continue
                try:
                    rate = float(rate)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(rate):
                    continue
                rec.update(funding_rate=rate, next_funding_time=payment)
                mark = r.get('markPrice')
                if mark is not None and not isinstance(mark, bool):
                    try:
                        mark = float(mark)
                        if 0 < mark < math.inf:
                            rec['mark_price'] = mark
                    except (TypeError, ValueError, OverflowError):
                        pass
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            params = {
                "symbol": symbol,
                "granularity": timeframe,
                "startTime": str(start_time),
                "endTime": str(end_time),
                "productType": "USDT-FUTURES",
                'limit': str(limit),
            }
            response = self.session_unauth.mix_candles(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            granularity = _INTERVAL_MAP.get(timeframe)
            if not granularity:
                return self.error_message
            start_ms = self._to_ms(start_time) or ''
            end_ms = self._to_ms(end_time) or ''
            response = self.get_klines(symbol, granularity, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                normalized.append([
                    int(c[0]),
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

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by the unified symbol (BTCUSDT — Bitget's
        instId already is that).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        ``mintradeUSDT`` is priced off the ticker feed (bid x minTradeNum),
        falling back to the exchange's own minTradeUSDT when that exceeds 5;
        the ticker call always uses the long TTL — it only prices notionals.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        def create_symbol_lookup(tickers):
            return {item['symbol']: item for item in (tickers.get('data') or [])
                    if isinstance(item, dict) and item.get('symbol')}

        def _process_symbol_info(info, ticker):
            minTradeUSDT = float(ticker.get('bidPr') or 0) * float(info['minTradeNum'])
            return {
                "mintradeUSDT": minTradeUSDT if minTradeUSDT > 5 else float(info['minTradeUSDT']),
                "minLever": info['minLever'],
                "maxLever": info['maxLever'],
                "maxtradingQty": None,
                'minStepQty': info['sizeMultiplier'],
                'minStepPrice': common.format_decimal_price(float(info['pricePlace'])),
                'qtyPrecision': int(info['volumePlace']),
                'pricePrecision': int(info['pricePlace']),
                'sizeMultiplier': float(info['sizeMultiplier'])
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info, symbol_lookup.get(native, {}))
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']
        symbol_lookup = {}
        tickers = self.get_tickers(9999)
        if isinstance(tickers, dict) and self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)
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


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            response = self.session_auth.mix_accounts(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if order['data']['status'] == 'canceled':
                    break
            cancel_status = self.cancel_orders(symbol, [orderid])
            if self.is_success(cancel_status):
                if cancel_status['data']['orderId'] == str(orderid):
                    break
            sleep(1)

    def cancel_all_orders(self):
        try:
            params = {"productType": "USDT-FUTURES"}
            result_cancel = self.session_auth.mix_batch_cancel_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def get_close_order_side(self, is_long):
        """Order ``side`` a reduce-only order for an ``is_long`` position carries.

        Pass the position's OWN side (``is_long=True`` for a long) — the same
        convention ``close_position_limit`` uses. ``cancel_side_orders``
        calls this itself when ``reduce=True``, so callers just pass the leg.

        Mirrors ``place_order``: in hedge mode ``side`` keeps the leg identity
        and ``tradeSide=close`` does the reducing, so a long closes with
        ``'BUY'``. In one-way mode the leg is flipped to the literal closing
        action, so a long closes with ``'SELL'``.
        """
        if getattr(self, 'is_hedge_mode', False):
            return 'BUY' if is_long else 'SELL'
        return 'SELL' if is_long else 'BUY'

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        if reduce == True:
            # This exchange doesn't follow the plain flip convention, so
            # `side` here is the POSITION's own leg ('BUY'=long,
            # 'SELL'=short) and gets translated to the side the exchange
            # actually stores the reduce-only order with.
            #
            # Only bitget/mexc/phemex do this -- the other futures SDKs match
            # `side` literally, so a caller closing a long passes 'SELL'
            # there and 'BUY' here.
            side = self.get_close_order_side(str(side).upper() == 'BUY')
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            if all_order['data']['entrustedList'] is not None:
                for single_order in all_order['data']['entrustedList']:
                    order_reduce = single_order['tradeSide'] != 'open'
                    need_check_reduce = True
                    if single_order['posMode'] == 'one_way_mode':
                        need_check_reduce = False
                    if single_order['symbol'] != symbol:
                        continue
                    if single_order['side'].upper() != side:
                        continue
                    if need_check_reduce and order_reduce != reduce:
                        continue
                    if float(single_order['price']) == skip_price:
                        continue
                    orders_id.append(single_order['orderId'])
        if orders_id != []:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
        currentPrice = 0
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, not reduce if is_long and reduce else reduce )
            if currentPrice == 0:
                sleep(0.5)
                continue
            currentPrice = common.compare_price(is_long, reduce, temp_price, currentPrice)
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce)
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or placeOrder == self.error_message:
                break
            if not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state'] or orderStatus['data']['status']
                if status in ['live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or placeOrder == self.error_message:
                break
            if not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state'] or orderStatus['data']['status']
                if status in ['live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            if newClientOid is None:
                # Bitget requires newClientOid on every modify-order call; auto-generate
                # one when the caller doesn't supply it 
                newClientOid = str(common.random_digits(10))
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'newPrice': newPrice, 'newClientOid': newClientOid, 'newSize': newSize}
            if orderId:
                params['orderId'] = orderId
            elif clientOid and len(clientOid) > 0:
                params['clientOid'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.mix_modify_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
            orderType = 'market'
        if not reduce:
            time_in_force = 'gtc'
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

    @staticmethod
    def order_normalize(raw):
        """Normalize Bitget order response to unified dict.

        Input:  nested dict {code, data: {orderId, avgPrice, state, ...}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "orderId" not in data:
            return None
        return {
            "orderId": data.get("orderId"),
            "avgPrice": data.get("avgPrice") or data.get("priceAvg"),
            "status": data.get("state") or data.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            if placeOrder == self.error_message or not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                return self.error_message
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state']
                if status == 'filled':
                    return orderStatus
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['data']['orderId'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            if placeOrder == self.error_message or not self.is_success(placeOrder) or not placeOrder.get('data', {}).get('orderId'):
                break
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                tempStatus = orderStatus['data']['state']
                if tempStatus == 'filled':
                    break
                elif tempStatus in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, placeOrder['data']['orderId'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                "productType": "USDT-FUTURES",
                "limit": limit
            }
            if startTime and endTime:
                params['startTime'] = startTime
                params['endTime'] = endTime
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.mix_historical_position(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    bitget_future = BitgetFutureSdk(
        {
            'api_key': os.environ.get('BITGET_MAIN'),
            'secret': os.environ.get('BITGET_MAIN'),
            'passphrase': os.environ.get('BITGET_MAIN'),
            'debug': True,
        }
    )

BitgetFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO