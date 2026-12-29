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
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.coinex import CoinexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_MARKET_TYPE = "FUTURES"

_TIMEFRAME_MAP = {
    '1m': '1min', '3m': '3min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '1hour', '2h': '2hour', '4h': '4hour', '6h': '6hour', '12h': '12hour',
    '1d': '1day', '3d': '3day', '1w': '1week',
}

_LIVE_STATUSES = frozenset(('not_deal', 'part_deal', 'done', 'open', 'partially_filled', 'filled'))
_FILLED_STATUSES = frozenset(('done', 'filled'))
_CANCELLED_STATUSES = frozenset(('cancel', 'canceled', 'part_canceled', 'rejected'))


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
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'balance not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'exceeded': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than min': (OPERATION_FAILED, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'Null Id and Oid': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position size is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class CoinexFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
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
            'get_all_orders': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = CoinexFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = CoinexFutureApi(self.api_key, self.secret, "", self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = False

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if 'code' in json and json['code'] == 0:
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
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             err = str(error).lower()
#             if "balance not enough" in err or "insufficient balance" in err:
#                 return self.skip_message
#             if "no position" in err or "position size is zero" in err:
#                 return self.skip_message
#             if "less than the minimum" in err or "less than min" in err:
#                 return self.skip_message
#             if "exceeded" in err and "leverage" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "Null Id and Oid" in str(error):
#                 return self.skip_message
#             if "order not found" in err:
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
            params = {"market_type": _MARKET_TYPE}
            response = self.session_auth.get_pending_position(params)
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

        Field names on ``/v2/futures/pending-position`` are snake_case and
        several do not match the shared helper's defaults:

        * ``avg_entry_price`` — entry price.
        * ``settle_price`` / ``settle_value`` — mark price and notional
          (both "calculated as mark price" per the docs).
        * ``liq_price`` — liquidation price (``bkr_price`` is the separate
          bankruptcy price, deliberately not used).
        * ``created_at`` / ``updated_at`` — epoch ms, not among the helper's
          default timestamp keys.

        ``side`` is an explicit ``long``/``short`` string and ``close_avbl``
        is unsigned, so the sign is not used to infer direction.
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
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('market',),
                        size_keys=('close_avbl', 'open_interest'),
                        side_from_sign=False,
                        side_keys=('side',),
                        side_map={'long': 'long', 'short': 'short',
                                  'buy': 'long', 'sell': 'short'},
                        entry_keys=('avg_entry_price',),
                        mark_keys=('settle_price',),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealized_pnl',),
                        liq_keys=('liq_price',),
                        notional_keys=('settle_value', 'cml_position_value'),
                        margin_mode_keys=('margin_mode',),
                        margin_mode_map={'cross': 'cross', 'crossed': 'cross',
                                         'isolated': 'isolated'},
                        ts_keys=('updated_at', 'created_at'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=50, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'market': symbol, 'limit': limit, 'interval': '0'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'market': symbol, 'limit': limit, 'interval': '0'}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {})
            depth = data.get('depth', {})
            raw_bids = depth.get('bids', [])
            raw_asks = depth.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {'market': symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """CoinEx v2 returns a list even for a single requested market."""
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw) or not isinstance(raw.get('data'), list):
                return self.error_message
            data = next((row for row in raw['data']
                         if isinstance(row, dict) and row.get('market') == symbol.upper()), None)
            if not data or 'next_funding_rate' not in data:
                return self.error_message
            return {
                'funding_rate': float(data['next_funding_rate']),
                'next_funding_time': self._next_funding_ms(data.get('next_funding_time')),
                'mark_price': float(data.get('mark_price') or 0),
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'market': symbol, 'limit': limit}
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Coinex Futures wraps trades in `{'code': 0, 'data': [...]}`.
        Trade fields: {id, create_time, price, amount, side}. `created_at` is ms.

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
                    timestamp = float(trade.get('created_at', trade.get('create_time', trade.get('time', 0))))
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp = timestamp * 1000

                    is_buyer_maker = None
                    side = trade.get('side')
                    if isinstance(side, str):
                        is_buyer_maker = (side.lower() == 'sell')

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('amount', trade.get('qty', trade.get('size', 0)))),
                        'timestamp': int(timestamp),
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
            params = {'market': symbol, 'limit': 5, 'interval': '0'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                depth = response['data']['depth']
                if not depth.get('asks') or not depth.get('bids'):
                    return 0
                bid = float(depth['bids'][0][0])
                ask = float(depth['asks'][0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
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
            params = {'market': symbol, 'limit': 5, 'interval': '0'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                depth = response['data']['depth']
                if not depth.get('asks') or not depth.get('bids'):
                    return 0, 0
                bid = float(depth['bids'][0][0])
                ask = float(depth['asks'][0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
        except Exception as e:
            return self.log_error(e)

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None):
        try:
            prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
            if clientOid is None:
                clientOid = prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol) + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            # CoinEx futures has no hedge mode and no reduceOnly flag on
            # /futures/order (not in the docs, silently ignored by the
            # exchange). Reducing/closing a position is a separate endpoint
            # that doesn't take `side` -- it closes whatever position exists.
            if reduce:
                params = {
                    "market": symbol,
                    "market_type": _MARKET_TYPE,
                    "type": orderType.lower(),
                    "amount": common.float_to_str(size),
                    "client_id": clientOid,
                }
                if orderType.lower() == 'limit':
                    params['price'] = common.float_to_str(price)
                response = self.session_auth.close_position(params)
            else:
                params = {
                    "market": symbol,
                    "market_type": _MARKET_TYPE,
                    "side": side.lower(),
                    "type": orderType.lower(),
                    "amount": common.float_to_str(size),
                    "client_id": clientOid,
                }
                if orderType.lower() == 'limit':
                    params['price'] = common.float_to_str(price)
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
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            if orderId is not None:
                params = {"market": symbol, "order_id": int(orderId)}
                response = self.session_auth.get_order_status(params)
                if self.is_success(response):
                    self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId), response, 300)
                    return response
                raise Exception(response)
            else:
                params = {"market": symbol, "market_type": _MARKET_TYPE, "client_id": str(clientOid), "limit": 10}
                response = self.session_auth.get_pending_orders(params)
                if self.is_success(response):
                    self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(clientOid), response, 300)
                    return response
                raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"market_type": _MARKET_TYPE, "limit": 100}
            if symbol:
                params['market'] = symbol
            response = self.session_auth.get_pending_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId is not None:
                params = {"market": symbol, "market_type": _MARKET_TYPE, "order_id": int(orderId)}
                response = self.session_auth.cancel_order(params)
            elif clientOid is not None:
                params = {"market": symbol, "market_type": _MARKET_TYPE, "client_id": str(clientOid)}
                response = self.session_auth.cancel_order_by_client_id(params)
            else:
                raise Exception("Null Id and Oid")
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                params = {"market": symbol, "market_type": _MARKET_TYPE, "order_ids": [int(i) for i in orderId]}
                response = self.session_auth.cancel_batch_orders(params)
                if self.is_success(response):
                    return response
                raise Exception(response)
            elif len(clientOid) > 0:
                last = self.error_message
                for cid in clientOid:
                    last = self.cancel_order(symbol, clientOid=cid)
                return last
            else:
                raise Exception("Null Id and Oid")
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbol=None, side=None):
        try:
            if not symbol:
                raise Exception("market is required for cancel_all_orders")
            params = {"market": symbol, "market_type": _MARKET_TYPE}
            if side:
                params['side'] = side.lower()
            response = self.session_auth.cancel_all_orders(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross'):
        try:
            params = {
                "market": symbol,
                "market_type": _MARKET_TYPE,
                "margin_mode": marginMode,
                "leverage": int(leverage),
            }
            response = self.session_auth.adjust_leverage(params)
            if self.is_success(response):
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
            response = self.session_unauth.get_market()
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
            response = self.session_unauth.get_tickers()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        CoinEx futures ``/v2/futures/ticker`` wraps the list in ``{"data": [...]}``.
        A real row is::

            {"market": "BTCUSDT", "last": "64649", "open": "64158",
             "close": "64649", "high": "64980", "low": "63865",
             "volume": "970.118", "value": "62617841.2658",
             "index_price": "64694.12", "mark_price": "64646",
             "volume_buy": "25.1317", "volume_sell": "37.4286",
             "open_interest_volume": "1069.134", "period": 86400}

        ``volume`` is base and ``value`` is quote. The feed carries no
        top-of-book, no timestamp and no change field, so bid/ask/timestamp
        stay 0 — use ``get_orderbook``/``get_price`` for top-of-book. The 24h
        change is derived from ``last - open`` rather than left at zero.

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
                if not isinstance(r, dict):
                    continue
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol', 'market'),
                    vol_keys=('volume', 'vol'),
                    quote_vol_keys=('value', 'quoteVolume', 'amount', 'qv'),
                    # CoinEx v2 publishes no change field - derived below.
                    change_keys=('priceChange', 'change'),
                    change_pct_keys=('priceChangePercent', 'changePct',
                                     'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if not rec:
                    continue
                # Derive the 24h change from open/last so the field is not a
                # misleading zero on a market that clearly moved.
                if not rec.get('priceChange'):
                    last = rec.get('lastPrice') or 0.0
                    open_px = rec.get('openPrice') or 0.0
                    if last and open_px:
                        rec['priceChange'] = last - open_px
                        rec['priceChangePercent'] = (last - open_px) / open_px * 100.0
                normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time=None, end_time=None, limit=200):
        try:
            period = _TIMEFRAME_MAP.get(timeframe, timeframe)
            params = {
                "market": symbol,
                "period": period,
                "limit": int(limit),
            }
            if start_time:
                params['start_time'] = int(start_time)
            if end_time:
                params['end_time'] = int(end_time)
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
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c.get('created_at', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('open', 0)),
                    float(c.get('high', 0)),
                    float(c.get('low', 0)),
                    float(c.get('close', 0)),
                    # CoinEx v2: volume = base, value = quote — unified slots
                    # are [volume, quoteVolume], previously mapped reversed.
                    float(c.get('volume', 0)),
                    float(c.get('value', 0)),
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Linear contracts from the market feed, keyed by the exchange
        market name (CoinEx perpetual markets are the bare base, e.g. BTC —
        that is also the form every other method accepts here).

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

        def _process_symbol_info(info):
            tick_size = str(info.get('tick_size', '0'))
            min_amount = str(info.get('min_amount', '0'))
            try:
                price_precision = common.decimals_from_step(tick_size)
            except Exception:
                price_precision = int(info.get('quote_ccy_precision', 0) or 0)
            try:
                qty_precision = common.decimals_from_step(min_amount)
            except Exception:
                qty_precision = int(info.get('base_ccy_precision', 0) or 0)
            leverage_list = info.get('leverage') or []
            try:
                min_lever = int(leverage_list[0]) if leverage_list else 1
                max_lever = int(leverage_list[-1]) if leverage_list else 1
            except Exception:
                min_lever = 1
                max_lever = 1
            return {
                "mintradeUSDT": 5,
                "minLever": min_lever,
                "maxLever": max_lever,
                "maxtradingQty": None,
                "minStepQty": float(min_amount) if min_amount else 0,
                "minStepPrice": float(tick_size) if tick_size else 0,
                "qtyPrecision": qty_precision,
                "pricePrecision": price_precision,
                "sizeMultiplier": float(min_amount) if min_amount else 0,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('market')
                if not native:
                    continue
                if info.get('contract_type') and info['contract_type'] != 'linear':
                    continue
                key = _precision_key(native)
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
            response = self.session_auth.get_balance()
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
                status = (order.get('data') or {}).get('status', '')
                if status in _FILLED_STATUSES or status in _CANCELLED_STATUSES:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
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
            order_list = all_order.get('data') or []
            for single_order in order_list:
                if single_order.get('market') != symbol:
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                if float(single_order.get('price', 0)) == skip_price:
                    continue
                orders_id.append(single_order['order_id'])
        if orders_id != []:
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
            orderStatus = self.get_order(symbol, placeOrder['data']['order_id'])
            if self.is_success(orderStatus):
                status = (orderStatus.get('data') or {}).get('status', '')
                if status in _LIVE_STATUSES:
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['order_id'])
            if self.is_success(orderStatus):
                status = (orderStatus.get('data') or {}).get('status', '')
                if status in _LIVE_STATUSES:
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            if orderId is None:
                raise Exception("Null Id and Oid")
            params = {
                "market": symbol,
                "market_type": _MARKET_TYPE,
                "order_id": int(orderId),
                "amount": common.float_to_str(newSize),
                "price": common.float_to_str(newPrice),
            }
            response = self.session_auth.modify_order(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            orderType = 'market'
        while placeOrder == self.error_message:
            currentPrice = self.get_price(symbol, is_ask)
            if currentPrice == 0:
                sleep(0.4)
                continue
            currentPrice = common.update_precision(float(currentPrice), price_precision)
            placeOrder = self.place_order(symbol, qty, currentPrice, side, reduce, orderType=orderType)
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(0.09)
        return placeOrder

    @staticmethod
    def order_normalize(raw):
        """Normalize CoinEx order response to unified dict.

        Input:  nested dict {code, data: {order_id, price, status}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   CoinEx uses 'done' for filled status.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "order_id" not in data:
            return None
        return {
            "orderId": data.get("order_id"),
            "avgPrice": data.get("price"),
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
            orderStatus = self.get_order(symbol, placeOrder['data']['order_id'])
            if self.is_success(orderStatus):
                status = (orderStatus.get('data') or {}).get('status', '')
                if status in _FILLED_STATUSES:
                    return orderStatus
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['data']['order_id'])
                    if replaceOrder == self.skip_message:
                        return orderStatus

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
            orderStatus = self.get_order(symbol, placeOrder['data']['order_id'])
            if self.is_success(orderStatus):
                status = (orderStatus.get('data') or {}).get('status', '')
                if status in _FILLED_STATUSES:
                    break
                elif status in _CANCELLED_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, placeOrder['data']['order_id'])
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
            params = {"market_type": _MARKET_TYPE, "limit": int(limit)}
            if symbol:
                params['market'] = symbol
            if startTime:
                params['start_time'] = int(startTime)
            if endTime:
                params['end_time'] = int(endTime)
            response = self.session_auth.get_finished_position(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

CoinexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO