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
from nexrade.api.bybit import BybitSpotApi, BybitFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_INTERVAL_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': 'D', '1w': 'W', '1M': 'M',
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
        'current position is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'No new positions during delisting': (POSITION_NOT_FOUND, TRADE_ERROR),
        'Order does not meet minimum order value ': (INVALID_COST, TRADE_ERROR),
        'orderQty will be truncated to zero': (OPERATION_FAILED, TRADE_ERROR),
        'position size is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
        'Price invalid': (INVALID_PRICE, TRADE_ERROR),
        'Qty invalid': (OPERATION_FAILED, TRADE_ERROR),
        'The number of contracts exceeds minimum limit allowed': (INVALID_COST, TRADE_ERROR),
        'The order amount exceeds the balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'This contract is not live': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class BybitFutureSdk(Base):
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
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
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
        # Opt-in: correct signed timestamps against Bybit's server clock to
        # avoid retCode 10002 on a drifting machine. Off = original behavior.
        self.enable_time_sync = config.get('enable_time_sync', False)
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
        self.session_unauth = BybitFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        self.session_auth = BybitFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet, enable_time_sync=self.enable_time_sync)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if 'retCode' in json and json['retCode'] == 0:
            return True
        return False

    def log(self, message=""):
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
#             if "Order does not meet minimum order value " in str(error):
#                 return self.skip_message
#             if "insufficient balance" in str(error):
#                 return self.skip_message
#             if "position size is zero" in str(error):
#                 return self.skip_message
#             if "This contract is not live" in str(error):
#                 return self.skip_message
#             if "No new positions during delisting" in str(error):
#                 return self.skip_message
#             if "Qty invalid" in str(error):
#                 return self.skip_message 
#             if "current position is zero" in str(error):
#                 return self.skip_message
#             if "The number of contracts exceeds minimum limit allowed" in str(error):
#                 return self.skip_message
#             if "Price invalid" in str(error):
#                 return self.skip_message
#             if "orderQty will be truncated to zero" in str(error):
#                 return self.skip_message
#         # if 'Order does not meet minimum order value 5USDT':
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'category': 'linear', 'settleCoin': 'USDT' , 'limit':200}
            response = self.session_auth.get_positions(params)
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
                raw, candidate_paths=[('result', 'list'), ('list',)],
            )
            out = []
            for r in records:
                try:
                    # Bybit: size is unsigned; side is explicit Buy/Sell;
                    # tradeMode is numeric (0=cross, 1=isolated).
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('size',),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'buy': 'long', 'sell': 'short'},
                        entry_keys=('avgPrice', 'entryPrice'),
                        mark_keys=('markPrice', 'mark_price'),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealisedPnl', 'unrealizedPnl'),
                        liq_keys=('liqPrice', 'liquidationPrice'),
                        notional_keys=('positionValue', 'value', 'notional'),
                        margin_mode_keys=('tradeMode',),
                        margin_mode_map={'0': 'cross', '1': 'isolated'},
                        ts_keys=('updatedTime', 'updateTime', 'timestamp'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']['ask'] if is_ask else cacheDict['value']['bid']
        try:
            params = {'category': 'linear', 'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bid = float(response['result']['b'][0][0])
                ask = float(response['result']['a'][0][0])
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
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
            params = {'category': 'linear', 'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                bid = float(response['result']['b'][0][0])
                ask = float(response['result']['a'][0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=20, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'category': 'linear', 'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'category': 'linear', 'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('result', {}).get('b', [])
            raw_asks = response.get('result', {}).get('a', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """Bybit Futures market trades via `/v5/market/recent-trade` (public)."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'category': 'linear', 'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(),
                    symbol, response, 60,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Bybit Futures wraps trades in `{'retCode': 0, 'result': {'list': [...]}}`.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(
                response, candidate_paths=[('result', 'list')]
            )
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')

                    normalized.append({
                        'price': float(trade.get('price', trade.get('p', 0))),
                        'quantity': float(trade.get('size', trade.get('qty',
                                      trade.get('quantity', trade.get('amount', trade.get('sz', 0)))))),
                        'timestamp': int(trade.get('time', trade.get('timestamp',
                                      trade.get('ts', 0)))),
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            side = side.capitalize()
            if hedged:
                # positionIdx identifies the leg being touched, independent of open/close:
                # Buy-to-open or Buy-to-close-a-short both act on the long leg (1); mirror for short (2).
                is_long_leg = (side == 'Buy') != reduce
                positionIdx = 1 if is_long_leg else 2
            else:
                positionIdx = 0
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            params = {
                "category": "linear",
                "symbol": symbol,
                "side": side,
                "orderType": orderType.capitalize(),
                "qty": str(size),
                "price": str(price),
                "timeInForce": "PostOnly" if force == 'post_only' else "GTC",
                "positionIdx": positionIdx,
                "orderLinkId": clientOid,
            }
            if not hedged:
                # reduceOnly is only meaningful in one-way mode.
                params['reduceOnly'] = reduce
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {"category": "linear", "symbol": symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid:
                params['orderLinkId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"category": "linear", "symbol": symbol}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {"category": "linear", "symbol": symbol}
            if orderId:
                params["orderId"] = orderId
            elif clientOid:
                params["orderLinkId"] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        try:
            params = {"category": "linear", "symbol": symbol}
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {
                "category": "linear",
                "symbol": symbol,
                "buyLeverage": str(leverage),
                "sellLeverage": str(leverage)
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            # 110043: "leverage not modified" — already at that value, treat as success
            if isinstance(response, dict) and response.get('retCode') == 110043:
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'category': 'linear', 'limit':1000}
            response = self.session_unauth.get_instruments_info(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe='1m', start=None, end=None, limit=1000):
        try:
            params = {
                'category': 'linear',
                'symbol': symbol,
                'interval': timeframe,
                'limit': limit
            }
            if start:
                params['start'] = int(start)
            if end:
                params['end'] = int(end)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            interval = _INTERVAL_MAP.get(timeframe)
            if not interval:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.get_klines(symbol, interval, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('result', {}).get('list', [])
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

    def get_funding_rate(self, symbol):
        """Fetch raw settled funding history for a linear perpetual."""
        try:
            params = {'category': 'linear', 'symbol': symbol}
            response = self.session_unauth.get_funding_rate_history(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Read funding and mark price from the current linear ticker."""
        try:
            params = {'category': 'linear', 'symbol': symbol}
            raw = self.session_unauth.get_tickers(params)
            if not self.is_success(raw):
                return self.error_message
            items = (raw.get('result') or {}).get('list') or []
            item = next((row for row in items if isinstance(row, dict)
                         and row.get('symbol') == symbol), None)
            if not item or item.get('fundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(item['fundingRate']),
                'next_funding_time': self._next_funding_ms(item.get('nextFundingTime')),
                'mark_price': self._as_float(item.get('markPrice')),
            }
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'category': 'linear'}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bybit linear perpetuals wrap the list in ``{"result": {"list": [...]}}``.
        Field names differ from canonical (e.g. ``price24hPcnt`` for percent
        change, ``volume24h`` / ``turnover24h`` for base / quote volume, and
        ``bid1Price`` / ``ask1Price`` for top-of-book) so we override the
        default key candidates accordingly.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                # price24hPcnt is a FRACTION (−0.0441 = −4.41%); the shared
                # normalizer expects a percent, so pre-convert it. Feeding it
                # as change_keys too corrupted the derived priceChange.
                if isinstance(r, dict) and 'priceChangePercent' not in r \
                        and 'price24hPcnt' in r:
                    r = dict(r)
                    r['priceChangePercent'] = float(r['price24hPcnt']) * 100
                rec = self.normalize_ticker_record(
                    r,
                    bid_keys=('bidPrice', 'bid1Price', 'bestBidPrice', 'bid'),
                    ask_keys=('askPrice', 'ask1Price', 'bestAskPrice', 'ask'),
                    high_keys=('highPrice', 'highPrice24h', 'high24h', 'high'),
                    low_keys=('lowPrice', 'lowPrice24h', 'low24h', 'low'),
                    vol_keys=('volume', 'volume24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'turnover24h', 'qv'),
                    change_keys=('priceChange', 'change'),
                    change_pct_keys=('priceChangePercent', 'changePct',
                                     'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if rec:
                    self._attach_ticker_funding(
                        rec, r.get('fundingRate'),
                        r.get('nextFundingTime'), r.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Trading linear perpetuals from the instruments feed, keyed by
        the unified symbol (BTCUSDT — Bybit's native form already is that).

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
            tick_size = item['priceFilter']['tickSize']
            qty_step = item['lotSizeFilter']['qtyStep']
            return {
                'pricePrecision': common.decimals_from_step(tick_size),
                'qtyPrecision': common.decimals_from_step(qty_step),
                'tickSize': float(tick_size),
                'qtyStep': float(qty_step),
                'minQty': float(item['lotSizeFilter']['minOrderQty']),
                'maxQty': float(item['lotSizeFilter']['maxOrderQty']),
                'minPrice': float(item['priceFilter']['minPrice']),
                'maxPrice': float(item['priceFilter']['maxPrice']),
                'minTradeUSDT': float(item['lotSizeFilter']['minNotionalValue']),
                'sizeMultiplier': 1.0  # Bybit linear contracts use 1:1 multiplier
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                # Only trading perpetuals
                if info.get('status') and info.get('status') != 'Trading':
                    continue
                if info.get('contractType') and info.get('contractType') != 'LinearPerpetual':
                    continue
                native = info.get('symbol') or ''
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError, KeyError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        result = symbol_details.get('result')
        items = result.get('list', []) if isinstance(result, dict) else []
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
            # Try UNIFIED first (modern Bybit accounts), fall back to CONTRACT (classic)
            for account_type in ('UNIFIED', 'CONTRACT'):
                response = self.session_auth.get_wallet_balance({'accountType': account_type})
                if self.is_success(response):
                    self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                    return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                if order['result']['list'][0]['orderStatus'] in ['Cancelled', 'Filled', 'PartiallyFilledCanceled', 'Rejected']:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self):
        try:
            # Bybit V5 requires one of symbol/baseCoin/settleCoin for
            # category=linear (confirmed by official docs  which
            # defaults settleCoin to 'USDT'). Without it the call errors 10001.
            params = {'category': 'linear', 'settleCoin': 'USDT'}
            result_cancel = self.session_auth.cancel_all_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if orders_id == [] or orders_id is None:
            orders_id = []
            if all_order['result']['list'] is not None:
                for single_order in all_order['result']['list']:
                    order_reduce = single_order['reduceOnly']
                    if single_order['symbol'] != symbol:
                        continue
                    if single_order['side'].upper() != side:
                        continue
                    if order_reduce != reduce:
                        continue
                    if float(single_order['price']) == skip_price:
                        continue
                    orders_id.append(single_order['orderId'])
        if orders_id != []:
            for orderId in orders_id:
                self.cancel_order(symbol, orderId)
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

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "Buy" if is_long else "Sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['result']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['result']['list'][0]['orderStatus']
                if status in ['PartiallyFilled', 'Filled', 'New', 'Triggered', 'Untriggered']:
                    break
                elif status in ['Rejected', 'PartiallyFilledCanceled', 'Cancelled']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "Sell" if is_long else "Buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['result']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['result']['list'][0]['orderStatus']
                if status in ['PartiallyFilled', 'Filled', 'New', 'Triggered', 'Untriggered']:
                    break
                elif status in ['Rejected', 'PartiallyFilledCanceled', 'Cancelled']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice=None, newSize=None, orderId=None, clientOid=None):
        try:
            params = {'category': 'linear', 'symbol': symbol}
            if orderId:
                params['orderId'] = orderId
            elif clientOid and len(clientOid) > 0:
                params['orderLinkId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            if newPrice:
                params['price'] = newPrice
            if newSize:
                params['qty'] = newSize
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'PostOnly'
        is_ask = reduce if is_long else not reduce
        orderType = 'Limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "GTC"
            orderType = 'Market'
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
        """Normalize Bybit order response to unified dict.

        Input:  raw result from get_order / open_position_fill / close_position_limit
                e.g. {result: {list: [{orderId, avgPrice, orderStatus, ...}]}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        try:
            item = raw.get("result", {}).get("list", [{}])[0]
        except (IndexError, TypeError, AttributeError):
            return None
        if not isinstance(item, dict) or "orderId" not in item:
            return None
        return {
            "orderId": item.get("orderId"),
            "avgPrice": item.get("avgPrice"),
            "status": item.get("orderStatus"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "Buy" if is_long else "Sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, placeOrder['result']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['result']['list'][0]['orderStatus']
                if status == 'Filled':
                    return orderStatus
                elif status in ['Rejected', 'PartiallyFilledCanceled', 'Cancelled']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus['result']['list'][0]['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['result']['orderId'], None)
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "Sell" if is_long else "Buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, placeOrder['result']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['result']['list'][0]['orderStatus']
                if status == 'Filled':
                    break
                elif status in ['Rejected', 'PartiallyFilledCanceled', 'Cancelled']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus['result']['list'][0]['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), None, placeOrder['result']['orderId'], None)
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
            params = {'category': 'linear'}
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

BybitFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO