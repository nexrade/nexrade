import os
import sys
import requests
from math import isfinite
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # project root (nexrade/sdk/future -> repo root)
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
import re
import random
from nexrade.api.poloniex import PoloniexFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 'MINUTE_1', '5m': 'MINUTE_5', '15m': 'MINUTE_15', '30m': 'MINUTE_30',
    '1h': 'HOUR_1', '2h': 'HOUR_2', '4h': 'HOUR_4',
    '12h': 'HOUR_12', '1d': 'DAY_1', '1w': 'WEEK_1'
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
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    #
    # Full futures error table from https://api-docs.poloniex.com/v3/futures/error
    # (43 codes), cross-checked against  poloniex map where they overlap
    # (24101 -> BadSymbol, 24102-24105 -> InvalidOrder, 24106 -> BadRequest).
    # Error bodies are {'code': <int>, 'msg': <ENUM_TEXT>} so the numeric code
    # is always present in the raised exception text and matches token-anchored
    # (11008 never matches 110081, and a 13-digit timestamp can't match by
    # construction). Deliberately omitted -> retry: 429 TOO_MANY_REQUEST,
    # 500 SYSTEM_EXCEPTION, 503 DEGRADE_ERROR, 1002 SYSTEM_MAINTENANCE,
    # 24201 PLEASE TRY AGAIN LATER (waitable server/maintenance states), and
    # 10003 NO_BID / 10004 NO_ASK (transient book emptiness — the chase loops
    # re-price or wait for the book instead of giving up).
    'exceptions': {
        # General (codes per the official table)
        '400': (INVALID_ORDER, TRADE_ERROR),                # ILLEGAL_PARAM
        '403': (PERMISSION_DENIED, GENERAL_ERROR),          # ACCESS_DENY
        '404': (OPERATION_FAILED, GENERAL_ERROR),           # NOT_FOUND
        'duplicate': (OPERATION_FAILED, TRADE_ERROR),       # 250 DUPLICATE (code token too generic to match numerically)
        # Account / user
        '1000': (AUTHENTICATION, GENERAL_ERROR),            # USER_NOT_EXITS
        '1001': (OPERATION_FAILED, GENERAL_ERROR),          # SYSTEM_CONFIG_ERROR
        '1003': (AUTHENTICATION, GENERAL_ERROR),            # USER_IS_FROZEN
        '10008': (AUTHENTICATION, GENERAL_ERROR),           # USER_STATUS_ABNORMAL
        '12004': (PERMISSION_DENIED, GENERAL_ERROR),        # NOT_KYC_VERIFIED
        # Symbol status
        '10000': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_NOT_IN_TRADING_STATUS
        '10001': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_NOT_EXISTS
        '10005': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_STATUS_PAUSED
        '10006': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_STATUS_CANCEL_ONLY
        '10007': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_STATUS_NOT_ALLOWED
        '10015': (BAD_SYMBOL, GENERAL_ERROR),               # SYMBOL_STATUS_CLOSE_POSITION_ONLY
        # Pricing
        '10002': (INVALID_PRICE, TRADE_ERROR),              # PRICE_LIMIT
        '10010': (INVALID_PRICE, TRADE_ERROR),              # PRICE_HIGHER_THAN_BANKRUPT_PRICE
        '10011': (INVALID_PRICE, TRADE_ERROR),              # PRICE_LOWER_THAN_BANKRUPT_PRICE
        '10012': (INVALID_PRICE, TRADE_ERROR),              # PRICE_HIGHER_THAN_LIQUIDATION_PRICE
        '10013': (INVALID_PRICE, TRADE_ERROR),              # PRICE_LOWER_THAN_LIQUIDATION_PRICE
        '10014': (INVALID_PRICE, TRADE_ERROR),              # PRICE_LIMIT_PARAM
        # Orders / batches
        '10009': (OPERATION_FAILED, TRADE_ERROR),           # ALREADY_EXISTS_GRID_STRATEGY
        '10016': (INVALID_ORDER, TRADE_ERROR),              # BATCH_PLACE_ORDER_SIZE_OVER_LIMIT
        '10017': (INVALID_ORDER, CANCEL_ERROR),             # BATCH_CANCEL_ORDER_SIZE_OVER_LIMIT
        '10018': (POSITION_NOT_FOUND, TRADE_ERROR),         # NO_POSITION_TO_CLOSE_ORDER
        '10019': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),        # ACCOUNT_STATE_OPEN_LIMIT
        '11003': (OPERATION_FAILED, GENERAL_ERROR),         # UNKNOWN_SOURCE
        '11004': (ORDER_CLOSED, CANCEL_ERROR),              # ORDER_NOT_CANCELABLE
        '11008': (ORDER_NOT_FOUND, CANCEL_ERROR),           # ORDER_NOT_EXISTS
        '21001': (POSITION_NOT_FOUND, TRADE_ERROR),         # POSITION_NOT_EXIST
        '10014': (INVALID_PRICE, TRADE_ERROR),              # PRICE_LIMIT_PARAM
        # Request-shape (2200x-era numbering, spaces in the message text)
        '24101': (BAD_SYMBOL, GENERAL_ERROR),               # INVALID SYMBOL
        '24102': (INVALID_ORDER, GENERAL_ERROR),            # INVALID K-LINE TYPE
        '24103': (INVALID_ORDER, GENERAL_ERROR),            # INVALID END TIME
        '24104': (INVALID_ORDER, GENERAL_ERROR),            # INVALID LIMIT
        '24105': (INVALID_ORDER, GENERAL_ERROR),            # INVALID START TIME
        '24106': (INVALID_ORDER, GENERAL_ERROR),            # INVALID MARKET DEPTH
        # Pre-existing text keys (live-verified, kept exactly as they were)
        "couldn't locate order": (ORDER_NOT_FOUND, CANCEL_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'min qty': (OPERATION_FAILED, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position size': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class PoloniexFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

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
        self.margin_mode = config.get('margin_mode', 'CROSS')  # CROSS | ISOLATED
        self.pos_side = config.get('pos_side', 'BOTH')  # BOTH (one-way) | LONG/SHORT (hedge)
        self._delays = {
            'get_orderbook': 1,
            'get_price': 1,
            'get_market_trades': 10,
            'get_symbol_details': 10,
            'get_tickers': 10,
            'get_precision': 10000,
            'get_account_wallet': 100,
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = PoloniexFutureApi("", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = PoloniexFutureApi(self.api_key, self.secret, None, self.timeout,
                                              proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        # Poloniex futures supports hedge mode (LONG/SHORT posSide) but defaults
        # to one-way (BOTH); orders here always send the configured posSide.
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def reformat_symbol(self, symbol):
        """BTCUSDT -> BTC_USDT_PERP"""
        if not symbol:
            return symbol
        if symbol.endswith('_PERP'):
            return symbol
        m = re.match(r"^([A-Z0-9]+)(USDT|USDC|BTC|ETH|USD)$", symbol)
        if m:
            return f"{m.group(1)}_{m.group(2)}_PERP"
        return symbol

    def _unified_key(self, symbol):
        """BTC_USDT_PERP / btc_usdt / BTCUSDT -> BTCUSDT.

        ``get_precision`` keys its map by the unified form, so every lookup
        into ``symbol_details`` has to normalize the same way.
        """
        s = str(symbol or '').upper()
        for suffix in ('_PERP', '-PERP'):
            if s.endswith(suffix):
                s = s[:-len(suffix)]
                break
        return self.clean_symbol(s)

    def _ct_val(self, symbol):
        """Base-coin amount per contract for ``symbol`` (1.0 when unknown).

        Every quantity Poloniex reports — order-book levels, trade ``qty``,
        candle volume, ticker ``qty`` — is a contract count, so normalizers
        multiply by this to reach coin units. Returns 1.0 when the contract is
        unknown or ``create_symbol_details`` was never set, which leaves the
        reported count unscaled rather than failing the call.
        """
        details = self.symbol_details or {}
        entry = details.get(self._unified_key(symbol))
        if isinstance(entry, dict) and entry.get('ctVal'):
            try:
                return float(entry['ctVal']) or 1.0
            except (TypeError, ValueError):
                return 1.0
        return 1.0

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        code = json.get('code')
        if code == 200 or code == '200':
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
#         err = str(error).lower()
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order':
#             if "insufficient" in err or "not enough" in err or "no position" in err:
#                 return self.skip_message
#             if "position size" in err:
#                 return self.skip_message
#             if "less than the minimum" in err or "min qty" in err:
#                 return self.skip_message
#             if "leverage" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if "order not exist" in err or "couldn't locate order" in err or "not found" in err:
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def my_position(self, delay=-1):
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

        Poloniex ``get_positions`` rows look like::

            {"symbol": "BTC_USDT_PERP", "posSide": "LONG", "side": "BUY",
             "mgnMode": "CROSS", "openAvgPx": "94193.42", "qty": "1",
             "lever": "20", "liqPx": "84918.20", "im": "4.7047795",
             "upl": "-0.09783", "markPx": "94095.59",
             "cTime": "1740950344401", "uTime": "1740950344401"}

        ``symbol`` is the exchange-native ``BTC_USDT_PERP``; the inverse runs
        through ``_unified_key`` so the record joins the canonical ``BTCUSDT``
        used by every other SDK and by ``symbol_details`` lookups. Poloniex
        publishes no notional field — it is derived as ``lever * im``
        (initial margin).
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
                        symbol_keys=('symbol',),
                        symbol_fn=self._unified_key,
                        size_keys=('qty',),
                        side_keys=('posSide', 'side'),
                        side_from_sign=False,
                        entry_keys=('openAvgPx', 'avgEntryPrice'),
                        mark_keys=('markPx',),
                        leverage_keys=('lever',),
                        pnl_keys=('upl', 'pnl'),
                        liq_keys=('liqPx',),
                        notional_keys=(),
                        margin_mode_keys=('mgnMode',),
                        ts_keys=('uTime', 'cTime', 'timestamp'),
                    )
                    if not rec:
                        continue
                    if not rec.get('notional'):
                        try:
                            rec['notional'] = float(r.get('lever') or 0) * \
                                float(r.get('im') or 0)
                        except (TypeError, ValueError):
                            pass
                    out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=20, delay=-1):
        re_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            valid_limits = [5, 10, 20, 100, 150]
            req_limit = min(valid_limits, key=lambda x: abs(x - limit))
            params = {'symbol': re_symbol, 'limit': req_limit}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Return the book with base-coin sizes.

        Level size is a contract count on every perp (live: 322 contracts at
        BCH top-of-book, 0.01 BCH each), so it is scaled by ctVal — otherwise
        depth reads 100x deep on LTC/BCH/ETH and 100x thin on XRP/DOGE/TRX.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            valid_limits = [5, 10, 20, 100, 150]
            req_limit = min(valid_limits, key=lambda x: abs(x - limit))
            params = {'symbol': re_symbol, 'limit': req_limit}
            response = self.session_unauth.get_order_book(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])
            ct_val = self._ct_val(symbol)

            bids = sorted([[float(e[0]), float(e[1]) * ct_val] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1]) * ct_val] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 5}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                data = response.get('data', {})
                bids = data.get('bids', [])
                asks = data.get('asks', [])
                if not bids or not asks:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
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
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'limit': 5}
            response = self.session_unauth.get_order_book(params)
            if self.is_success(response):
                data = response.get('data', {})
                bids = data.get('bids', [])
                asks = data.get('asks', [])
                if not bids or not asks:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=500, delay=-1):
        re_symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': re_symbol, 'limit': min(limit, 500)}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize market trades to [{'price','quantity','timestamp','is_buyer_maker'}, ...].

        ``qty`` is a contract count, so it is scaled by ctVal to give a coin
        quantity. ``amt`` reconciles as qty x px x ctVal.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []
            ct_val = self._ct_val(symbol)
            normalized = []
            for trade in trades:
                try:
                    # Live shape: {id, side: 'buy'|'sell' (taker), px, qty, amt, cT(ms)}.
                    # Taker sold => the maker was the buyer.
                    side = str(trade.get('side', '')).lower()
                    is_buyer_maker = side == 'sell' if side else self.parse_buyer_maker(trade)
                    normalized.append({
                        'price': float(trade.get('px', 0)),
                        'quantity': float(trade.get('qty', 0)) * ct_val,
                        'timestamp': int(trade.get('cT', 0)),
                        'is_buyer_maker': bool(is_buyer_maker),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'interval': _TIMEFRAME_MAP[timeframe], 'limit': min(limit, 500)}
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            # Only inject sTime/eTime keys when set — API rejects empty strings
            if start_ms:
                params['sTime'] = start_ms
            if end_ms:
                params['eTime'] = end_ms
            response = self.session_unauth.get_candles(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            end_ms = self._to_ms(end_time) or int(datetime.now().timestamp() * 1000)
            if start_time is None:
                granularity_minutes = {
                    '1m': 1, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '2h': 120,
                    '4h': 240, '12h': 720, '1d': 1440, '1w': 10080
                }[timeframe]
                start_ms = end_ms - granularity_minutes * 60 * 1000 * int(limit)
            else:
                start_ms = self._to_ms(start_time)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': _TIMEFRAME_MAP[timeframe],
                'limit': min(limit, 500),
                'sTime': start_ms,
                'eTime': end_ms
            }
            response = self.session_unauth.get_candles(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            # Live-verified layout: [l, h, o, c, amt(quote), qty(cont), tC, sT(ms), cT(ms)]
            # qty is a contract count, so scale by ctVal to report base-coin
            # volume like every other futures normalizer.
            ct_val = self._ct_val(symbol)
            normalized = []
            for c in candles:
                try:
                    ts = int(c[7])
                except (ValueError, TypeError, IndexError):
                    continue
                if ts < 10**12:
                    ts *= 1000
                vol = float(c[5])
                if ct_val:
                    vol *= ct_val
                normalized.append([
                    ts,
                    float(c[2]),          # open
                    float(c[1]),          # high
                    float(c[0]),          # low
                    float(c[3]),          # close
                    vol,
                    float(c[4]),          # quote volume (amt)
                    int(float(c[6])),     # trades (tC)
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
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

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade ticker schema.

        /v3/market/tickers records use short keys: s (symbol), o/l/h/c,
        qty (contract count), amt (quote vol), dC (24h change decimal),
        bPx/aPx (best bid/ask), tC (trade count), cT (close ts).
        ``qty`` is scaled by ctVal so ``volume`` is base coin; ``amt`` is
        already quote-denominated and passes through.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('data',)])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                symbol = r.get('s', '')
                open_p = float(r.get('o', 0) or 0)
                dc = float(r.get('dC', 0) or 0)  # fractional change (0.01 = +1%)
                rec = {
                    # BTC_USDT_PERP -> BTCUSDT (strip _PERP, then separators)
                    'symbol': self.clean_symbol(re.sub(r'_PERP$', '', symbol)),
                    'lastPrice': float(r.get('c', 0) or 0),
                    'bidPrice': float(r.get('bPx', 0) or 0),
                    'askPrice': float(r.get('aPx', 0) or 0),
                    'openPrice': open_p,
                    'highPrice': float(r.get('h', 0) or 0),
                    'lowPrice': float(r.get('l', 0) or 0),
                    'volume': float(r.get('qty', 0) or 0) * self._ct_val(symbol),
                    'quoteVolume': float(r.get('amt', 0) or 0),
                    # dC is a fraction, not a price delta — derive the absolute
                    # change from open. priceChangePercent is dC rescaled to %.
                    'priceChange': open_p * dc,
                    'priceChangePercent': dc * 100,
                    'timestamp': int(r.get('cT', r.get('sT', 0)) or 0),
                    'count': int(r.get('tC', 0) or 0),
                }
                normalized.append(rec)
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_funding_rate_normalize(self, symbol):
        """Use nFR/nFT for the upcoming settlement; fR/fT are historical."""
        try:
            native = self.reformat_symbol(self._unified_key(symbol))
            response = self.session_unauth.get_funding_rate({'symbol': native})
            if not self.is_success(response):
                raise ValueError(response)
            data = response['data']
            if data.get('s', native) != native:
                return self.error_message
            rate = float(data['nFR'])
            if not isfinite(rate):
                return self.error_message
            return {
                'funding_rate': rate,
                'next_funding_time': self._next_funding_ms(data.get('nFT')),
                'mark_price': 0.0,  # Not included in /v3/market/fundingRate.
            }
        except Exception as e:
            self.log_error(e)
            return self.error_message

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_unauth.get_all_instruments(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Open markets keyed by the unified symbol (BTCUSDT — the native
        BTC_USDT_PERP loses its suffix and separators).

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.

        Sizes are CONTRACTS: ``place_order`` sends ``sz`` straight through and
        Poloniex documents it as "Order size, specifically in Cont", so
        ``qtyPrecision`` (decimals of ``lotSz``) and ``minStepQty``/``minQty``
        are contract counts. ``sizeMultiplier`` is the one coin-denominated
        field — base coin per contract — for callers that size in coins and
        divide by it to reach ``sz``. ``ctVal`` is the raw per-contract face
        value, repeated here so the normalizers can scale order-book, trade,
        candle and ticker quantities by it.
        """
        _precision_key = self._unified_key

        def _process_symbol_info(info):
            px_scale = float((info.get('pxScale', '0.01') or '0.01').split(',')[0])
            lot_sz = float(info.get('lotSz', 1) or 1)
            min_sz = float(info.get('minSz', info.get('lotSz', 1)) or 1)
            ct_val = float(info.get('ctVal', 1) or 1)
            # `maxQty` is marked (Abandoned) in the v3 docs and mirrors
            # limitMaxQty on every live contract; the two live caps are
            # marketMaxQty (market orders) and limitMaxQty (everything else),
            # which diverge by up to 250x (APT 4,000 vs 1,000,000). So
            # maxtradingQty carries the limit cap and maxMarketQty the market
            # one — market orders must be sized against the latter.
            limit_max_qty = float(info.get('limitMaxQty', 0) or info.get('maxQty', 1000000) or 1000000)
            market_max_qty = float(info.get('marketMaxQty', 0) or 0)
            return {
                'pricePrecision': len(common.float_to_str(px_scale).split('.')[-1]),
                'qtyPrecision': len(common.float_to_str(lot_sz).split('.')[-1]) if '.' in common.float_to_str(lot_sz) else 0,
                'minStepPrice': px_scale,
                'minStepQty': lot_sz,
                # Base coin per contract — the same meaning every other futures
                # SDK gives this field (Gate's quanto_multiplier, Bybit's
                # contract size). NOT the lot size: `lotSz` is the order-size
                # step in contracts, so using it claims 1 contract == 1 coin,
                # which holds only where ctVal == 1 (UNI/APT/FIL/SUI). On
                # LTC/BCH/ETH (ctVal 0.01) it under-sizes a coin quantity by
                # 100x when callers divide by it to reach `sz`, and on
                # XRP/DOGE/TRX (ctVal 10-100) it over-sizes by the same factor.
                'sizeMultiplier': ct_val,
                'ctVal': ct_val,
                'minQty': min_sz,
                'maxQty': limit_max_qty,
                'maxtradingQty': limit_max_qty,
                'maxMarketQty': market_max_qty or limit_max_qty,
                'minLever': 1,
                'maxLever': int(float(info.get('maxLever', 20) or 20)),
                'lever': int(float(info.get('lever', 20) or 20)),
                'tickSize': px_scale,
                'minPx': float(info.get('minPx', 0) or 0),
                'maxPx': float(info.get('maxPx', 0) or 0),
                'ordPxRangePct': float(info.get('ordPxRange', 0.3) or 0.3),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('status') != 'OPEN':
                    continue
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
        items = symbol_details.get('data', [])
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            response = self.session_auth.get_account(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode=None, clientOid=None):
        try:
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            re_symbol = self.reformat_symbol(symbol)
            margin = marginMode if marginMode else self.margin_mode
            # Hedge mode -> posSide follows the position being opened/closed:
            # buy+open or sell+reduce touches a LONG; the mirror touches a SHORT.
            # One-way mode always BOTH.
            if self.is_hedge_mode:
                is_long_pos = (side.lower() == 'buy') != bool(reduce)
                pos_side = 'LONG' if is_long_pos else 'SHORT'
            else:
                pos_side = 'BOTH'
            tif_map = {'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK'}
            type_map = {'limit': 'LIMIT', 'market': 'MARKET'}
            params = {
                'clOrdId': clientOid,
                'symbol': re_symbol,
                'side': side.upper(),
                'mgnMode': margin.upper(),
                'posSide': pos_side,
                'type': 'LIMIT_MAKER' if force == 'post_only' and orderType.lower() != 'market' else type_map.get(orderType.lower(), 'LIMIT'),
                'sz': common.float_to_str(size),
                'reduceOnly': bool(reduce),
            }
            if orderType.lower() != 'market':
                params['px'] = common.float_to_str(price)
                if force in tif_map:
                    params['timeInForce'] = tif_map[force]
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            err = str(e).lower()
            if "insufficient" in err or "not enough" in err or "no position" in err:
                return self.skip_message
            if "position size" in err:
                return self.skip_message
            if "less than the minimum" in err or "min qty" in err:
                return self.skip_message
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId or clientOid:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            params = {}
            if orderId:
                params['ordId'] = orderId
            elif clientOid:
                params['clOrdId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_details(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(),
                                           self._user_key(orderId or clientOid), response, 300)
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
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if not orderId and not clientOid:
                raise Exception("Null Id and Oid")
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderId:
                params['ordId'] = orderId
            else:
                params['clOrdId'] = clientOid
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) == 0 and len(clientOid) == 0:
                raise Exception("Null Id and Oid")
            results = []
            # Batch endpoint takes max 10 ids per request; chunk ordIds.
            for i in range(0, len(orderId), 10):
                chunk = orderId[i:i + 10]
                params = {'symbol': self.reformat_symbol(symbol), 'ordIds': chunk}
                result = self.session_auth.cancel_batch_orders(params)
                if self.is_success(result):
                    results.extend(result.get('data', []))
                else:
                    results.append(result)
            for result in results:
                if self.is_success(result):
                    return {'code': 200, 'msg': 'Success', 'data': results}
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self):
        try:
            params = {}
            result_cancel = self.session_auth.cancel_all_orders(params)
            if self.is_success(result_cancel):
                return result_cancel
            raise Exception(result_cancel)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, mgnMode=None, posSide=None):
        try:
            if self.is_hedge_mode and posSide is None:
                raise Exception("posSide required in hedge mode (LONG or SHORT)")
            params = {
                'symbol': self.reformat_symbol(symbol),
                'lever': str(leverage),
                'mgnMode': (mgnMode or self.margin_mode).upper(),
                'posSide': posSide or self.pos_side,
            }
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        """Poloniex v3 futures has no amend endpoint — cancel + caller re-places."""
        try:
            cancel_result = self.cancel_order(symbol, orderId, clientOid)
            if not self.is_success(cancel_result):
                return self.error_message
            return {'code': 200, 'msg': 'Order cancelled. Place new order separately.'}
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                state = order.get('data', {}).get('state', '')
                if state in ['FILLED', 'PARTIALLY_CANCELED', 'CANCELED']:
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
            orders = all_order.get('data', []) if isinstance(all_order, dict) else all_order
            for single_order in orders:
                raw_reduce = single_order.get('reduceOnly', False)
                order_reduce = raw_reduce in (True, 'true', 'True', 1, '1') if not isinstance(raw_reduce, bool) else raw_reduce
                if single_order.get('symbol') != self.reformat_symbol(symbol):
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                if skip_price and float(single_order.get('px', 0)) == float(skip_price):
                    continue
                orders_id.append(single_order.get('ordId'))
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
            if placeOrder == self.skip_message:
                return placeOrder
            if not self.is_success(placeOrder):
                placeOrder = self.error_message
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or not self.is_success(placeOrder):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('ordId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('data', {}).get('state', '')
                if status in ['NEW', 'PARTIALLY_FILLED', 'FILLED']:
                    break
                elif status in ['CANCELED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message or not self.is_success(placeOrder):
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('ordId'))
            if self.is_success(orderStatus):
                status = orderStatus.get('data', {}).get('state', '')
                if status in ['NEW', 'PARTIALLY_FILLED', 'FILLED']:
                    break
                elif status in ['CANCELED']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "ioc"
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
        """Normalize Poloniex order response to unified dict.

        Input:  nested dict {code, data: {ordId, px, state}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "ordId" not in data:
            return None
        return {
            "orderId": data.get("ordId"),
            "avgPrice": data.get("px"),
            "status": data.get("state"),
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
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('ordId'))
            if self.is_success(orderStatus):
                data = orderStatus.get('data', {})
                status = data.get('state', '')
                if status == 'FILLED':
                    return orderStatus
                elif status in ['CANCELED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(data.get('px', 0)):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty),
                                                     data.get('ordId'))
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
            orderStatus = self.get_order(symbol, placeOrder.get('data', {}).get('ordId'))
            if self.is_success(orderStatus):
                data = orderStatus.get('data', {})
                status = data.get('state', '')
                if status == 'FILLED':
                    break
                elif status in ['CANCELED']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(data.get('px', 0)):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, data.get('ordId'))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': min(limit, 100)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['sTime'] = str(start_ms)
            if end_ms:
                params['eTime'] = str(end_ms)
            response = self.session_auth.get_position_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

PoloniexFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO