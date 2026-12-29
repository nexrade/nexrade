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
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.mexc import MexcFutureApi
from nexrade.utils import req, common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 'Min1', '5m': 'Min5', '15m': 'Min15', '30m': 'Min30',
    '1h': 'Min60', '4h': 'Hour4', '8h': 'Hour8',
    '1d': 'Day1', '1w': 'Week1', '1M': 'Month1',
}

# Order state on the wire is an INT: 1 pending, 2 unfilled, 3 filled,
# 4 canceled, 5 invalid. String comparisons against `state` never match —
# the *_limit/*_fill loops used to spin forever on filled orders because of
# exactly that. Map to strings once, here.
_STATE_MAP = {1: 'pending', 2: 'unfilled', 3: 'filled',
              4: 'canceled', 5: 'invalid'}

def _state_str(val):
    return _STATE_MAP.get(val, val)

# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'FUTURE',
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'sizeMultiplier',  # base-asset units per contract
    'supports_hedge': 'true',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'cannot be less than the minimum order amount 5 usdt': (INVALID_COST, TRADE_ERROR),
        'due to risk control measures, your account has reached the maximum position limit and cannot open additional positions': (POSITION_NOT_FOUND, TRADE_ERROR),
        'exceeded the maximum number of contracts': (INVALID_SIZE, TRADE_ERROR),
        'insufficient number of positions can be closed': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum amount': (INVALID_COST, TRADE_ERROR),
        'no position to close': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not enough position is available': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order amount exceeds the balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order leverage is inconsistent with the existing position leverage': (POSITION_NOT_FOUND, TRADE_ERROR),
        'order price error': (INVALID_PRICE, TRADE_ERROR),
        'order quantity error': (INVALID_SIZE, TRADE_ERROR),
        'position is nonexistent or closed': (POSITION_NOT_FOUND, TRADE_ERROR),
        'price or quantity precision error, please enter again': (INVALID_PRICE, TRADE_ERROR),
        'this futures pair will be delisted': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class MexcFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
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
        # MEXC contract accounts default to one-way (positionMode 2). The
        # numeric `side` is mode-independent (1 open-long, 2 close-short,
        # 3 open-short, 4 close-long); the mode only changes whether we send
        # the one-way-only reduceOnly flag or hedge's positionMode=1 — see
        # place_order.
        self.is_hedge_mode = config.get('is_hedge_mode', False)
        self.testnet = config.get('testnet', False)
        # Static leverage applied to every order; per-call set_leverage()
        # (_last_leverage) fills in when this is not configured.
        self.leverage = config.get('leverage', None)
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
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = MexcFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = MexcFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if 'success' in json:
            if json['success'] == True:
                return True
        if 'code' in json:
            # Wire 'code' is a STRING '0' on some endpoints and an INT 0 on
            # others (both shapes appear in MEXC responses) — accept both.
            if json['code'] in ('0', 0):
                return True
        if 'msg' in json:
            if json['msg'] == 'success':
                return True
        return False

    def reformat_symbol(self, symbol):
        symbol = symbol.upper()
        # Already in native contract form (BTC_USDT) — pass through. Without
        # this guard the regex below would emit BTC__USDT (code 1001).
        if '_' in symbol:
            return symbol
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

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
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "order amount exceeds the balance" in err:
#                 return self.skip_message
#             if "not enough position is available" in err:
#                 return self.skip_message
#             if "no position to close" in err:
#                 return self.skip_message
#             if "less than the minimum amount" in err:
#                 return self.skip_message
#             if "order quantity error" in err:
#                 return self.skip_message
#             if "order leverage is inconsistent with the existing position leverage" in err:
#                 return self.skip_message
#             if "exceeded the maximum number of contracts" in err:
#                 return self.skip_message
#             if "position is nonexistent or closed" in err:
#                 return self.skip_message
#             if "no position to close" in err:
#                 return self.skip_message
#             if "insufficient number of positions can be closed" in err:
#                 return self.skip_message
#             if "order price error" in err:
#                 return self.skip_message
#             if "price or quantity precision error, please enter again" in err:
#                 return self.skip_message
#             if "this futures pair will be delisted" in err:
#                 return self.skip_message
#             if "due to risk control measures, your account has reached the maximum position limit and cannot open additional positions" in err:
#                 return self.skip_message
#             if "cannot be less than the minimum order amount 5 usdt" in err:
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
            response = self.session_auth.all_position(params)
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
                    # MEXC: size is unsigned; positionType numeric (1=long, 2=short);
                    # openType numeric (1=isolated, 2=cross).
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('holdVol', 'total', 'size'),
                        side_from_sign=False,
                        side_keys=('positionType', 'holdSide'),
                        side_map={'1': 'long', '2': 'short', 1: 'long', 2: 'short',
                                  'long': 'long', 'short': 'short'},
                        entry_keys=('openAvgPrice', 'holdAvgPrice'),
                        mark_keys=(),  # mexc futures have no mark_price in position payload
                        notional_keys=(),  # and no notional either
                        margin_mode_keys=('openType',),
                        margin_mode_map={'1': 'isolated', '2': 'cross'},
                        ts_keys=('updateTime', 'updatedAt'),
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': limit}
            response = self.session_unauth.mix_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {
                "symbol": self.reformat_symbol(symbol),  # BTCUSDT -> code 1001
                "productType": "USDT-FUTURES",
            }
            response = self.session_unauth.funding_rate(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            data = raw.get('data', {})
            return {
                'funding_rate': float(data.get('fundingRate', 0)),
                # A calculation timestamp is not a settlement schedule.
                'next_funding_time': self._next_funding_ms(data.get('nextSettleTime')),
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
            # Mexc uses underscore-style contracts (e.g. BTC_USDT).
            params = {
                'symbol': self.reformat_symbol(symbol),
                'limit': limit,
            }
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Mexc Futures public endpoint wraps trades in
        `{'success': True, 'code': 0, 'data': [{p, v, T, O, M, t, i}, ...]}`.
        Trade fields use short keys: p=price, v=qty, T=side (1=buy, 2=sell),
        t=ms timestamp, i=trade id.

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
                    # T=1 buy (taker bought → buyer_maker=False); T=2 sell → buyer_maker=True.
                    side_code = trade.get('T')
                    if side_code == 1:
                        is_buyer_maker = False
                    elif side_code == 2:
                        is_buyer_maker = True
                    else:
                        is_buyer_maker = self.parse_buyer_maker(trade)
                        if is_buyer_maker is None:
                            is_buyer_maker = False

                    normalized.append({
                        'price': float(trade.get('p', trade.get('price', 0))),
                        'quantity': float(trade.get('v', trade.get('qty',
                                      trade.get('quantity', trade.get('size', trade.get('amount', 0)))))),
                        'timestamp': int(trade.get('t', trade.get('time',
                                      trade.get('timestamp', 0)))),
                        'is_buyer_maker': is_buyer_maker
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
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                if response['data']['asks'] == [] or response['data']['bids'] == []:
                    return 0
                if float(response['data']['bids'][0][0]) >= float(response['data']['asks'][0][0]):
                    return 0
                bid = float(response['data']['bids'][0][0])
                ask = float(response['data']['asks'][0][0])
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                if is_ask:
                    return ask
                else:
                    return bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                if response['data']['asks'] == [] or response['data']['bids'] == []:
                    return 0, 0
                if float(response['data']['bids'][0][0]) >= float(response['data']['asks'][0][0]):
                    return 0, 0
                bid = float(response['data']['bids'][0][0])
                ask = float(response['data']['asks'][0][0])
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
        except Exception as e:
            return self.log_error(e)

    '''Support hedge-mode'''
    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='crossed', clientOid=None, is_hedge=None):
        try:
            # MEXC's contract API rejects the unified form (BTCUSDT -> code
            # 1001 "Contract does not exist"); native symbols use BTC_USDT.
            # Every other method in this SDK reformats; place_order missed it.
            symbol = self.reformat_symbol(symbol)
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            leg = str(side).lower()  # 'buy' = long leg, 'sell' = short leg (callers already send it this way)
            prefix = 'MARKET'
            if force == 'post_only' and reduce or force == 'gtc' and not reduce:
                prefix = 'LIMIT'
            if clientOid is None:
                # externalOid is capped at 32 chars (live: code 2030
                # "External order ID too long"). Prefix (6) + hour (2) +
                # 10 random digits = 18 fixed chars, so cap the symbol
                # segment at 14 — uniqueness rides on the random part.
                clientOid = prefix + symbol[:14] + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            # MEXC contract API wire fields: vol, side, type (1=limit/5=market),
            # openType (1=isolated/2=cross). The side INT is MODE-INDEPENDENT
            # (docs place-order + live proof: one-way side=4 opened short -> code
            # 2009 "Position is nonexistent or closed", i.e. the engine read it
            # as close-long):
            #   1=open-long, 2=close-short, 3=open-short, 4=close-long.
            # Close intent rides on the side itself; the old one-way mapping
            # (1=buy, 4=sell) was wrong — a plain SELL open must go out as 3,
            # never 4.
            open_type = 2 if marginMode == 'crossed' else 1
            if reduce:
                side_num = 4 if leg == 'buy' else 2   # close long / close short
            else:
                side_num = 1 if leg == 'buy' else 3   # open long / open short
            order_type = 5 if orderType == 'market' else 1
            params = {
                "symbol": symbol,
                "vol": int(float(size)),
                "side": side_num,
                "price": float(price) if orderType != 'market' else None,
                "type": order_type,
                "openType": open_type,
                "externalOid": clientOid,
                "leverage": self.leverage or getattr(self, '_last_leverage', None) or 4,
                "reduceOnly": True if reduce else False,
            }
            if hedged:
                # reduceOnly is documented as one-way-only ("hedged mode does
                # not accept this parameter"), and the wire defaults
                # positionMode to hedge — state it explicitly (also matches
                # the battle-tested mapping for hedge accounts).
                params.pop('reduceOnly', None)
                params['positionMode'] = 1
            params = {k: v for k, v in params.items() if v is not None}
            response = self.session_auth.create_order(params)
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
            if orderId is not None:
                params = {'order_id': str(orderId)}
            elif clientOid is not None:   # BUG FIX: was `elif orderId!=None`
                params = {'order_id': str(clientOid)}  # v1 wire has no client-oid lookup
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            # Never fall through with an implicit None — the position loops
            # call is_success() on the result and a None crashes there.
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1, page_size=100):
        """Open orders for one contract. MEXC's endpoint paginates
        (page_size default 20, max 100 — docs: account-and-trading/
        get-current-orders), so request a full page explicitly.
        Response `data` is a flat list of order objects (older docs
        wrapped it in data.entrustedList — cancel_side_orders handles both).
        """
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol),
                      'page_num': 1, 'page_size': page_size}
            response = self.session_auth.open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol, response, self.delays.get('get_open_orders', 10))
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                order_ids = [str(id) for id in orderId]
            elif len(clientOid) > 0:
                # v1 wire has no batch-by-client-oid; cancel each externally.
                results = []
                for oid in clientOid:
                    resp = self.session_auth.cancel_with_external({'symbol': self.reformat_symbol(symbol), 'externalOid': str(oid)})
                    results.append(resp)
                return results
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order({'orderIds': order_ids})
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def get_position_mode(self):
        """Get User Position Mode — the ACCOUNT's live mode, not the config flag.

        Returns the int 1 (hedge) or 2 (one-way); ``self.error_message`` on
        failure (never raises). Not cached: the mode changes at most a handful
        of times per account lifetime and callers use it as a startup assertion.

        ``self.is_hedge_mode`` is only what the caller *believes*; this is what
        MEXC will actually route orders under. When they disagree the exchange
        wins, and an order sent with positionMode omitted inherits the
        account's setting — which is how a one-way-configured bot ends up
        holding a long AND a short per symbol.
        """
        try:
            response = self.session_auth.position_mode({})
            if self.is_success(response):
               
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_position_mode(self, one_way=True):
        """Modify User Position Mode — one-way (default) or hedge.

        Pass ``one_way=False`` to switch to hedge. MEXC rejects the call unless
        the account has no open positions and no active/planned orders, so
        flatten and cancel first. Returns the raw response dict, or
        ``self.error_message`` on failure.
        """
        try:
            response = self.session_auth.change_position_mode(
                {'positionMode': 2 if one_way else 1})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            self._last_leverage = leverage
            params = {
                "symbol": self.reformat_symbol(symbol),  # BTCUSDT -> code 1001
                "leverage": leverage,
                "openType": 2,  # crossed
            }
            response = self.session_auth.change_leverage(params)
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
            response = self.session_auth.contracts({})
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
            params = {}
            response = self.session_unauth.ticker(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        MEXC contract ``/contract/ticker`` wraps records in ``{"data": [...]}``.
        Symbols use ``BTC_USDT`` (underscore); the shared helper strips ``_``
        via ``clean_symbol`` so the unified symbol is ``BTCUSDT``.
        ``riseFallRate`` is the 24h change as a fraction (0.0013 = +0.13%) and
        ``riseFallValue`` is the absolute change; ``bid1`` / ``ask1`` are
        top-of-book; ``volume24`` and ``amount24`` are base and quote volume
        (``holdVol`` is open interest, not volume).

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            def _funding():
                try:
                    quotes = self.session_unauth.funding_rates()
                    if not self.is_success(quotes):
                        return {}
                    quotes = quotes.get('data')
                    if not isinstance(quotes, list):
                        return {}
                    return {q['symbol']: q for q in quotes if isinstance(q, dict)
                            and isinstance(q.get('symbol'), str) and q['symbol']}
                except Exception:
                    # A failed supplementary feed must not hide the ticker book.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # MEXC contract wire fields (live-verified): volume24 = CONTRACT
                # volume, amount24 = quote volume (USDT), holdVol = OPEN
                # INTEREST, high24Price/lower24Price = 24h high/low,
                # riseFallRate is a FRACTION (0.0013 = +0.13%). Old key
                # candidates (volume24h/amount24h) never matched, so volume
                # fell back to holdVol (open interest), quoteVolume/high/low
                # read 0 and the pct was 100x off.
                rr = r.get('riseFallRate')
                rec = dict(r)
                if rr is not None:
                    try:
                        rec['priceChangePercent'] = float(rr) * 100
                    except (TypeError, ValueError):
                        pass
                try:
                    quote_v = float(r.get('amount24') or 0)
                    last_px = float(r.get('lastPrice') or 0)
                    if quote_v > 0 and last_px > 0:
                        # Derive base volume: contract volume24 carries
                        # contract units, not base currency.
                        rec['volume'] = quote_v / last_px
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
                ticker = self.normalize_ticker_record(
                    rec,
                    bid_keys=('bidPrice', 'bid1', 'bestBidPrice', 'bid'),
                    ask_keys=('askPrice', 'ask1', 'bestAskPrice', 'ask'),
                    high_keys=('highPrice', 'high24Price', 'high'),
                    low_keys=('lowPrice', 'lower24Price', 'low'),
                    vol_keys=('volume', 'volume24', 'v'),
                    quote_vol_keys=('quoteVolume', 'amount24', 'amount', 'qv'),
                    change_keys=('priceChange', 'riseFallValue', 'change'),
                    change_pct_keys=('priceChangePercent', 'changePct',
                                     'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                q = funding.get(r.get('symbol'))
                if q:
                    self._attach_ticker_funding(
                        ticker, q.get('fundingRate'), q.get('nextSettleTime'))
                normalized.append(ticker)
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": timeframe,
                "start": str(start_time),
                "end": str(end_time),
                'limit': str(limit),
            }
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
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
            start_s = int(start_ms / 1000) if start_ms else ''
            end_s = int(end_ms / 1000) if end_ms else ''

            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "start": str(start_s),
                "end": str(end_s),
                'limit': str(limit),
            }
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', {}) or {}
            times = data.get('time', []) or []
            opens = data.get('open', []) or []
            highs = data.get('high', []) or []
            lows = data.get('low', []) or []
            closes = data.get('close', []) or []
            vols = data.get('vol', []) or []
            amounts = data.get('amount', []) or []
            normalized = []
            for i in range(len(times)):
                ts = int(times[i])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(opens[i]) if i < len(opens) else 0.0,
                    float(highs[i]) if i < len(highs) else 0.0,
                    float(lows[i]) if i < len(lows) else 0.0,
                    float(closes[i]) if i < len(closes) else 0.0,
                    float(vols[i]) if i < len(vols) else 0.0,
                    float(amounts[i]) if i < len(amounts) else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Contract precision map, optionally narrowed to one symbol.

        Same signature as the MEXC spot SDK: ``symbol=None`` returns every
        contract; passing a symbol (``BTCUSDT`` or ``BTC_USDT``) returns just
        that entry, falling back to the cached PRECISIONS record when the
        contract list has no match. Keys are the UNIFIED symbol form with no
        underscore (``BTCUSDT``) — matching the spot SDK and the rest of the
        futures SDKs — even though the contract list is keyed native
        (``BTC_USDT``). ``delay`` is the freshness window for the contract
        list; the ticker call always uses the long TTL — it only prices the
        notionals.
        """
        def create_symbol_lookup(tickers):
            # Contract ticker records carry bid1/ask1 as BARE FLOATS
            # (live-verified: 77743.1), not the nested {price, quantity}
            # shape the spot book uses.
            return {item['symbol']: item for item in tickers.get('data', [])
                    if isinstance(item, dict) and item.get('symbol')}

        def _bid_price(ticker):
            # The detail payload has NO price field at all (no lastPrice /
            # indexPrice on any of the ~1192 contracts), so the live bid is
            # the only way to value an order in the quote coin — the same
            # conversion the spot SDK runs in reverse (quote min / bid price
            # -> min qty). 0.0 when unpriced: callers compare
            # notional >= mintradeUSDT, so a missing price must stay
            # permissive rather than invent a floor that blocks orders.
            try:
                return float(ticker.get('bid1') or ticker.get('lastPrice') or 0)
            except (TypeError, ValueError):
                return 0.0

        def _process_symbol_info(info, ticker):
            contract_size = float(info.get('contractSize', 1))
            # minVol is a CONTRACT count and one contract is contractSize
            # coins, so the smallest order is minVol x contractSize BASE
            # UNITS (1 x 0.0001 = 0.0001 BTC, 1 x 1000 = 1000 SHIB) — the
            # unit maxtradingQty reports. mintradeUSDT is that quantity
            # priced in the quote coin.
            min_qty = float(info.get('minVol', 1)) * contract_size
            price = _bid_price(ticker)
            max_qty = (float(info['maxVol']) * contract_size) if info.get('maxVol') else None
            return {
                'mintradeUSDT': min_qty * price if price > 0 else 0.0,
                'mintradingQty': min_qty,
                "minLever": info['minLeverage'],
                "maxLever": info['maxLeverage'],
                # MEXC flags delisted/restricted contracts with apiAllowed
                # false — orders through the REST API are rejected for those
                # even though the symbol still trades in the app.
                "allowTradingAPI": bool(info.get('apiAllowed', True)),
                # maxVol is the per-order cap in CONTRACTS; convert to base
                # units like binance's MAXQTY (400000 BTC_USDT contracts x
                # 0.0001 = 40 BTC).
                "maxtradingQty": max_qty,
                # Value of that largest order in USDT. maxtradingQty is
                # ALREADY base units, so this is qty x price — dividing by
                # sizeMultiplier first converts it BACK to a contract count
                # and then values one contract as one coin, which is off by
                # contractSize in both directions (BTC_USDT 10,000x too big,
                # PEPE_USDT 10,000,000x too small). 0.0 when unpriced.
                'maxPositionUSDT': max_qty * price if max_qty and price > 0 else 0.0,
                'minStepQty': float(info.get('volUnit', 1)),
                # priceUnit IS the tick size already (0.1 for BTC, 1e-09 for
                # SHIB). format_decimal_price() expects a DECIMAL PLACES COUNT
                # — feeding it 0.1 returned 10**-0.1 = 0.7943.
                'minStepPrice': float(info.get('priceUnit', 0.1)),
                'qtyPrecision': int(info.get('volScale', 0)),
                # priceScale is the PRICE decimals (== decimals of priceUnit,
                # live-verified across all contracts). amountScale is the
                # QUOTE-AMOUNT scale (constant 4) — reading it here gave every
                # coin 4 price decimals: SHIB (step 1e-09) rounded to 0.0000
                # and low-price orders died on accuracy errors.
                'pricePrecision': int(info.get('priceScale', 4)),
                'sizeMultiplier': contract_size
            }

        config = {}
        symbol_details = self.get_symbol_details(delay)
        # get_symbol_details funnels failures through log_error, which can
        # hand back None/error_message — is_success() would TypeError on it.
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        details = symbol_details['data']

        symbol_lookup = {}
        tickers = self.get_tickers(9999)
        if isinstance(tickers, dict) and self.is_success(tickers):
            symbol_lookup = create_symbol_lookup(tickers)

        if symbol is None:
            # Process all symbols (original behavior). Output keys drop the
            # native underscore: BTC_USDT -> BTCUSDT (unified form).
            for info in details:
                native = info.get('symbol')
                if not native:
                    continue
                config[native.replace('_', '')] = _process_symbol_info(info, symbol_lookup.get(native, {}))
            return config

        # Process only the requested symbol. Callers may pass either form
        # (BTCUSDT or BTC_USDT) — match on the underscore-stripped native
        # symbol and return the entry under the unified key.
        wanted = str(symbol).upper().replace('_', '')
        for info in details:
            native = info.get('symbol') or ''
            if native.replace('_', '') == wanted:
                config[wanted] = _process_symbol_info(info, symbol_lookup.get(native, {}))
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS,
            self._cache_key(),
            wanted
        )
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
            response = self.session_auth.assets(params)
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
                # state is numeric: 4=canceled, 5=invalid are terminal.
                if _state_str(order['data'].get('state')) in ('canceled', 'invalid'):
                    break
            # cancel_orders expects LISTS; a bare id used to TypeError inside
            # its try and silently re-loop forever.
            cancel_status = self.cancel_orders(symbol, orderId=[orderid])
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self, symbol=None):
        try:
            # 'symbol' is a REQUIRED wire key on /private/order/cancel_all —
            # omitting it returns code 600 "Parameter error". The documented
            # token for "every contract" is the empty string; a named
            # contract cancels only its own orders.
            params = {'symbol': self.reformat_symbol(symbol) if symbol else ''}
            result_cancel = self.session_auth.cancel_all_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def get_close_order_side(self, is_long):
        """Order ``side`` a reduce-only order for an ``is_long`` position carries.

        Pass the position's OWN side (``is_long=True`` for a long) — the same
        convention ``close_position_limit`` uses. ``cancel_side_orders``
        calls this itself when ``reduce=True``, so callers just pass the leg.

        MEXC keeps the leg identity on the order and the side itself encodes
        the close (``reduceOnly`` in one-way mode, sides 2/4 in both modes —
        ``place_order`` does the translation; v1 has no ``tradeSide`` field),
        so a long closes with ``'BUY'`` — the opposite of the flip-style default.
        """
        return 'BUY' if is_long else 'SELL'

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
        re_symbol = self.reformat_symbol(symbol)
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            # Current docs return `data` as a FLAT list; the old shape wrapped
            # it in data.entrustedList — accept either.
            data = all_order.get('data')
            if isinstance(data, dict):
                records = data.get('entrustedList') or []
            elif isinstance(data, list):
                records = data
            else:
                records = []
            for single_order in records:
                # Native symbol on the wire (BTC_USDT) — compare against the
                # reformatted one or nothing ever matches.
                if single_order['symbol'] != re_symbol:
                    continue
                # Docs say side is INT and MODE-INDEPENDENT for the REQUEST:
                #   1 open-long(BUY leg)   2 close-short(SELL leg)
                #   3 open-short(SELL leg) 4 close-long(BUY leg)
                # Callers pass the position's OWN leg (see get_close_order_side).
                # The RESPONSE side is not symmetric though: open orders echo
                # the enum above, but a resting reduce-only order reports its
                # FILL direction instead, so the leg has to be decoded
                # differently per intent -- see the ord_reduce branch below.
                try:
                    raw_side = int(single_order['side'])
                except (TypeError, ValueError):
                    raw_side = str(single_order['side']).upper()
                # Reduce intent is decoded FIRST -- the leg mapping below
                # depends on it, because MEXC reports the two kinds of order
                # with different side conventions.
                ord_reduce = bool(single_order.get('reduceOnly',
                                 raw_side in (2, 4) if isinstance(raw_side, int) else False))
                if isinstance(raw_side, int):
                    if ord_reduce:
                        # A resting reduce-only order reports the FILL
                        # direction, NOT the close enum place_order sent:
                        # close-long goes out as side=4 but comes back from
                        # /private/order/list/open_orders as side=3 with
                        # reduceOnly=True (live-verified, one-way account).
                        # The leg that OWNS the position is the OPPOSITE of
                        # the fill -- a sell-fill (3/4) closes a long, a
                        # buy-fill (1/2) closes a short. Decoding the leg
                        # straight off the number read every long-close as
                        # the short leg, so cancel_side_orders(reduce=True,
                        # 'BUY') silently matched nothing and left the order
                        # live to re-open the position just flattened.
                        ord_side = 'BUY' if raw_side in (3, 4) else 'SELL'
                    else:
                        # Open orders keep the leg on the side number itself:
                        # 1 open-long -> BUY leg, 3 open-short -> SELL leg
                        # (4 close-long / 2 close-short only appear with
                        # reduce intent, or in hedge mode where reduceOnly is
                        # dropped from the wire -- both still decode right).
                        ord_side = 'BUY' if raw_side in (1, 4, 5) else 'SELL'
                else:
                    ord_side = 'BUY' if raw_side in ('BUY', 'LONG') else 'SELL'
                if ord_side != str(side).upper():
                    continue
                if ord_reduce != reduce:
                    continue
                if float(single_order['price']) == skip_price:
                    continue
                orders_id.append(single_order['orderId'])
        if orders_id != []:
            self.cancel_orders(symbol, orders_id)
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, temp_price=None):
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

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = _state_str(orderStatus['data'].get('state', orderStatus['data'].get('status')))
                if status in ['pending', 'unfilled', 'live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'invalid', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = _state_str(orderStatus['data'].get('state', orderStatus['data'].get('status')))
                if status in ['pending', 'unfilled', 'live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'invalid', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """MEXC contract v1 has no amend endpoint — cancel + re-place."""
        try:
            old = self.get_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(old):
                return self.error_message
            info = (old.get('data') or [{}])[0] if isinstance(old.get('data'), list) else old.get('data', {})
            side = info.get('side', 1)
            open_type = info.get('openType', 2)
            cancel_resp = self.cancel_orders(symbol, orderId=[orderId]) if orderId else self.error_message
            if not self.is_success(cancel_resp) and cancel_resp != self.error_message:
                pass
            params = {
                "symbol": self.reformat_symbol(symbol),  # create_order needs BTC_USDT
                "vol": int(float(newSize)),
                # `side` is copied verbatim from the old order; MEXC's numbering
                # is mode-independent (1 open-long, 2 close-short, 3 open-short,
                # 4 close-long), so the re-placement carries the same intent.
                "side": side,
                "price": float(newPrice),
                "type": 1,
                "openType": open_type,
                "externalOid": newClientOid,
                # v1 records have no tradeSide; sides 2/4 ARE the close intent,
                # so default reduceOnly from the copied side when the field is
                # absent (reduceOnly only applies to one-way mode anyway).
                "reduceOnly": bool(info.get('reduceOnly',
                                  str(side) in ('2', '4'))),
            }
            if self.is_hedge_mode:
                # hedge-mode side already encodes open/close; reduceOnly is a
                # one-way-only flag and can conflict with sides 2/4.
                params.pop('reduceOnly', None)
                params['positionMode'] = 1
            params = {k: v for k, v in params.items() if v is not None}
            response = self.session_auth.create_order(params)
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
        """Normalize MEXC order response to unified dict.

        Input:  nested dict {success, data: {orderId, price, state/status}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "orderId" not in data:
            return None
        return {
            "orderId": data.get("orderId"),
            "avgPrice": data.get("price"),
            "status": _state_str(data.get("state", data.get("status"))),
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
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = _state_str(orderStatus['data']['state'])
                if status == 'filled':
                    return orderStatus
                elif status in ['canceled', 'invalid', 'pending_cancel', 'rejected']:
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
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                tempStatus = _state_str(orderStatus['data']['state'])
                if tempStatus == 'filled':
                    break
                elif tempStatus in ['canceled', 'invalid', 'pending_cancel', 'rejected']:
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

    def get_historical_position(self, symbol=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            # Docs (get-historical-positions): symbol, type, start_time,
            # end_time, page_num (def 1), page_size (def 20, max 100).
            # 'limit' is NOT a wire param — map it to page_size, and drop
            # productType which this endpoint doesn't accept.
            params = {"page_num": 1, "page_size": limit}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)  # BTCUSDT -> code 1001
            response = self.session_auth.history_positions(params)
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

MexcFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO
