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
from nexrade.api.bitmart import BitmartFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


# BitMart contract `step` (kline) maps minutes → step number
_KLINE_STEP_MAP = {
    '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '12h': 720,
    '1d': 1440, '3d': 4320, '1w': 10080,
}

# `force` (canonical) → BitMart `mode` (1=GTC, 2=FOK, 3=IOC, 4=Maker Only)
_FORCE_MODE_MAP = {
    'gtc': 1,
    'fok': 2,
    'ioc': 3,
    'post_only': 4,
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
    'timeframes': _KLINE_STEP_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'leverage': (INVALID_LEVERAGE, TRADE_ERROR),
        'min size': (INVALID_SIZE, TRADE_ERROR),
        'min volume': (INVALID_SIZE, TRADE_ERROR),
        'no position': (POSITION_NOT_FOUND, TRADE_ERROR),
        'not enough position': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'not support': (NOT_SUPPORTED, TRADE_ERROR),
        'Null Id and Oid': (OPERATION_FAILED, TRADE_ERROR),
        'order does not exist': (ORDER_NOT_FOUND, CANCEL_ERROR),
    },
}

class BitmartFutureSdk(Base):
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
        self.default_open_type = config.get('open_type', 'cross')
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
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = BitmartFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = BitmartFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = False  # BitMart uses one-way mode by default

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        if json.get('code') == 1000:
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
#             if 'insufficient' in err:
#                 return self.skip_message
#             if 'no position' in err or 'not enough position' in err:
#                 return self.skip_message
#             if 'min size' in err or 'less than the minimum' in err or 'min volume' in err:
#                 return self.skip_message
#             if 'exceed' in err and 'leverage' in err:
#                 return self.skip_message
#             if 'not support' in err and 'api' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if 'not found' in err or 'order does not exist' in err:
#                 return self.skip_message
#             if 'Null Id and Oid' in str(error):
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
            response = self.session_auth.get_position({})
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
                    # Bitmart: size is unsigned; position_type is numeric
                    # (1=long, 2=short).
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('current_amount',),
                        side_from_sign=False,
                        side_keys=('position_type',),
                        side_map={'1': 'long', '2': 'short', 1: 'long', 2: 'short'},
                        entry_keys=('entry_price',),
                        mark_keys=('mark_price',),
                        leverage_keys=('leverage',),
                        pnl_keys=('unrealized_value', 'unrealisedPnl'),
                        notional_keys=('current_value', 'position_value'),
                        margin_mode_keys=('margin_type',),
                        margin_mode_map={'1': 'long', '2': 'short'},
                        ts_keys=('timestamp', 'update_time'),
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
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', response)
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0
                if float(v['bid']) > float(v['ask']):
                    return 0
                return float(v['ask']) if is_ask else float(v['bid'])
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                asks = data.get('asks') or []
                bids = data.get('bids') or []
                if not asks or not bids:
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
                v = cacheDict['value']
                if not v.get('bid') or not v.get('ask'):
                    return 0, 0
                if float(v['bid']) >= float(v['ask']):
                    return 0, 0
                return float(v['bid']), float(v['ask'])
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                asks = data.get('asks') or []
                bids = data.get('bids') or []
                if not asks or not bids:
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

    def get_funding_rate(self, symbol):
        try:
            params = {'symbol': symbol}
            response = self.session_unauth.get_funding_rate_history(params)
            if self.is_success(response):
                return response
            raise Exception(response)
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
            items = raw.get('data', [])
            if not items:
                return self.error_message
            item = items[0] if isinstance(items, list) else items
            return {
                'funding_rate': float(item.get('fundingRate', 0)),
                'next_funding_time': 0,
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        """BitMart Futures public market trades via `/contract/public/market-trade`."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'limit': limit}
            response = self.session_unauth.get_market_trades(params)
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
        BitMart Futures wraps trades in `{'code': 1000, 'data': [...]}`.
        Trade fields: {symbol, price, qty, quote_qty, time, is_buyer_maker}.
        `time` is **seconds** (epoch); `is_buyer_maker` is provided directly.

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
                    # BitMart time is in seconds; convert to ms.
                    ts = int(trade.get('time', 0))
                    if 0 < ts < 10**12:
                        ts *= 1000

                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None:
                        is_buyer_maker = bool(trade.get('is_buyer_maker', False))

                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty', trade.get('size',
                                      trade.get('quantity', trade.get('amount', 0))))),
                        'timestamp': ts,
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    # ── Symbol details ──────────────────────────────────────────────────────
    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_symbols_details({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        # /contract/public/details already includes last_price/24h fields, so
        # tickers and symbol_details share one fetch path.
        return self.get_symbol_details(delay)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        BitMart futures "/contract/public/details" (which get_tickers is
        aliased to) wraps records in {"data": {"symbols": [...]}}.
        Field names use snake_case: last_price, open_price, high_price,
        low_price, volume24h (base), amount24h (quote), change24h (percent).
        The shared helper strips - via clean_symbol so the unified symbol is
        the canonical BTCUSDT.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(
                raw, candidate_paths=[("data", "symbols"), ("data",), ("symbols",)]
            )
            normalized = [
                self.normalize_ticker_record(
                    r,
                    last_keys=("lastPrice", "last_price", "last", "price"),
                    bid_keys=("bidPrice", "bestBidPrice", "bid"),
                    ask_keys=("askPrice", "bestAskPrice", "ask"),
                    open_keys=("openPrice", "open_price", "open"),
                    high_keys=("highPrice", "high_price", "high"),
                    low_keys=("lowPrice", "low_price", "low"),
                    vol_keys=("volume", "volume24h", "v"),
                    quote_vol_keys=("quoteVolume", "amount24h", "amount", "qv"),
                    change_keys=("priceChange", "change24h", "change"),
                    change_pct_keys=("priceChangePercent", "change24h",
                                     "changePct", "change_percent"),
                    ts_keys=("timestamp", "ts", "t"),
                )
                for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            step = _KLINE_STEP_MAP.get(timeframe, timeframe)
            # BitMart wants seconds, not ms. Auto-detect ms input.
            st = int(start_time)
            et = int(end_time)
            if st > 10**12:
                st = st // 1000
            if et > 10**12:
                et = et // 1000
            params = {
                'symbol': symbol,
                'step': step,
                'start_time': st,
                'end_time': et,
            }
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _KLINE_STEP_MAP:
                return self.error_message
            end_ms = self._to_ms(end_time) or int(datetime.now().timestamp() * 1000)
            if start_time is None:
                step_minutes = _KLINE_STEP_MAP[timeframe]
                start_ms = end_ms - step_minutes * 60 * 1000 * int(limit)
            else:
                start_ms = self._to_ms(start_time)
            response = self.get_klines(symbol, timeframe, start_ms, end_ms, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c.get('timestamp', 0))
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c.get('open_price', 0)),
                    float(c.get('high_price', 0)),
                    float(c.get('low_price', 0)),
                    float(c.get('close_price', 0)),
                    float(c.get('volume', 0)),
                    0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map for perpetuals, keyed by the unified symbol.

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
            price_step = info.get('price_precision')
            vol_step = info.get('vol_precision')
            last_price = float(info.get('last_price') or 0)
            contract_size = float(info.get('contract_size') or 0)
            min_volume = float(info.get('min_volume') or 0)
            min_trade_usdt = last_price * contract_size * min_volume
            return {
                'pricePrecision': common.decimals_from_step(price_step),
                'qtyPrecision': common.decimals_from_step(vol_step),
                'minStepPrice': float(price_step),
                'minStepQty': float(vol_step),
                'sizeMultiplier': float(vol_step),
                'mintradeUSDT': min_trade_usdt if min_trade_usdt > 0 else 5.0,
                'minLever': info.get('min_leverage'),
                'maxLever': info.get('max_leverage'),
                'maxtradingQty': float(info['max_volume']) if info.get('max_volume') else None,
                'contractSize': contract_size,
                'minVolume': min_volume,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('product_type') != 1:  # 1 = perpetual
                    continue
                if info.get('status') and info['status'].lower() == 'delisted':
                    continue
                native = info.get('symbol') or ''
                price_step = info.get('price_precision')
                vol_step = info.get('vol_precision')
                if not native or price_step in (None, '') or vol_step in (None, ''):
                    continue
                key = _precision_key(native)
                try:
                    yield key, native, _process_symbol_info(info)
                except Exception:
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = ((symbol_details.get('data') or {}).get('symbols')) or []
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


    # ── Account ─────────────────────────────────────────────────────────────
    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_assets_detail({})
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Side mapping (one-way mode) ─────────────────────────────────────────
    def _resolve_side_code(self, side: str, reduce: bool) -> int:
        side = (side or '').lower()
        if side == 'buy' and not reduce:
            return 1   # buy / buy_open_long
        if side == 'buy' and reduce:
            return 2   # buy(reduce only) / buy_close_short
        if side == 'sell' and reduce:
            return 3   # sell(reduce only) / sell_close_long
        if side == 'sell' and not reduce:
            return 4   # sell / sell_open_short
        raise Exception(f"Unsupported side/reduce combo: side={side}, reduce={reduce}")

    # ── Trading ─────────────────────────────────────────────────────────────
    def place_order(self, symbol, size, price, side, reduce, force='post_only',
                    orderType='limit', marginMode='cross', clientOid=None):
        try:
            order_type = str(orderType).lower()
            is_market = order_type == 'market'
            prefix = 'MARKET' if is_market else 'LIMIT'
            if clientOid is None:
                clientOid = prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol) + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            # Market orders only support GTC; post_only/FOK on market = rejection.
            mode = 1 if is_market else _FORCE_MODE_MAP.get(str(force).lower(), 1)
            side_code = self._resolve_side_code(side, reduce)
            open_type = marginMode if marginMode in ('cross', 'isolated') else self.default_open_type
            params = {
                'symbol': symbol,
                'client_order_id': str(clientOid)[:32],
                'side': side_code,
                'mode': mode,
                'type': order_type,
                'open_type': open_type,
                'size': int(float(size)),
            }
            if not is_market:
                params['price'] = common.float_to_str(price)
            response = self.session_auth.submit_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0 and (orderId is not None or clientOid is not None):
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol}
            if orderId is not None:
                params['order_id'] = str(orderId)
            elif clientOid is not None:
                params['client_order_id'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {'symbol': symbol}
            if orderId is not None:
                params['order_id'] = str(orderId)
            else:
                params['client_order_id'] = str(clientOid)
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        # BitMart's cancel-order endpoint cancels ALL orders for a symbol if
        # neither order_id nor client_order_id is provided.
        try:
            if orderId is None and clientOid is None:
                response = self.session_auth.cancel_order({'symbol': symbol})
                if self.is_success(response):
                    return response
                raise Exception(response)
            ids = orderId if isinstance(orderId, (list, tuple)) else [orderId] if orderId else []
            cids = clientOid if isinstance(clientOid, (list, tuple)) else [clientOid] if clientOid else []
            if ids or cids:
                params = {'symbol': symbol}
                if ids:
                    params['order_ids'] = [str(x) for x in ids]
                if cids:
                    params['client_order_ids'] = [str(x) for x in cids]
                response = self.session_auth.cancel_orders(params)
                if self.is_success(response):
                    return response
                raise Exception(response)
            raise Exception("Null Id and Oid")
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbol=None):
        try:
            params = {'symbol': symbol} if symbol else {}
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, open_type=None):
        try:
            params = {
                'symbol': symbol,
                'leverage': str(leverage),
                'open_type': open_type or self.default_open_type,
            }
            response = self.session_auth.submit_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            if orderId is None and clientOid is None:
                raise Exception("Null Id and Oid")
            params = {'symbol': symbol}
            if newPrice is not None:
                params['price'] = common.float_to_str(newPrice)
            if newSize is not None:
                params['size'] = int(float(newSize))
            if orderId is not None:
                params['order_id'] = str(orderId)
            else:
                params['client_order_id'] = str(clientOid)
            response = self.session_auth.modify_limit_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # /contract/private/order returns `data` as object; some sibling endpoints
    # return a list — normalize both shapes.
    def _extract_order(self, order_response):
        if not self.is_success(order_response):
            return None
        data = order_response.get('data')
        if isinstance(data, list):
            return data[0] if data else None
        return data

    # state==4 is BitMart's terminal state for both filled and cancelled.
    # deal_size>=size disambiguates: 'filled' | 'cancelled' | None (not terminal).
    def _terminal_state(self, order_obj):
        if not order_obj:
            return None
        try:
            if int(order_obj.get('state', 0)) != 4:
                return None
            size = float(order_obj.get('size') or 0)
            deal = float(order_obj.get('deal_size') or 0)
            return 'filled' if size > 0 and deal >= size else 'cancelled'
        except Exception:
            return None

    # ── Cancel helpers ──────────────────────────────────────────────────────
    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                obj = self._extract_order(order)
                if obj and int(obj.get('state', 0)) == 4:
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
            for single in (all_order.get('data') or []):
                if single.get('symbol') != symbol:
                    continue
                code = int(single.get('side', 0))
                # one-way mapping: 1=buy(open), 4=sell(open), 2=buy(reduce), 3=sell(reduce)
                order_side = 'BUY' if code in (1, 2) else 'SELL'
                order_reduce = code in (2, 3)
                if order_side != side.upper():
                    continue
                if order_reduce != reduce:
                    continue
                try:
                    if float(single.get('price') or 0) == float(skip_price):
                        continue
                except Exception:
                    pass
                orders_id.append(single['order_id'])
        if orders_id:
            self.cancel_orders(symbol, orderId=orders_id)
            sleep(1)

    # ── Position helpers ────────────────────────────────────────────────────
    def loop_order_limit(self, symbol: str, qty: float, side: str, reduce: bool,
                         price_precision: int, is_long: bool, temp_price=None):
        placeOrder = self.error_message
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
        order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                obj = self._extract_order(orderStatus)
                if obj is None:
                    continue
                state = int(obj.get('state', 0))
                if state in (1, 2):
                    break
                if state == 4:
                    if self._terminal_state(obj) == 'filled':
                        break
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
                    order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                obj = self._extract_order(orderStatus)
                if obj is None:
                    continue
                state = int(obj.get('state', 0))
                if state in (1, 2):
                    break
                if state == 4:
                    if self._terminal_state(obj) == 'filled':
                        break
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
                    order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        return orderStatus

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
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
        """Normalize BitMart order response to unified dict.

        Input:  nested dict {code, data: {order_id, price, state, deal_size, size}}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        Note:   BitMart uses numeric state (4=terminal); status mapped to string.
        """
        if not isinstance(raw, dict):
            return None
        data = raw.get("data")
        if not isinstance(data, dict) or "order_id" not in data:
            return None
        # Map numeric state to string
        state = data.get("state")
        if state == 4:
            status = "filled" if data.get("deal_size") and data.get("size") and float(data["deal_size"]) >= float(data["size"]) else "canceled"
        elif state == 2:
            status = "open"
        elif state == 1:
            status = "submitted"
        else:
            status = str(state)
        return {
            "orderId": data.get("order_id"),
            "avgPrice": data.get("deal_price") or data.get("price"),
            "status": status,
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                obj = self._extract_order(orderStatus)
                if obj is None:
                    continue
                terminal = self._terminal_state(obj)
                if terminal == 'filled':
                    return orderStatus
                if terminal == 'cancelled':
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                cur_price = float(obj.get('price') or 0)
                if float(tempPrice) != cur_price:
                    replace = self.modify_order(symbol, common.float_to_str(tempPrice), int(float(qty)), order_id, None)
                    if replace == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, order_id)
            if self.is_success(orderStatus):
                obj = self._extract_order(orderStatus)
                if obj is None:
                    continue
                terminal = self._terminal_state(obj)
                if terminal == 'filled':
                    break
                if terminal == 'cancelled':
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    order_id = (placeOrder.get('data') or {}).get('order_id') if isinstance(placeOrder, dict) else None
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur_price = float(obj.get('price') or 0)
                if float(tempPrice) != cur_price:
                    replace = self.modify_order(symbol, common.float_to_str(tempPrice), int(float(qty)), order_id, None)
                    if replace == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {}
            if symbol:
                params['symbol'] = symbol
            if startTime:
                params['start_time'] = int(startTime)
            if endTime:
                params['end_time'] = int(endTime)
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

BitmartFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO