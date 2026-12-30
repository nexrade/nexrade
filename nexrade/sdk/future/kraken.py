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
from math import isfinite
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.kraken import KrakenFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Kraken Futures uses XBT for Bitcoin and PF_/PI_ prefixed symbols.
_BASE_MAP_TO_KRAKEN = {"BTC": "XBT"}
_BASE_MAP_FROM_KRAKEN = {v: k for k, v in _BASE_MAP_TO_KRAKEN.items()}
_KRAKEN_PREFIX_RE = re.compile(r"^(PF|PI|FF|FI)_")
_CANONICAL_SYMBOL_RE = re.compile(r"^([A-Z0-9]+?)(USDT|USDC|USD)$")
_KRAKEN_SYMBOL_RE = re.compile(r"^(PF|PI|FF|FI)_([A-Z0-9]+?)(USD|USDT|USDC)$")

_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '4h': '4h', '12h': '12h',
    '1d': '1d', '1w': '1w',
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
    'contract_size_field': 'contractSize',  # base-asset units per contract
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
        'already canceled': (ORDER_CLOSED, CANCEL_ERROR),
        'alreadycancelled': (ORDER_CLOSED, CANCEL_ERROR),
        'belowminimum': (INVALID_COST, TRADE_ERROR),
        'insufficient funds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'insufficientfunds': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalidprice': (INVALID_PRICE, TRADE_ERROR),
        'invalidSize': (INVALID_SIZE, TRADE_ERROR),
        'minimum size': (INVALID_COST, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'nopositions': (POSITION_NOT_FOUND, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'ordernotfound': (OPERATION_FAILED, TRADE_ERROR),
        'postwouldexecute': (OPERATION_FAILED, TRADE_ERROR),
        'tick': (OPERATION_FAILED, TRADE_ERROR),
        'wouldcausedeleverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'wouldnotreduce': (REDUCE_ONLY_REJECTED, TRADE_ERROR),
    },
}

class KrakenFutureSdk(Base):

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
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = KrakenFutureApi(
            "", "", timeout=self.timeout, scraping=self.scraping,
            testnet=self.testnet
        )
        self.session_auth = KrakenFutureApi(
            self.api_key, self.secret, timeout=self.timeout, proxies=self.proxies,
            testnet=self.testnet
        )
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = False

    def reformat_symbol(self, symbol):
        if not symbol:
            return symbol
        if _KRAKEN_PREFIX_RE.match(symbol):
            return symbol
        m = _CANONICAL_SYMBOL_RE.match(symbol)
        if not m:
            return symbol
        base = _BASE_MAP_TO_KRAKEN.get(m.group(1), m.group(1))
        return f"PF_{base}USD"

    def unformat_symbol(self, kraken_symbol):
        """``PF_XBTUSD`` → ``BTCUSDT``.

        Upper-cased first: the tickers/instruments feeds return uppercase
        symbols, but ``openpositions`` returns them LOWERCASE (``pf_xbtusd``),
        and an anchored uppercase-only match would silently pass those through
        unconverted.
        """
        if not kraken_symbol:
            return kraken_symbol
        m = _KRAKEN_SYMBOL_RE.match(str(kraken_symbol).upper())
        if not m:
            return kraken_symbol
        base = _BASE_MAP_FROM_KRAKEN.get(m.group(2), m.group(2))
        return f"{base}USDT"

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if json.get('status','') == 'REJECTED':
            return False
        if json.get('result') == 'success' :
            # orders = json.get("orders", [])
            # for order_item in orders:
            #     if order_item.get("status", "") == "REJECTED":
            #         return False
            if json.get("sendStatus", {}).get("status") == "invalidSize":
                return False
            
            if json.get("sendStatus", {}).get("status") == "wouldNotReducePosition":
                return False
            return True
        if json.get('result') == 'error':
            return False
        # History endpoints omit `result` entirely; treat absence of error keys as success.
        return 'error' not in json and 'errors' not in json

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
#             if 'insufficientfunds' in err or 'insufficient funds' in err:
#                 return self.skip_message
#             if 'wouldcausedeleverage' in err or 'wouldnotreduce' in err:
#                 return self.skip_message
#             if 'nopositions' in err or 'no position' in err:
#                 return self.skip_message
#             if 'belowminimum' in err or 'minimum size' in err:
#                 return self.skip_message
#             if 'invalidprice' in err and 'tick' in err:
#                 return self.skip_message
#             if 'postwouldexecute' in err:
#                 return self.skip_message
#             if 'invalidSize' in err:
#                 return self.skip_message
#             # if 'rejected' in err:
#             #     return self.skip_message
#
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'ordernotfound' in err or 'order not found' in err:
#                 return self.skip_message
#             if 'alreadycancelled' in err or 'already canceled' in err:
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION, self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION, self._cache_key(),
self._user_key(''), response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Return open positions in the unified nexrade position schema
        (see ``nexrade.utils.normalize._UNIFIED_POSITION_KEYS``).
        Empty list on error or when no positions are open.

        ``/openpositions`` rows are flat, e.g.::

            {"side": "long", "symbol": "pf_ftmusd", "price": "0.4921",
             "fillTime": "2023-02-22T11:37:16.685Z", "size": "1",
             "unrealizedFunding": "-8.15e-8", "maxFixedLeverage": "1.0"}

        Three Kraken quirks are handled here:

        * ``symbol`` comes back LOWERCASE on this endpoint (``pf_ftmusd``)
          while tickers/instruments return uppercase, so it is normalised to
          the canonical form explicitly.
        * ``fillTime`` is an ISO-8601 STRING, not an epoch number, so the
          shared helper cannot parse it — it is converted to ms here.
        * Kraken publishes no notional on this endpoint, so it is derived from
          ``|size| * price``.
        """
        try:
            raw = self.my_position(delay)
            if not self.is_success(raw):
                return []
            records = self.unwrap_positions_response(
                raw, candidate_paths=[('openPositions',), ('result',), ('data',)],
            )
            out = []
            for r in records:
                try:
                    rec_in = dict(r) if isinstance(r, dict) else r
                    if isinstance(rec_in, dict):
                        native = rec_in.get('symbol')
                        if native:
                            rec_in['symbol'] = self.unformat_symbol(native)
                        # fillTime is ISO-8601; pre-convert to epoch ms so the
                        # shared helper (numeric-only) can pick it up.
                        fill = rec_in.get('fillTime')
                        if isinstance(fill, str) and fill:
                            try:
                                iso = fill.replace('Z', '+00:00')
                                rec_in['fillTime'] = int(
                                    datetime.fromisoformat(iso).timestamp() * 1000)
                            except ValueError:
                                rec_in.pop('fillTime', None)
                    rec = self.normalize_position_record(
                        rec_in,
                        size_keys=('size',),
                        side_from_sign=False,
                        side_keys=('side', 'posSide'),
                        side_map={'long': 'long', 'short': 'short'},
                        entry_keys=('price', 'entryPrice'),
                        leverage_keys=('maxFixedLeverage', 'leverage'),
                        # `unrealizedFunding` is accrued funding, NOT PnL, so
                        # it must not feed this slot; `unrealizedPnl` is the
                        # real field (present on every documented sample).
                        pnl_keys=('unrealizedPnl', 'unrealisedPnl', 'pnl'),
                        notional_keys=('positionValue', 'value', 'notional', 'marketValue'),
                        ts_keys=('fillTime', 'timestamp', 'updateTime'),
                    )
                    if not rec:
                        continue
                    # Kraken reports no notional on /openpositions; derive it
                    # so cross-exchange position sizing stays comparable.
                    if not rec.get('notional'):
                        try:
                            rec['notional'] = abs(float(rec.get('contracts') or 0)) * \
                                float(rec.get('entryPrice') or 0)
                        except (TypeError, ValueError):
                            pass
                    out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(),
                    symbol, response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            # Extract orderbook - Kraken may have dynamic pair key in result
            ob = None
            if 'orderBook' in response:
                ob = response['orderBook']
            elif 'result' in response:
                result = response['result']
                if isinstance(result, dict):
                    # Try to find the orderbook in result
                    for key, value in result.items():
                        if isinstance(value, dict) and ('bids' in value or 'asks' in value):
                            ob = value
                            break

            if not ob:
                return self.error_message

            raw_bids = ob.get('bids', [])
            raw_asks = ob.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Current relative rate for this perpetual, not history or a prediction.

        The REST ticker has no explicit upcoming funding timestamp.
        """
        try:
            native = self.reformat_symbol(symbol)
            raw = self.get_tickers(delay=0)
            if not native or not self.is_success(raw):
                return self.error_message
            item = next((row for row in raw.get('tickers') or []
                         if isinstance(row, dict) and row.get('symbol') == native
                         and row.get('tag') == 'perpetual'), None)
            if not item or isinstance(item.get('relativeFundingRate'), bool):
                return self.error_message
            try:
                rate = float(item.get('relativeFundingRate'))
            except (TypeError, ValueError, OverflowError):
                return self.error_message
            if not isfinite(rate):
                return self.error_message
            mark = item.get('markPrice')
            mark = self._as_float(mark) if not isinstance(mark, bool) else 0.0
            return {
                'funding_rate': rate,
                'next_funding_time': 0,
                'mark_price': mark if isfinite(mark) else 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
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
        Kraken Futures' real response shape is
        `{'result': 'success', 'history': [{time, trade_id, price, size, side, ...}]}`.
        `time` is an ISO 8601 string, not ms.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        from datetime import datetime
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []

            trades = self.unwrap_trades_response(response)
            if (not isinstance(trades, list) or not trades) and isinstance(response, dict):
                for key, val in response.items():
                    if key in ('result', 'last', 'serverTime', 'error', 'errors'):
                        continue
                    if isinstance(val, list) and val:
                        trades = val
                        break

            if not isinstance(trades, list) or not trades:
                return []

            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's')

                    # `time` on Kraken futures is an ISO 8601 timestamp.
                    ts_raw = trade.get('time', trade.get('timestamp', trade.get('ts', 0)))
                    timestamp = 0
                    if isinstance(ts_raw, (int, float)):
                        timestamp = int(ts_raw)
                        if 0 < timestamp < 10**12:
                            timestamp *= 1000
                    elif isinstance(ts_raw, str) and ts_raw:
                        try:
                            iso = ts_raw.replace('Z', '+00:00')
                            timestamp = int(datetime.fromisoformat(iso).timestamp() * 1000)
                        except Exception:
                            timestamp = 0

                    normalized.append({
                        'price': float(trade.get('price', trade.get('p', 0))),
                        'quantity': float(trade.get('size', trade.get('qty',
                                      trade.get('quantity', trade.get('amount', 0))))),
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
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0
                if float(v['bid']) > float(v['ask']):
                    return 0
                return float(v['ask']) if is_ask else float(v['bid'])
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                ob = response.get('orderBook', {})
                bids = ob.get('bids') or []
                asks = ob.get('asks') or []
                if not bids or not asks:
                    return 0
                # Kraken returns bids ASCENDING (worst bid first) and asks
                # descending — index [0] on bids is the WEAKEST bid, not the
                # best. max/min are order-independent and correct for either
                # arrangement (live-verified: PF_RAREUSD bids[0]=0.003974
                # while the best bid was 0.019717 at the end of the list).
                bid = max(float(b[0]) for b in bids)
                ask = min(float(a[0]) for a in asks)
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(),
                    symbol, {"bid": bid, "ask": ask}, 30,
                )
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0, 0
                if float(v['bid']) >= float(v['ask']):
                    return 0, 0
                return float(v['bid']), float(v['ask'])
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                ob = response.get('orderBook', {})
                bids = ob.get('bids') or []
                asks = ob.get('asks') or []
                if not bids or not asks:
                    return 0, 0
                # Same ordering trap as get_price: bids come back ascending
                # (worst first), so bids[0][0] is NOT the best bid.
                bid = max(float(b[0]) for b in bids)
                ask = min(float(a[0]) for a in asks)
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(),
                    symbol, {"bid": bid, "ask": ask}, 30,
                )
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        try:
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = (
                    prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
                    + "{:0>2d}".format(datetime.now().hour)
                    + str(common.random_digits(10))
                )
            # Map orderType + force → Kraken orderType
            ot = orderType.lower()
            f = force.lower()
            if ot == 'market':
                kraken_order_type = 'mkt'
            elif f in ('post_only', 'post', 'postonly'):
                kraken_order_type = 'post'
            elif f in ('ioc', 'immediate_or_cancel'):
                kraken_order_type = 'ioc'
            else:
                kraken_order_type = 'lmt'

            params = {
                'orderType': kraken_order_type,
                'symbol': self.reformat_symbol(symbol),
                'side': side.lower(),
                'size': common.float_to_str(size),
                'cliOrdId': clientOid,
            }
            if kraken_order_type != 'mkt':
                params['limitPrice'] = common.float_to_str(price)
            if reduce:
                params['reduceOnly'] = 'true'

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
                # status = response.get('sendStatus', {}).get('status', '')
                # if status in ('placed', 'partiallyFilled', 'filled', 'edited'):
                #     return response
                # if status in ('insufficientAvailableFunds', 'wouldNotReducePosition',
                #               'postWouldExecute', 'iocWouldNotExecute',
                #               'marketSuspended', 'invalidPrice', 'invalidSize'):
                #     return self.skip_message
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        cache_key = self._user_key(orderId or clientOid) if (orderId or clientOid) else None
        if delay > 0 and cache_key:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if orderId:
                # Kraken's orders/status takes a REPEATED-KEY list
                # (``orderIds=a&orderIds=b``), like 
                # urlencode_with_array_repeat. A comma-joined single value is
                # NOT accepted; the API client urlencodes with doseq=True so
                # the list expands correctly at send time.
                ids = [x.strip() for x in str(orderId).split(',') if x.strip()]
                params['orderIds'] = ids if len(ids) > 1 else ids[0]
            elif clientOid:
                ids = [x.strip() for x in str(clientOid).split(',') if x.strip()]
                params['cliOrdIds'] = ids if len(ids) > 1 else ids[0]
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_status(params)
            if self.is_success(response) or response.get('status') == 'success':
                if cache_key:
                    self.redis_cache.save_data(
                        self.redis_cache.ORDER_DETAIL, self._cache_key(),
                        cache_key, response, 300,
                    )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS, self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_open_orders({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS, self._cache_key(),
                    cache_key, response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {}
            if orderId:
                params['order_id'] = str(orderId)
            elif clientOid:
                params['cliOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        # Cancel only the specified orders. Kraken's cancel-all endpoint would
        # wipe EVERY order on the symbol, so iterate the id/cliOrdId lists and
        # cancel each individually (batch-cancel-by-id semantics).
        # Use cancel_all_orders() for an intentional cancel-all.
        try:
            orderId = orderId or []
            clientOid = clientOid or []
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            results = []
            if len(orderId) > 0:
                for oid in orderId:
                    results.append(self.session_auth.cancel_order({'order_id': str(oid)}))
            else:
                for coid in clientOid:
                    results.append(self.session_auth.cancel_order({'cliOrdId': str(coid)}))
            for result in results:
                if self.is_success(result):
                    return {'result': 'success', 'data': results}
            return self.error_message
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

    def set_leverage(self, symbol, leverage):
        try:
            params = {
                'symbol': self.reformat_symbol(symbol),
                'maxLeverage': str(leverage),
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_instruments_info({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(),
                    "", response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER, self._cache_key(),
                    "", response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Kraken futures "/derivatives/api/v3/tickers" wraps records in
        {"tickers": [...]}. Symbols are like PF_XBTUSD; unformat_symbol
        maps them back to canonical BTCUSDT (strips PF_ prefix and
        XBT -> BTC). change24h is the 24h percent change, vol24h
        is base, volumeQuote is quote, and last / bid / ask
        are the canonical last / bid / ask prices.

        Two field names need explicit mapping: high24h / low24h are not in
        the shared helper's default key tuples, and lastTime is an ISO-8601
        STRING rather than an epoch number, so it is converted here.
        Active perpetuals accrue relativeFundingRate until the next UTC
        hour. Anchor that boundary to serverTime, including on cache hits.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[('tickers',), ('result',), ('data',)]
            )
            # lastTime dates the last trade, not the funding snapshot. Never
            # advance a cached quote to the next hour using the local clock.
            settlement = 0
            server_time = raw.get('serverTime') if isinstance(raw, dict) else None
            if isinstance(server_time, str):
                try:
                    # Only whole seconds matter; Kraken sends variable fractions.
                    stamp = re.sub(r'\.\d+', '', server_time).replace('Z', '+00:00')
                    snapshot = datetime.fromisoformat(stamp)
                    if snapshot.tzinfo is not None:
                        settlement = (int(snapshot.timestamp()) // 3600 + 1) * 3_600_000
                except (ValueError, OverflowError, OSError):
                    pass
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                native = r.get('symbol') or r.get('pair')
                r = dict(r)
                if native and hasattr(self, 'unformat_symbol'):
                    r['symbol'] = self.clean_symbol(self.unformat_symbol(native))
                last_time = r.get('lastTime')
                if isinstance(last_time, str) and last_time:
                    try:
                        r['lastTime'] = int(datetime.fromisoformat(
                            last_time.replace('Z', '+00:00')).timestamp() * 1000)
                    except ValueError:
                        r.pop('lastTime', None)
                rec = self.normalize_ticker_record(
                    r,
                    open_keys=('openPrice', 'open24h', 'open'),
                    high_keys=('highPrice', 'high24h', 'high'),
                    low_keys=('lowPrice', 'low24h', 'low'),
                    # Kraken derivatives ticker uses vol24h (base volume) and
                    # volumeQuote (quote volume); change24h is the 24h PERCENT
                    # change, so it must not feed the absolute-change slot.
                    vol_keys=('vol24h', 'volume', 'volume24h', 'v'),
                    quote_vol_keys=('volumeQuote', 'quoteVolume', 'amount', 'qv'),
                    change_keys=('priceChange', 'change'),
                    change_pct_keys=('priceChangePercent', 'change24h',
                                     'changePct', 'change_percent'),
                    ts_keys=('lastTime', 'timestamp', 'ts', 't'),
                )
                if rec:
                    if r.get('tag') == 'perpetual' and not r.get('suspended'):
                        self._attach_ticker_funding(
                            rec, r.get('relativeFundingRate'), settlement, r.get('markPrice'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []


    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            # Kraken charts resolutions: 1m,5m,15m,30m,1h,4h,12h,1d,1w
            resolution_map = {
                '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
                '1h': '1h', '4h': '4h', '12h': '12h',
                '1d': '1d', '1D': '1d', '1w': '1w', '1W': '1w',
            }
            resolution = resolution_map.get(str(timeframe), str(timeframe))
            params = {
                'tick_type': 'trade',
                'symbol': self.reformat_symbol(symbol),
                'resolution': resolution,
            }
            if start_time:
                params['from'] = int(start_time) // 1000 if int(start_time) > 10**12 else int(start_time)
            if end_time:
                params['to'] = int(end_time) // 1000 if int(end_time) > 10**12 else int(end_time)
            response = self.session_unauth.get_kline(params)
            if isinstance(response, dict) and 'candles' in response:
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not isinstance(response, dict) or 'candles' not in response:
                return self.error_message
            candles = response.get('candles', [])
            normalized = []
            for c in candles:
                ts = int(c.get('time', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('open', 0)),
                    float(c.get('high', 0)),
                    float(c.get('low', 0)),
                    float(c.get('close', 0)),
                    float(c.get('volume', 0)),
                    0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Kraken perpetual instruments, double-keyed.

        Each linear perpetual (PF_*) is indexed by BOTH its Kraken-native
        symbol (PF_XBTUSD) and the canonical form (BTCUSDT, via
        ``unformat_symbol``). Inverse perpetuals (PI_*) are USD-margined and
        behave differently; mapping them onto the canonical USDT key would
        overwrite the linear entry, so they stay native-keyed only.

        Mirrors ``nexrade.sdk.future.mexc.get_precision`` for lookups:
        ``symbol=None`` returns everything; a single symbol (either key form)
        returns just that entry, falling back to the cached PRECISIONS record
        when the instruments feed has no match. Unknown symbols return ``{}``.
        ``delay`` is the freshness window for the instruments feed.

        Key semantics (matching MEXC's unified schema):

        * ``sizeMultiplier`` / ``contractSize`` — base-asset units per contract.
        * ``minStepQty`` / ``minQty`` / ``qtyStep`` — smallest size step in
          CONTRACTS (10^-cvtp), because ``place_order`` sends ``size`` in
          contract units.
        * ``mintradingQty`` — that step in base units (contractSize × 10^-cvtp).
        * ``mintradeUSDT`` / ``minTradeUSDT`` — that minimum priced in USDT via
          live tickers. ``impactMidSize`` is a base-coin impact threshold, NOT
          a USDT floor; storing it raw made PF_XBTUSD look like $0.08 min and
          PF_DOGEUSD look like $45k min.
        * ``maxtradingQty`` / ``maxPositionUSDT`` — Kraken publishes no
          per-order max (only ``maxPositionSize``, the total position cap).
          Both left unset rather than masquerading as order limits.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('_', '').replace('-', '')

        # Build a ticker lookup so we can price base-coin quantities in USDT,
        # matching MEXC's approach.  Tickers use uppercase native keys.
        ticker_prices = {}
        try:
            tickers = self.get_tickers(delay)
            if isinstance(tickers, dict) and self.is_success(tickers):
                for t in tickers.get('tickers', []):
                    if isinstance(t, dict):
                        tsym = t.get('symbol', '')
                        bid = t.get('bid') or t.get('last') or 0
                        if tsym:
                            try:
                                ticker_prices[str(tsym).upper()] = float(bid)
                            except (TypeError, ValueError):
                                pass
        except Exception:
            pass

        def _process_symbol_info(info):
            sym = info.get('symbol', '')
            tick_size = info.get('tickSize')
            try:
                contract_size = float(info.get('contractSize') or 1)
            except (TypeError, ValueError):
                contract_size = 1.0
            if contract_size <= 0:
                contract_size = 1.0
            price_precision = (
                common.get_precision_float(float(tick_size))
                if tick_size is not None else 2
            )
            qty_precision = int(info.get('contractValueTradePrecision') or 0)
            # Order size is in CONTRACTS, and cvtp fixes its decimal places: the
            # smallest tradeable step is 10^-cvtp contracts (cvtp=4 → 0.0001
            # contracts, cvtp=0 → 1 contract, cvtp=1 → 0.1 contracts). The same
            # step in base-asset units is contractSize * 10^-cvtp.
            step_contracts = 10.0 ** -qty_precision
            min_base_qty = step_contracts * contract_size
            # Price the minimum in USDT using the live bid, not impactMidSize
            # (which is a base-coin impact-calculation threshold).
            bid_price = ticker_prices.get(str(sym).upper(), 0)
            min_trade_usdt = min_base_qty * bid_price if bid_price > 0 else 0.0
            margin_levels = info.get('marginLevels') or [{}]
            initial_margin = margin_levels[0].get('initialMargin') if margin_levels else None
            if initial_margin and float(initial_margin) > 0:
                max_lever = int(1 / float(initial_margin))
            else:
                max_lever = 50
            return {
                'pricePrecision': int(price_precision),
                'qtyPrecision': int(qty_precision) if qty_precision >= 0 else 0,
                'minStepPrice': float(tick_size) if tick_size is not None else 0,
                'tickSize': float(tick_size) if tick_size is not None else 0,
                'contractSize': contract_size,
                'sizeMultiplier': contract_size,
                'minStepQty': step_contracts,
                'minQty': step_contracts,
                'qtyStep': step_contracts,
                'mintradingQty': min_base_qty,
                'minTradeUSDT': min_trade_usdt,
                'mintradeUSDT': min_trade_usdt,
                'minLever': 1,
                'maxLever': max_lever,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                sym = info.get('symbol', '')
                if not sym:
                    continue
                # Only include perpetual (PF_*) and inverse perpetual (PI_*) for now.
                if not (sym.startswith('PF_') or sym.startswith('PI_')):
                    continue
                try:
                    entry = _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue
                yield str(sym), sym, entry  # always indexed by Kraken-native symbol
                if sym.startswith('PF_'):
                    # ...plus the canonical (BTCUSDT-style) key for linears.
                    yield self.unformat_symbol(sym), sym, entry

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('instruments', [])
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
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_wallet_balance({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(),
self._user_key(''), response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = self._extract_status(order)
                if status in ('CANCELLED', 'CANCELED', 'FILLED', 'REJECTED',
                              'UNTRIGGERED'):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=None,
                           skip_price=0, all_order=None):
        skipNewOrder = False
        orders_id = orders_id or []
        all_order = all_order or {}
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if not orders_id:
            orders_id = []
            for o in all_order.get('openOrders', []):
                if o.get('symbol') != re_symbol:
                    continue
                if str(o.get('side', '')).upper() != side.upper():
                    continue
                if bool(o.get('reduceOnly', False)) != bool(reduce):
                    continue
                price = o.get('limitPrice') or o.get('price') or 0
                if float(price) == skip_price:
                    continue
                orders_id.append(o.get('order_id') or o.get('orderId'))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, oid)
            sleep(1)

    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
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

    def _extract_order_id(self, place_order_response):
        if not isinstance(place_order_response, dict):
            return None
        ss = place_order_response.get('sendStatus') or {}
        order_id = ss.get('order_id') or ss.get('orderId')
        if order_id:
            return order_id
        record = self._order_item(place_order_response)
        return record.get('orderId') or record.get('order_id') if record else None

    @staticmethod
    def _order_item(order_status_response):
        """First order record from an orders/status response, flattened.

        Kraken's ``orders/status`` nests the order fields one level deeper
        than the status (live-verified)::

            {'orders': [{'order': {'orderId', 'side', 'quantity', 'filled',
                                   'limitPrice', ...},
                         'status': 'ENTERED_BOOK',
                         'updateReason': None, 'error': None}]}

        Older feeds returned flat records. Merging the nested ``order`` dict
        over the record gives callers one dict with BOTH ``status`` and
        ``limitPrice`` regardless of shape — reading ``limitPrice`` straight
        off the record always yielded 0 on the nested shape, silently
        disabling the amend-to-follow loops.
        """
        if not isinstance(order_status_response, dict):
            return None
        orders = (order_status_response.get('orders')
                  or order_status_response.get('result', {}).get('orders')
                  or [])
        if not orders or not isinstance(orders[0], dict):
            return None
        record = orders[0]
        inner = record.get('order')
        if isinstance(inner, dict):
            record = {**record, **inner}
        return record

    def _extract_status(self, order_status_response):
        """Upper-cased order status.

        The live feed uses UPPER_SNAKE statuses (``ENTERED_BOOK``, ``FILLED``,
        ``CANCELLED``) while the older endpoints used lowercase camelCase
        (``open``, ``partiallyFilled``); callers compare against the
        upper-cased spellings of both.
        """
        record = self._order_item(order_status_response)
        if record:
            return str(record.get('status') or '').upper()
        return ''

    def _extract_price(self, order_status_response):
        record = self._order_item(order_status_response)
        if record:
            return record.get('limitPrice') or record.get('price') or 0
        return 0

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            print (placeOrder)
            order_id = self._extract_order_id(placeOrder)
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
  
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                # _extract_status upper-cases; ENTERED_BOOK is the live
                # resting state, 'open' the legacy spelling.
                if status in ('OPEN', 'UNTRIGGERED', 'FILLED',
                              'PARTIALLYFILLED', 'ENTERED_BOOK'):
                    break
                elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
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
            order_id = self._extract_order_id(placeOrder)
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            print (orderStatus)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                # _extract_status upper-cases; ENTERED_BOOK is the live
                # resting state, 'open' the legacy spelling.
                if status in ('OPEN', 'UNTRIGGERED', 'FILLED',
                              'PARTIALLYFILLED', 'ENTERED_BOOK'):
                    break
                elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None,
                     newClientOid=None):
        try:
            params = {}
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['cliOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            if newPrice is not None:
                params['limitPrice'] = common.float_to_str(newPrice)
            if newSize is not None:
                params['size'] = common.float_to_str(newSize)
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = 'gtc'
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

    @staticmethod
    def order_normalize(raw):
        """Normalize Kraken order response to unified dict.

        Input:  {result, orders: [{order: {orderId, limitPrice, ...}},
                 status]}  — the live ``orders/status`` shape nests the order
                 fields one level deeper and uses camelCase ``orderId``;
                 older flat records with ``order_id`` are still accepted.
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        orders = raw.get("orders")
        if not isinstance(orders, list) or len(orders) == 0:
            return None
        item = orders[0]
        if not isinstance(item, dict):
            return None
        inner = item.get("order")
        if isinstance(inner, dict):
            item = {**item, **inner}
        order_id = item.get("orderId") or item.get("order_id")
        if not order_id:
            return None
        return {
            "orderId": order_id,
            "avgPrice": item.get("limitPrice") or item.get("price"),
            "status": item.get("status"),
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
            order_id = self._extract_order_id(placeOrder)
            if not order_id:
                return placeOrder
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status == 'FILLED':
                    return orderStatus
                elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                cur_price = self._extract_price(orderStatus)
                if cur_price and float(tempPrice) != float(cur_price):
                    replaceOrder = self.modify_order(
                        symbol, common.float_to_str(tempPrice),
                        common.float_to_str(qty), order_id, None,
                    )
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
            order_id = self._extract_order_id(placeOrder)
            if not order_id:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                status = self._extract_status(orderStatus)
                if status == 'FILLED':
                    break
                elif status in ('CANCELLED', 'CANCELED', 'REJECTED'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur_price = self._extract_price(orderStatus)
                if cur_price and float(tempPrice) != float(cur_price):
                    replaceOrder = self.modify_order(
                        symbol, common.float_to_str(tempPrice),
                        common.float_to_str(qty), order_id, None,
                    )
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        cache_key = f"{symbol}-{self._user_key('')}-{startTime}-{endTime}-{limit}"
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'count': limit}
            if startTime:
                params['since'] = int(startTime)
            if endTime:
                params['before'] = int(endTime)
            if symbol:
                params['tradeable'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_close_pnl(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION, self._cache_key(),
                    cache_key, response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

KrakenFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO