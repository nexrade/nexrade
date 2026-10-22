import inspect
import os
import random
import re
import sys
from pathlib import Path

import requests

root_dir = Path(__file__).resolve().parents[3]  # project root (nexrade/sdk/spot -> repo root)
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from datetime import datetime, timedelta, timezone
from time import sleep
from typing import Any, Dict

from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.hotcoin import HotcoinSpotApi
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Hotcoin candle intervals (live-verified). nexrade's canonical '1M' maps to
# Hotcoin's '1mo'; everything else is accepted verbatim.
_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1mo',
}

# Quote currencies in use on Hotcoin (matched at the END of the cleaned
# symbol, longest first so USDT wins before BTC could ever mis-split).
_QUOTES = ('USDT', 'USDC', 'HAI', 'BTC')

# /v1/order/detailById statusCode terminal states:
# 1 unfilled / 2 partial / 3 filled / 4 cancelling / 5 cancelled /
# 8 partial-filled-then-cancelled.
_TERMINAL_STATUS = (3, 5, 8)


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': True,
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_balance': (0, 0),
        'get_bid_ask': (0, 0),
        'get_price': 0,
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        'balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'cancelled': (ORDER_CLOSED, CANCEL_ERROR),
        'completed': (OPERATION_FAILED, TRADE_ERROR),
        'disable': (OPERATION_FAILED, TRADE_ERROR),
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid amount': (INVALID_SIZE, TRADE_ERROR),
        'invalid price': (INVALID_PRICE, TRADE_ERROR),
        'invalid symbol': (BAD_SYMBOL, TRADE_ERROR),
        'min order': (OPERATION_FAILED, TRADE_ERROR),
        'minorder': (OPERATION_FAILED, TRADE_ERROR),
        'no such order': (OPERATION_FAILED, TRADE_ERROR),
        'not enough': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
    },
}

class HotcoinSpotSdk(Base):
    """Hotcoin spot SDK (https://www.hotcoin.com).

    REST host ``api.hotcoinfin.com``; auth is Huobi-style query signing with
    two Hotcoin quirks (ms+Z timestamps, GET-signed query-string POSTs) —
    all handled in :class:`nexrade.api.hotcoin.v1.spot.HotcoinSpotApi`.

    Native symbol form is lowercase underscore (``btc_usdt``); call sites
    pass the unified ``BTCUSDT`` and :meth:`reformat_symbol` converts.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required spot method is missing.
        # BaseSpot.REQUIRED_METHODS is the authoritative 31-method checklist.
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        # Hotcoin: only the withdraw endpoints use a passphrase — it is the
        # fund (trade) password, sent via the XH-PASSPHRASE header.
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.redis_cache: RedisCache = resolve_cache(
            {**config, "redis_index": self.redis_index})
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
            'get_open_orders': 10,
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}

        # Hotcoin has no public testnet — the flag is forwarded anyway so
        # the constructor honours the repo-wide contract (no-op there).
        testnet = config.get('testnet', False)
        self.session_unauth = HotcoinSpotApi('', '', '', self.timeout,
            scraping=self.scraping, save_header=self.save_header, testnet=testnet)
        self.session_auth = HotcoinSpotApi(self.api_key, self.secret, self.passphrase,
            self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=testnet)

        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        # transport-level failure from the API layer ({'error': str})
        if 'error' in json:
            return False
        code = json.get('code')
        if code is not None:
            # Most envelopes use int 200; /v1/common/symbols uses "200".
            try:
                return int(code) == 200
            except (TypeError, ValueError):
                return False
        # /v1/market/ticker uses {"status": "ok", ...} instead of code.
        return json.get('status') == 'ok'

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
#         elif func in ('place_order', 'batch_place_orders'):
#             err = str(error).lower()
#             # Non-retryable order rejections (insufficient funds, limits,
#             # disabled pair) — retrying in a loop would just spin.
#             if any(t in err for t in ('insufficient', 'not enough', 'balance',
#                                       'min order', 'minorder', 'invalid price',
#                                       'invalid amount', 'invalid symbol',
#                                       'disable', 'exceed')):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if any(t in err for t in ('order not found', 'not found',
#                                       'not exist', 'no such order',
#                                       'cancelled', 'completed')):
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Unified ``BTCUSDT`` → Hotcoin native ``btc_usdt``.

        Empty/None passes through so callers can forward optional symbols
        without a special case.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('-', '').replace('/', '').replace('_', '')
        for quote in _QUOTES:
            if s.endswith(quote) and len(s) > len(quote):
                s = f"{s[:-len(quote)]}_{quote}"
                break
        return s.lower()

    @staticmethod
    def _ticker_rows(response):
        """Flatten the /v1/market/ticker envelope to a list of row dicts.

        All-symbols → ``{"status":"ok","ticker":[row,...]}``; single-symbol →
        double-nested ``{"ticker":[{"ticker":[row]}]}`` (both live-verified).
        """
        if not isinstance(response, dict):
            return []
        rows = response.get('ticker')
        if not isinstance(rows, list):
            return []
        flat = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            inner = r.get('ticker')
            if isinstance(inner, list):
                flat.extend(x for x in inner if isinstance(x, dict))
            else:
                flat.append(r)
        return flat

    @staticmethod
    def _entrust_rows(response, key):
        """Pull ``entrutsCur``/``entrutsHis`` rows out of an entrust response.

        (The 'entruts*' misspelling is the exchange's own — live-verified.)
        """
        if not isinstance(response, dict):
            return []
        data = response.get('data')
        if not isinstance(data, dict):
            return []
        rows = data.get(key)
        return rows if isinstance(rows, list) else []

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        # Hotcoin allows up to 64 chars; keep the repo-wide 32-char form.
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"[:32]
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', str(symbol))
        return f"{cleaned}{random_suffix}"[:32]

    # ── cache helpers ────────────────────────────────────────────────────

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol)
            if self._is_cache_valid(cache_dict, delay):
                bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_tickers(params)
            if not self.is_success(response):
                raise Exception(response)
            rows = self._ticker_rows(response)
            if not rows:
                return 0, 0
            row = rows[0]
            bid = float(row.get('buy', 0) or 0)
            ask = float(row.get('sell', 0) or 0)
            if bid <= 0 or ask <= 0 or bid >= ask:
                # Locked/empty book — never trade against it.
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30)
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=15, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            # /v1/depth takes no limit param — the full book is returned and
            # ``limit`` is applied in get_orderbook_normalize.
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                response, 30)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=15):
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data') if isinstance(response, dict) else None
            depth = data.get('depth') if isinstance(data, dict) else None
            if not isinstance(depth, dict):
                return self.error_message
            raw_bids = depth.get('bids') or []
            raw_asks = depth.get('asks') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids
                           if isinstance(e, (list, tuple)) and len(e) >= 2],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks
                           if isinstance(e, (list, tuple)) and len(e) >= 2],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Spot has no funding rate — return 0 so callers don't error."""
        return 0

    def get_market_trades(self, symbol, limit=50, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            # /v1/trade uses ``count`` in [1, 100].
            params = {
                'symbol': self.reformat_symbol(symbol),
                'count': max(1, min(int(limit), 100)),
            }
            response = self.session_unauth.get_trades(params)
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response, 60)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize to [{'price','quantity','timestamp','is_buyer_maker'}, ...].

        Hotcoin rows: {'amount','price','id','time','en_type','ts'} where
        ``en_type`` is the TAKER side ('bid' = taker bought → buyer_maker
        False; 'ask' = taker sold → buyer_maker True) and ``ts`` is ms.
        Rows arrive newest-first; order is preserved.
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            data = response.get('data') if isinstance(response, dict) else None
            trades = data.get('trades') if isinstance(data, dict) else None
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    en_type = str(trade.get('en_type', '')).lower()
                    is_buyer_maker = True if en_type == 'ask' else (
                        False if en_type == 'bid' else None)
                    if is_buyer_maker is None:
                        is_buyer_maker = self.parse_buyer_maker(trade)
                    ts = int(trade.get('ts', trade.get('time', 0)) or 0)
                    if 0 < ts < 10 ** 12:
                        ts *= 1000
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('amount',
                                          trade.get('quantity', 0))),
                        'timestamp': ts,
                        'is_buyer_maker': is_buyer_maker
                            if is_buyer_maker is not None else False,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol)
            if self._is_cache_valid(cache_dict, delay):
                v = cache_dict['value']
                if v.get('bid') == '' or v.get('ask') == '' or float(v['bid']) >= float(v['ask']):
                    return 0
                return float(v['ask']) if is_ask else float(v['bid'])
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            response = self.session_unauth.get_tickers(params)
            if not self.is_success(response):
                raise Exception(response)
            rows = self._ticker_rows(response)
            if not rows:
                return 0
            row = rows[0]
            price = float(row.get('last', 0) or 0)
            if price <= 0:
                # No last trade yet — fall back to the book side.
                bid, ask = self.get_bid_ask(symbol)
                if bid <= 0 or ask <= 0:
                    return 0
                price = ask if is_ask else bid
            else:
                bid = float(row.get('buy', 0) or 0)
                ask = float(row.get('sell', 0) or 0)
                if bid > 0 and ask > 0 and bid < ask:
                    self.redis_cache.save_data(
                        self.redis_cache.BEST_PRICE,
                        self._cache_key(),
                        symbol,
                        {"bid": bid, "ask": ask},
                        30)
            return price
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time=None, end_time=None, limit=200):
        """Raw candles. Hotcoin's ``to`` (end time) param is currently
        ignored server-side; ``start_time`` is unsupported by the endpoint
        (it returns the most recent ``limit`` candles, ascending).
        """
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe, timeframe)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': native_tf,
            }
            if end_time:
                params['to'] = self._to_ms(end_time)
            if limit:
                params['limit'] = int(limit)
            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Normalize Hotcoin candles to [ts,o,h,l,c,vol,quote_vol,trades] ascending.

        Raw rows are string arrays ``["ts_ms","o","h","l","c","vol","amount"]``
        (live-verified): ``vol`` is base volume, ``amount`` is quote volume,
        ts is already ms. No trade count is published → 0.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            response = self.get_klines(symbol, timeframe, start_time, end_time, limit)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data') if isinstance(response, dict) else None
            if not isinstance(candles, list):
                return self.error_message
            normalized = []
            for c in candles:
                if not isinstance(c, list) or len(c) < 5:
                    continue
                ts = int(float(c[0]))
                o = float(c[1])
                h = float(c[2])
                l = float(c[3])
                cl = float(c[4])
                v = float(c[5]) if len(c) > 5 else 0.0
                qv = float(c[6]) if len(c) > 6 else 0.0
                normalized.append([ts, o, h, l, cl, v, qv, 0])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """All 24h tickers. Returns a bare list of Hotcoin ticker rows."""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_tickers({})
            if not self.is_success(response):
                raise Exception(response)
            rows = self._ticker_rows(response)
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", rows, 30)
            return rows
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade schema.

        Hotcoin row fields: {symbol,high,vol,amount,last,low,buy,sell,
        change,open,ts}. Watch-outs handled via key overrides:
          - ``amount`` is the QUOTE volume (not in the default key tuple);
          - ``vol`` is the base volume (default tuple covers it);
          - ``change`` is a PERCENT — routed to priceChangePercent, with
            the absolute priceChange derived from open by the helper.
        """
        try:
            raw = self.get_tickers(delay)
            records = raw if isinstance(raw, list) else []
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                rec = normalize_ticker_record(
                    r,
                    quote_vol_keys=('amount', 'quoteVolume', 'qv'),
                    change_keys=('priceChange',),
                    change_pct_keys=('change', 'priceChangePercent', 'changePct'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_currency_pairs({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Normalize /v1/common/symbols into the canonical precision dict.

        Keys are the unified uppercase form (``BTCUSDT``). Per-symbol fields
        from Hotcoin: ``pricePrecision``/``amountPrecision`` (decimal places),
        ``minOrderCount`` (min base qty), ``minOrderAmount`` (min quote
        notional), ``state`` ('enable' = tradable).
        """
        symbol_details = self.get_symbol_details(delay)
        config = {}
        if not isinstance(symbol_details, dict):
            return config
        data = symbol_details.get('data')
        if not isinstance(data, list):
            return config
        wanted = None
        if symbol:
            wanted = re.sub(r'[^A-Z0-9]', '', str(symbol).upper())
        for info in data:
            if not isinstance(info, dict):
                continue
            sym = info.get('symbol')
            if not sym:
                continue
            key = str(sym).upper().replace('_', '')
            if wanted is not None and key != wanted:
                continue
            price_prec = int(info.get('pricePrecision', 0) or 0)
            qty_prec = int(info.get('amountPrecision', 0) or 0)
            entry = {
                'mintradeAmount': float(info.get('minOrderAmount', 0) or 0),
                'mintradingQty': float(info.get('minOrderCount', 0) or 0),
                'minStepQty': common.format_decimal_price(qty_prec),
                'minStepPrice': common.format_decimal_price(price_prec),
                'qtyPrecision': qty_prec,
                'pricePrecision': price_prec,
                'allowTradingAPI': info.get('state', '') == 'enable',
            }
            config[key] = entry
        if wanted is not None:
            return config.get(wanted, {})
        return config

    def _balance_data(self, delay=-1):
        """Fetch (and cache) the raw /v3/balance ``data`` dict."""
        current_function = 'get_account_wallet'
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key(''))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        response = self.session_auth.get_account_info({})
        if not self.is_success(response):
            raise Exception(response)
        data = response.get('data')
        if not isinstance(data, dict):
            raise Exception(response)
        if delay > 0:
            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key(''),
                data, 30)
        return data

    def get_account_wallet(self, delay=-1):
        """Per-coin balances: {COIN: {'free','frozen','equity'}}.

        /v3/balance → data.assets[{currency,free,frozen,total}]; ``equity``
        is Hotcoin's ``total`` (free + frozen).
        """
        try:
            data = self._balance_data(delay)
            assets = {}
            for row in data.get('assets') or []:
                if not isinstance(row, dict):
                    continue
                coin = row.get('currency')
                if not coin:
                    continue
                free = float(row.get('free', 0) or 0)
                frozen = float(row.get('frozen', 0) or 0)
                total = float(row.get('total', 0) or 0) or (free + frozen)
                assets[str(coin).upper()] = {
                    'free': free,
                    'frozen': frozen,
                    'equity': total,
                }
            return assets
        except Exception as e:
            return self.log_error(e) or {}

    def get_balance(self, token=None, delay=-1):
        """Single-token balance as (total, available)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0 and token:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']['total'], cache_dict['value']['free']
        try:
            wallet = self.get_account_wallet()
            if not wallet:
                return 0, 0
            if token is None:
                token = next(iter(wallet), None)
            if token is None:
                return 0, 0
            entry = wallet.get(str(token).upper()) or {}
            free = float(entry.get('free', 0))
            frozen = float(entry.get('frozen', 0))
            if delay > 0:
                self.redis_cache.save_data(
                    self.redis_cache.BALANCE,
                    self._cache_key(),
                    self._user_key(token),
                    {'total': free + frozen, 'free': free}, 30)
            return free + frozen, free
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=None):
        """Return ``(total_usd, usdt_free, assets_dict)``.

        Hotcoin publishes its own account valuation (``estUsdt``) alongside
        the per-coin balances in /v3/balance — use it for the total instead
        of re-pricing every coin. Per-coin USD values in ``assets`` come
        from the ``{COIN}_usdt`` ticker last price where one exists.
        assets[COIN] = [value_usdt, free, frozen].
        """
        try:
            data = self._balance_data()
            rows = data.get('assets') or []
            if not rows:
                return 0, 0, {}
            total_usd = float(data.get('estUsdt', 0) or 0)
            usdt_free = 0.0
            sym_to_price = {}
            tickers = self.get_tickers(9999)
            for t in (tickers if isinstance(tickers, list) else []):
                if not isinstance(t, dict):
                    continue
                sym = str(t.get('symbol', '')).upper().replace('_', '')
                last = float(t.get('last', 0) or 0)
                if sym and last > 0:
                    sym_to_price[sym] = last
            assets = {}
            skip = {str(t).upper() for t in (skip_token or ['USDT'])}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cu = str(row.get('currency', '')).upper()
                if not cu:
                    continue
                free = float(row.get('free', 0) or 0)
                frozen = float(row.get('frozen', 0) or 0)
                total = float(row.get('total', 0) or 0) or (free + frozen)
                if cu == 'USDT':
                    usdt_free = free
                    value = total
                else:
                    price = sym_to_price.get(f'{cu}USDT', 0)
                    value = total * price
                if cu not in skip and (free > 0 or frozen > 0):
                    assets[cu] = [round(value, 6), free, frozen]
            return round(total_usd, 6), usdt_free, assets
        except Exception as e:
            return self.log_error(e) or (0, 0, {})

    # ── Order lifecycle ─────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, force='GTC', orderType='limit',
                    clientOid=None, **kwargs):
        """Place a spot order.

        ``side`` is 'buy'/'sell'; ``orderType`` is 'limit'/'market'.
        ``force`` maps to Hotcoin's ``matchType``: GTC→0 (limit), market→1,
        post_only/maker→7, FOK→8, IOC→9. Market orders take ``marketUnit``
        ('amount' = base qty, default; 'funds' = quote amount) via kwargs.
        Returns the response ``data`` dict (``{'ID': order_id}``).
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            side_l = str(side).lower()
            if side_l not in ('buy', 'sell'):
                raise Exception(f"Invalid side: {side}")
            ot = str(orderType).lower()
            if ot == 'market':
                match_type = 1
            else:
                f = str(force or '').lower()
                if f in ('post_only', 'maker', 'po'):
                    match_type = 7
                elif f == 'fok':
                    match_type = 8
                elif f == 'ioc':
                    match_type = 9
                else:
                    match_type = 0
            if clientOid is None:
                clientOid = self.create_client_oid(symbol)
            params = {
                'symbol': re_symbol,
                'type': side_l,
                'tradeAmount': common.float_to_str(size),
                'matchType': match_type,
                'clientOrderId': str(clientOid)[:64],
            }
            if ot == 'market':
                params['marketUnit'] = kwargs.pop('marketUnit', 'amount')
            else:
                params['tradePrice'] = common.float_to_str(price)
            params.update({k: v for k, v in kwargs.items() if v is not None})
            response = self.session_auth.create_order(params)
            if self.is_success(response):
                return response.get('data', response)
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, orders):
        """Batch place (<=100). ``orders`` is a list of native Hotcoin order
        dicts ({'symbol','type','tradeAmount','tradePrice','matchType',
        'clientOrderId' REQUIRED on each}). Returns the data list of
        {'fid','errcode','clientOrderId','errmsg'} — errcode 200 = placed.
        """
        try:
            response = self.session_auth.batch_order({'orders': orders})
            if self.is_success(response):
                return response.get('data', response)
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def _resolve_order_id(self, symbol, clientOid):
        """clientOrderId → exchange order id via the per-symbol entrust list.

        Hotcoin has no lookup-by-clientOrderId endpoint, so scan the open +
        history rows (max 100 each) for a clientOrderId match. Returns None
        when not found.
        """
        params = {
            'symbol': self.reformat_symbol(symbol),
            'type': 0,  # 0 = all (current + history)
            'page': 1,
            'count': 100,
        }
        response = self.session_auth.get_open_orders(params)
        if not self.is_success(response):
            return None
        for row in (self._entrust_rows(response, 'entrutsCur')
                    + self._entrust_rows(response, 'entrutsHis')):
            if isinstance(row, dict) and str(row.get('clientOrderId', '')) == str(clientOid):
                return row.get('id')
        return None

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Order detail (GET /v1/order/detailById). Returns the ``data``
        dict: {'id','type' 0 buy/1 sell,'price','count','leftcount',
        'successamount','fees','last','statusCode','status','time',
        'clientOrderId','source'}.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0 and (orderId or clientOid):
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(orderId or clientOid))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if orderId is None and clientOid is not None:
                orderId = self._resolve_order_id(symbol, clientOid)
                if orderId is None:
                    raise Exception(f"order not found for clientOid {clientOid}")
            if orderId is None:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order({'id': str(orderId)})
            if self.is_success(response):
                data = response.get('data')
                if not isinstance(data, dict):
                    raise Exception(response)
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.ORDER_DETAIL,
                        self._cache_key(),
                        self._user_key(orderId or clientOid),
                        data, 300)
                return data
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, limit=100, delay=-1):
        """Open orders for ONE symbol (Hotcoin's /v1/order/entrust requires
        ``symbol``). Returns the bare ``entrutsCur`` list; rows carry no
        symbol field (the query is per-symbol) — side is ``type`` 0 buy /
        1 sell.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or ''))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if not symbol:
                raise Exception("Hotcoin /v1/order/entrust requires a symbol")
            params = {
                'symbol': self.reformat_symbol(symbol),
                'type': 1,  # 1 = current (open) orders
                'page': 1,
                'count': max(1, min(int(limit), 100)),
            }
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                rows = self._entrust_rows(response, 'entrutsCur')
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.OPEN_ORDER,
                        self._cache_key(),
                        self._user_key(symbol or ''),
                        rows, 30)
                return rows
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, start_time=None, end_time=None,
                           limit=100, delay=-1):
        """Filled/cancelled order history for ONE symbol (``symbol`` is
        required by /v1/order/entrust). Returns the bare ``entrutsHis`` list.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        try:
            if not symbol:
                raise Exception("Hotcoin /v1/order/entrust requires a symbol")
            params = {
                'symbol': self.reformat_symbol(symbol),
                'type': 2,  # 2 = history orders
                'page': 1,
                'count': max(1, min(int(limit), 100)),
            }
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                return self._entrust_rows(response, 'entrutsHis')
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, start_time=None, end_time=None,
                      limit=100, delay=-1):
        """Personal trade history (fills) via /v1/order/matchresults.

        ``symbol`` is REQUIRED by the endpoint. The time window is at most
        2 days wide and must end within the last 61 days; when omitted it
        defaults to the most recent 2 days. Returns the bare
        ``entrustdetail`` list: [{'createdAt' ms,'filledAmount','filledFees',
        'id','matchId','orderId','price','type' '0' buy/'1' sell,
        'role' taker/maker}].
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        try:
            if not symbol:
                raise Exception("Hotcoin /v1/order/matchresults requires a symbol")
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            end_ms = self._to_ms(end_time) or now_ms
            start_ms = self._to_ms(start_time) or end_ms - 2 * 24 * 3600 * 1000
            params = {
                'symbol': self.reformat_symbol(symbol),
                'startTimestamp': start_ms,
                'endTimestamp': end_ms,
                'size': max(1, min(int(limit), 100)),
            }
            response = self.session_auth.get_trade_history(params)
            if self.is_success(response):
                data = response.get('data')
                rows = data.get('entrustdetail') if isinstance(data, dict) else None
                return rows if isinstance(rows, list) else []
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Cancellation ─────────────────────────────────────────────────────

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        """Cancel one order. POST /v1/order/cancel is ASYNC — the response
        confirms acceptance, not final state; poll :meth:`get_order`
        (statusCode 5/8) when the final state matters.
        """
        try:
            if orderId is None and clientOid is not None:
                orderId = self._resolve_order_id(symbol, clientOid)
                if orderId is None:
                    raise Exception(f"order not found for clientOid {clientOid}")
            if orderId is None:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order({'id': str(orderId)})
            if self.is_success(response):
                return response.get('data', response)
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Batch cancel by ids (<=100 per request; longer lists are chunked).

        ``orderId`` is a list of exchange ids; alternatively ``clientOid``
        is a list of client order ids (resolved to exchange ids first).
        """
        try:
            ids = []
            if orderId:
                ids = [str(i) for i in orderId]
            elif clientOid:
                for oid in clientOid:
                    resolved = self._resolve_order_id(symbol, oid)
                    if resolved is not None:
                        ids.append(str(resolved))
            if not ids:
                raise Exception("Null Id and Oid")
            results = []
            for i in range(0, len(ids), 100):
                chunk = ids[i:i + 100]
                response = self.session_auth.cancel_orders(
                    {'orderIds': ','.join(chunk)})
                if not self.is_success(response):
                    raise Exception(response)
                results.append(response.get('data', response))
            return results[0] if len(results) == 1 else results
        except Exception as e:
            return self.log_error(e)

    # ── Open/close helpers ─────────────────────────────────────────────

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def _count_same_price(self, all_orders, side_l, ref_price, skip_text_id):
        """Count open orders on ``side_l`` ('buy'/'sell') pinned at
        ``ref_price``, ignoring rows whose clientOrderId contains
        ``skip_text_id``. Rows carry no symbol field — the entrust query is
        already per-symbol — and side is ``type`` 0 buy / 1 sell.
        """
        side_int = 0 if side_l == 'buy' else 1
        count = 0
        for order in all_orders:
            if not isinstance(order, dict):
                continue
            try:
                if int(order.get('type', -1)) != side_int:
                    continue
            except (TypeError, ValueError):
                continue
            if skip_text_id is not None:
                text = order.get('clientOrderId', '') or order.get('text', '')
                if skip_text_id in str(text):
                    continue
            if float(order.get('price', 0) or 0) == float(ref_price):
                count += 1
        return count

    def open_sell_skip_existing(self, symbol, qty, price_precision,
                                ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            # Precision applied BEFORE comparing with existing orders.
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = self._count_same_price(
                all_orders, 'sell', ask_price, skip_text_id)
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision,
                               bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(1)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = self._count_same_price(
                all_orders, 'buy', bid_price, skip_text_id)
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders=None):
        """Cancel open orders on one side of ``symbol``.

        Drops the first matching order at ``skip_price`` (keeps one
        ref-price pin around), skips orders whose ``clientOrderId`` contains
        ``skip_text_id`` (when set), and cancels the rest in batches of 100
        (Hotcoin's batchCancelOrders limit).
        """
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        if not isinstance(all_orders, list):
            return self.skip_message

        side_int = 0 if str(side).lower() == 'buy' else 1
        orders_id = []
        count_same_price = 0

        for order in all_orders:
            if not isinstance(order, dict):
                continue
            try:
                if int(order.get('type', -1)) != side_int:
                    continue
            except (TypeError, ValueError):
                continue
            if skip_text_id is not None:
                text = order.get('clientOrderId', '') or order.get('text', '')
                if skip_text_id in str(text):
                    continue
            price = float(order.get('price', 0) or 0)
            if price == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            order_id = order.get('id')
            if order_id:
                orders_id.append(str(order_id))

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:100])
                sleep(1)
        return self.skip_message

    # ── Position polling ──────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        """Cancel-and-poll until the order reaches a terminal state.

        Hotcoin's cancel is async, so re-check detailById (cache bypassed,
        delay=0) until statusCode lands in {3 filled, 5 cancelled,
        8 partial-cancelled}. ``get_order`` returns the bare data dict, so
        success is detected by the presence of ``statusCode`` rather than
        the response envelope.
        """
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid, delay=0)
            if isinstance(order, dict) and 'statusCode' in order:
                try:
                    status_code = int(order.get('statusCode', 0))
                except (TypeError, ValueError):
                    status_code = 0
                if status_code in _TERMINAL_STATUS:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if cancel_status == self.skip_message:
                # Already gone (filled/cancelled elsewhere, or not found).
                break
            if cancel_status != self.error_message:
                # Cancel accepted — async, so loop once more to confirm.
                cancel_status = self.error_message
            sleep(1)


if __name__ == "__main__":
    import env

HotcoinSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
