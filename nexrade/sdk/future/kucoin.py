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
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.kucoin import KuCoinFutureApi
from nexrade.utils import common
from nexrade.utils.parallel import run_parallel
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 1, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '8h': 480,
    '12h': 720, '1d': 1440, '1w': 10080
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
    'quantity_type': 'contract',  # order size counts venue contracts
    'contract_size_field': 'sizeMultiplier',  # base-asset units per contract
    'supports_hedge': 'true',
    'supports_testnet': 'true',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'no open positions to close': (POSITION_NOT_FOUND, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'Order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position is available': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class KuCoinFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
        self.timeout = config.get('timeout', 10)
        self.database_url = config.get('database_url', "")
        self.api_mrequest = config.get('api_mrequest')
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
        self.testnet = config.get('testnet', False)
        self._delays = {
            'get_bid_ask': 10,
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
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = KuCoinFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = KuCoinFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        if json is  None:
            return False
        if 'code' in json:
            if json['code'] == '200000':
                return True
        if 'data' in json and json.get('code') != '400':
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
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "insufficient" in err or "balance" in err:
#                 return self.skip_message
#             if "no position" in err or "position is available" in err:
#                 return self.skip_message
#             if "invalid" in err:
#                 return self.skip_message
#             if "minimum" in err:
#                 return self.skip_message
#             if "leverage" in err:
#                 return self.skip_message
#             if "no open positions to close" in err:
#                 return self.skip_message
#         elif func == 'cancel_order':
#             if "Order not found" in str(error):
#                 return self.skip_message
#         elif func == 'cancel_orders':
#             if "Order not found" in str(error):
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message

    def reformat_symbol(self, symbol):
        """Convert symbol format to KuCoin standard

        KuCoin lists Bitcoin as XBT, so the canonical ``BTCUSDT`` maps to
        ``XBTUSDTM``. The substitution is anchored to the *base* asset only:
        an unanchored replace would corrupt ``AIXBTUSDT`` (already XBT) and
        ``ETHBTCUSDT`` (BTC is the quote there, and both are real contracts).
        """
        if not symbol:
            return symbol

        # Map the base asset BTC -> XBT before any suffix handling.
        symbol = re.sub(r"^BTC(?=USDT|USDC|USD|M?$)", "XBT", symbol)

        # Already correct format (ends with USDTM or USDCM)
        if re.search(r"(USDTM|USDCM)$", symbol):
            return symbol

        # Convert USDT / USDC → add M
        return re.sub(r"(USDT|USDC)$", r"\1M", symbol)

    def unformat_symbol(self, symbol):
        """``XBTUSDTM`` -> ``BTCUSDT`` — inverse of :meth:`reformat_symbol`.

        Strips the contract-lot ``M`` suffix (USDTM/USDCM only), maps the
        base asset ``XBT`` back to ``BTC``, and removes any separators.
        Idempotent on already-canonical input (BTCUSDT passes through).
        """
        s = str(symbol or '').upper()
        if s.endswith('USDTM') or s.endswith('USDCM'):
            s = s[:-1]
        s = re.sub(r"^XBT(?=USDT|USDC|USD)", "BTC", s)
        return s.replace('_', '').replace('-', '')

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions()
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION,
                    self._cache_key(),
self._user_key(''),
                    response,
                    30
                )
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
                    # KuCoin: signed ``currentQty`` carries side; marginMode is
                    # string CROSS/ISOLATED; crossMode is a bool fallback.
                    rec = self.normalize_position_record(
                        r,
                        symbol_fn=self.unformat_symbol,
                        size_keys=('currentQty',),
                        leverage_keys=('realLeverage', 'leverage'),
                        notional_keys=('markValue', 'posCost', 'positionValue'),
                        margin_mode_keys=('marginMode', 'crossMode'),
                        margin_mode_map={
                            'CROSS': 'cross', 'ISOLATED': 'isolated',
                            'cross': 'cross', 'isolated': 'isolated',
                            True: 'isolated', False: 'cross',
                        },
                        ts_keys=('updatedTime', 'updateTime', 'timestamp'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []


    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            if limit <= 20:
                response = self.session_unauth.get_orderbook_depth({'symbol': re_symbol, 'depth': 20})
            elif limit <= 100:
                response = self.session_unauth.get_orderbook_depth({'symbol': re_symbol, 'depth': 100})
            else:
                response = self.session_unauth.get_orderbook({'symbol': re_symbol})
            if self.is_success(response):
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
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'depth': 20 if limit <= 20 else 100}
            response = self.session_unauth.get_orderbook_depth(params)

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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_funding_rate({'symbol': re_symbol})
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
            data = raw.get('data', {})
            return {
                'funding_rate': float(data.get('value', 0)),
                'next_funding_time': self._next_funding_ms(data.get('fundingTime')),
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
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol}
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES,
                    self._cache_key(),
                    symbol,
                    response,
                    60
                )
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        KuCoin Futures wraps trades in `{'code': '200000', 'data': [...]}`.
        `time` field is in nanoseconds.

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
                    raw_ts = trade.get('time', trade.get('timestamp', trade.get('ts', 0)))
                    timestamp = int(raw_ts)
                    if timestamp > 10**15:        # nanoseconds
                        timestamp //= 1_000_000
                    elif timestamp > 10**12:      # already milliseconds
                        pass
                    else:                          # seconds
                        timestamp *= 1000

                    price = float(trade.get('price', trade.get('p', 0)))
                    quantity = float(trade.get('qty', trade.get('quantity',
                                  trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')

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
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_ticker({'symbol': re_symbol})
            if self.is_success(response):
                if 'data' not in response:
                    return 0
                data = response['data']
                if not data.get('bestAskPrice') or not data.get('bestBidPrice'):
                    return 0
                bid = float(data['bestBidPrice'])
                ask = float(data['bestAskPrice'])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE,
                    self._cache_key(),
                    symbol,
                    {"bid": bid, "ask": ask},
                    30
                )
                if is_ask:
                    return ask
                else:
                    return bid
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from ticker. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_ticker({'symbol': re_symbol})
            if self.is_success(response):
                if 'data' not in response:
                    return 0, 0
                data = response['data']
                if not data.get('bestAskPrice') or not data.get('bestBidPrice'):
                    return 0, 0
                bid = float(data['bestBidPrice'])
                ask = float(data['bestAskPrice'])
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

    def place_order(self, symbol, size, price, side, reduce, force='gtc', orderType='limit', marginMode='CROSS', clientOid=None, is_hedge=None):
        """Place an order"""
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            re_symbol = self.reformat_symbol(symbol)

            time_in_force_map = {
                'post_only': 'GTC',
                'gtc': 'GTC',
                'ioc': 'IOC',
            }
            time_in_force = time_in_force_map.get(force, 'GTC')
            ord_type = 'market' if orderType == 'market' else 'limit'
            prefix = 'MARKET' if orderType == 'market' else 'LIMIT'
            if clientOid is None:
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            params = {
                "clientOid": clientOid,
                "side": side.lower(),
                "symbol": re_symbol,
                "type": ord_type,
                "qty": float(size),
                "reduceOnly": reduce,
                "marginMode": marginMode,
            }
            if hedged:
                # KuCoin docs: positionSide (LONG/SHORT) is required when
                # hedge mode is enabled via /api/v2/position/switchPositionMode.
                if reduce:
                    params['positionSide'] = 'LONG' if side.lower() == 'sell' else 'SHORT'
                else:
                    params['positionSide'] = 'LONG' if side.lower() == 'buy' else 'SHORT'
            if ord_type == 'limit':
                params['price'] = str(price)
                if force == 'post_only':
                    params['postOnly'] = True
                params['timeInForce'] = time_in_force
            response = self.session_auth.place_order(params)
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
                response = self.session_auth.get_order_by_id(str(orderId))
            elif clientOid is not None:
                response = self.session_auth.get_order_by_client_oid(str(clientOid))
            else:
                raise Exception("Null Id and Oid")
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
            params = {'status': 'active'}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_orders(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            response = self.session_auth.cancel_all_orders({})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        """Cancel multiple orders"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            results = []
            if len(orderId) > 0:
                for oid in orderId:
                    result = self.session_auth.cancel_order(str(oid))
                    results.append(result)
            elif len(clientOid) > 0:
                for coid in clientOid:
                    result = self.session_auth.cancel_order_by_client_oid({'symbol': re_symbol, 'clientOid': str(coid)})
                    results.append(result)
            for result in results:
                if self.is_success(result):
                    return {'code': '200000', 'data': results}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            re_symbol = self.reformat_symbol(symbol)

            params = {
                "symbol": re_symbol,
                "leverage": int(leverage),
            }
            response = self.session_auth.modify_cross_margin_leverage(params)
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
            response = self.session_unauth.get_contracts()
            if self.is_success(response):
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
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers()
            if self.is_success(response):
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

        KuCoin futures ``/api/v1/allTickers`` wraps records in ``{"data": [...]}``.
        Symbols are like ``XBTUSDTM`` - we map ``XBT`` to ``BTC`` and the shared
        ``clean_symbol`` strips the trailing ``M`` so we land on canonical
        ``BTCUSDT``.

        The allTickers feed is a level-1 snapshot: ``bestBidPrice`` /
        ``bestAskPrice`` top-of-book and ``lastTradePrice`` - it carries NO
        24h volume or change fields. Those live on the bulk
        ``/api/v1/contracts/active`` feed (``volumeOf24h`` base,
        ``turnoverOf24h`` quote, ``priceChgPct`` as a fraction), merged in
        below (one extra symbol-less request, failure-tolerant).

        When the matching contract quotes a finite current rate and a future
        settlement, include funding_rate (fraction), next_funding_time (epoch
        ms) and, if available, mark_price. nextFundingRateTime is a countdown,
        not the absolute settlement timestamp.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            def _finite(value):
                if isinstance(value, bool):
                    return None
                try:
                    number = float(value)
                    return number if math.isfinite(number) else None
                except (TypeError, ValueError, OverflowError):
                    return None

            def _contracts():
                try:
                    resp = self.session_unauth.get_contracts()
                    if not isinstance(resp, dict):
                        return {}
                    return {
                        c.get('symbol'): c
                        for c in (resp.get('data') or [])
                        if isinstance(c, dict) and c.get('symbol')
                    }
                except Exception:
                    return {}

            raw, contracts = run_parallel(
                lambda: self.get_tickers(delay),
                _contracts,
            )
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # KuCoin contracts append M (e.g. XBTUSDTM). Map the leading
                # XBT -> BTC, then drop the trailing M so the canonical form is
                # BTCUSDT. The anchor matters: an unanchored replace rewrote
                # AIXBTUSDTM to the non-existent AIBTCUSDT.
                native = r.get('symbol')
                merged = r
                contract = contracts.get(native) if native else None
                if native:
                    mapped = re.sub(r"^XBT", "BTC", native)
                    if mapped.endswith('M'):
                        mapped = mapped[:-1]
                    merged = {**r, 'symbol': self.clean_symbol(mapped)}
                if contract is not None:
                    # Aliases the key lists below already probe. priceChgPct
                    # is a FRACTION (0.0027 = 0.27%) - pre-convert, same as
                    # Bybit's price24hPcnt.
                    merged = {**merged,
                              'volume24h': contract.get('volumeOf24h'),
                              'turnover24h': contract.get('turnoverOf24h')}
                    if 'priceChangePercent' not in merged:
                        try:
                            merged['priceChangePercent'] =                                 float(contract['priceChgPct']) * 100
                        except (TypeError, ValueError, KeyError):
                            pass
                rec = self.normalize_ticker_record(
                    merged,
                    last_keys=('lastPrice', 'lastTradePrice', 'last', 'price'),
                    bid_keys=('bidPrice', 'bestBidPrice', 'bid'),
                    ask_keys=('askPrice', 'bestAskPrice', 'ask'),
                    open_keys=('openPrice', 'price24hBefore', 'open'),
                    vol_keys=('volume', 'volume24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'turnover24h', 'amount', 'qv'),
                    change_keys=('priceChange', 'priceChg', 'change'),
                    change_pct_keys=('priceChangePercent', 'priceChgPercent',
                                     'changePct', 'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if rec:
                    # The snapshot ts is NANOSECONDS; the unified schema is ms.
                    if rec.get('timestamp', 0) > 10**17:
                        rec['timestamp'] //= 1_000_000
                    if contract is not None and not contract.get('expireDate'):
                        settlement = self._next_funding_ms(contract.get('nextFundingRateDateTime'))
                        rate = _finite(contract.get('fundingFeeRate'))
                        if settlement and rate is not None:
                            rec.update(funding_rate=rate, next_funding_time=settlement)
                            mark = _finite(contract.get('markPrice'))
                            if mark is not None and mark > 0:
                                rec['mark_price'] = mark
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            timeframe_map = {
                '1m': 1, '5m': 5, '15m': 15, '30m': 30,
                '1h': 60, '2h': 120, '4h': 240, '8h': 480,
                '12h': 720, '1d': 1440, '1w': 10080
            }
            granularity = timeframe_map.get(timeframe, 1)
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "granularity": granularity,
                "from": start_time,
                "to": end_time,
            }
            response = self.session_unauth.get_klines(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            granularity = _TIMEFRAME_MAP[timeframe]
            re_symbol = self.reformat_symbol(symbol)
            if not end_ms:
                end_ms = int(datetime.now().timestamp() * 1000)
            if not start_ms:
                start_ms = end_ms - granularity * 60 * 1000 * int(limit)
            params = {
                "symbol": re_symbol,
                "granularity": granularity,
                "from": int(start_ms),
                "to": int(end_ms),
            }
            response = self.session_unauth.get_klines(params)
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
                    0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by the unified symbol (BTCUSDT — derived
        from the native XBTUSDTM: trailing M stripped, XBT mapped back to
        BTC, matching ``reformat_symbol``).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.unformat_symbol(native)

        def _process_symbol_info(info):
            return {
                'mintradeUSDT': float(info.get('multiplier', 1)) * float(info.get('indexPrice', 1)),
                'minLever': 1,
                'maxLever': float(info.get('maxLeverage', 100)),
                'maxtradingQty': float(info.get('maxOrderQty', 1000000)),
                'minStepQty': float(info.get('multiplier', 1)),
                'minStepPrice': float(info.get('tickSize', 0.1)),
                'qtyPrecision': len(common.float_to_str(info.get('multiplier', '0.1')).split('.')[-1]),
                'pricePrecision': len(common.float_to_str(info.get('tickSize', '0.1')).split('.')[-1]),
                'sizeMultiplier': float(info.get('multiplier', 1)),
                'lotSize': float(info.get('lotSize', 1)),
                'isInverse': info.get('isInverse', False)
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
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']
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
            response = self.session_auth.get_account_overview({"currency": "USDT"})
            if self.is_success(response):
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

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if 'data' in order:
                    status = order['data'].get('status', '')
                    if status in ['done', 'cancelled']:
                        break
            cancel_status = self.cancel_orders(symbol, [orderid])
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            orders = []
            if 'data' in all_order and 'items' in all_order['data']:
                orders = all_order['data']['items']
            re_symbol = self.reformat_symbol(symbol)

            for single_order in orders:
                if single_order.get('symbol') not in [symbol,re_symbol]:
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                order_reduce = single_order.get('reduceOnly', False)
                if order_reduce != reduce:
                    continue
                order_price = float(single_order.get('price', 0))
                if order_price == skip_price:
                    continue
                orders_id.append(single_order.get('id'))
        if orders_id:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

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
            if 'data' in placeOrder and 'orderId' in placeOrder['data']:
                orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
                if self.is_success(orderStatus):
                    status = orderStatus.get('data', {}).get('status', '')
                    if status in ['open', 'active', 'done']:
                        break
                    elif status in ['cancel', 'cancelled']:
                        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            if 'data' in placeOrder and 'orderId' in placeOrder['data']:
                orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
                if self.is_success(orderStatus):
                    status = orderStatus.get('data', {}).get('status', '')
                    if status in ['open', 'active', 'done']:
                        break
                    elif status in ['cancel', 'cancelled']:
                        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """KuCoin doesn't support order modification - need to cancel and recreate"""
        try:
            re_symbol = self.reformat_symbol(symbol)
            if orderId:
                cancel_result = self.session_auth.cancel_order(str(orderId))
            elif clientOid:
                cancel_result = self.session_auth.cancel_order_by_client_oid({'symbol': re_symbol, 'clientOid': str(clientOid)})
            else:
                raise Exception("Null Id and Oid")
            if not self.is_success(cancel_result):
                return self.error_message
            return {'code': '200000', 'msg': 'Order cancelled. Place new order separately.'}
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
        """Normalize KuCoin order response to unified dict.

        Input:  nested dict {code, data: {orderId/id, price, status}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   KuCoin uses 'done' for filled status.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict):
            return None
        oid = data.get("orderId") or data.get("id")
        if oid is None:
            return None
        return {
            "orderId": oid,
            "avgPrice": data.get("avgDealPrice") or data.get("price"),
            "status": data.get("status"),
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
            if 'data' in placeOrder and 'orderId' in placeOrder['data']:
                order_id = placeOrder['data']['orderId']
                orderStatus = self.get_order(symbol, order_id)
                if self.is_success(orderStatus):
                    status = orderStatus.get('data', {}).get('status', '')
                    if status == 'done':
                        return orderStatus
                    elif status in ['cancel', 'cancelled']:
                        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                        continue
                    sleep(0.5)

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            if 'data' in placeOrder and 'orderId' in placeOrder['data']:
                order_id = placeOrder['data']['orderId']
                orderStatus = self.get_order(symbol, order_id)
                if self.is_success(orderStatus):
                    tempStatus = orderStatus.get('data', {}).get('status', '')
                    if tempStatus == 'done':
                        break
                    elif tempStatus in ['cancel', 'cancelled']:
                        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                        continue
                    sleep(0.5)
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if startTime and endTime:
                # KuCoin futures /api/v1/history-positions expects from/to in
                # milliseconds (13-digit epoch), not seconds.
                params['from'] = int(startTime)
                params['to'] = int(endTime)
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_position_history(params)
            if self.is_success(response):
                cache_key = self._user_key(symbol)
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION,
                    self._cache_key(),
                    cache_key,
                    response,
                    9999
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
    import orjson
    account = "KUCOIN_MAIN"
    account_api = orjson.loads(os.environ['BOT_ACCOUNT'])[account]
    kucoin_future = KuCoinFutureSdk(
        {
            'api_key': account_api['API_KEY'],
            'secret': account_api['API_SECRET'],
            'passphrase': account_api['PASSPHRASE'],
            'debug': True,
        }
    )
    kucoin_future.get_precision()
    print(kucoin_future.get_price('TAGUSDTM', False))
    print(kucoin_future.get_price('TAGUSDTM', True))

KuCoinFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO