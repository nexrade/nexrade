"""OrangeX spot SDK (JSON-RPC 2.0 venue, ``https://api.orangex.com``).

OrangeX spot uses the same JSON-RPC 2.0 transport and OAuth bearer-token
auth as its futures surface. Key differences from standard REST spot SDKs:

* **No bulk ticker endpoint**: ``/public/tickers`` returns ``[]`` for spot
  and ``/public/ticker`` rejects spot instrument names (error 5001).
  ``get_tickers`` fans out per-instrument order-book queries to synthesise
  last-price / bid / ask. Results are cached aggressively.
* **Klines require auth**: ``/private/get_tradingview_chart_data`` needs a
  bearer token despite serving public candle data.
* **Separate buy/sell**: ``/private/buy`` and ``/private/sell`` instead of
  a unified place-order. ``order_type`` is ``limit``/``market``; TIF rides
  in ``time_in_force`` (``good_til_cancelled``/``fill_or_kill``/
  ``immediate_or_cancel``); ``post_only`` is a boolean flag.
* **Instruments**: ``BTC-USDT-SPOT`` format; ``show_name`` = ``BTC/USDT``.
  ``reformat_symbol`` maps canonical ``BTCUSDT`` -> ``BTC-USDT-SPOT``.
* **Order states**: ``open``/``partially_filled`` (working), ``filled``
  (done), ``cancelled``/``rejected`` (gone).
* **Trades**: ``tick_direction`` field (``buy``/``sell``) indicates taker
  side; ``is_buyer_maker = (tick_direction == 'sell')``.
* **Balance**: ``/private/get_assets_info`` with ``asset_type=["SPOT"]``
  returns per-currency rows with ``available``/``frozen``/``total``.
* **custom_order_id** regex: ``^[\\.A-Z\\:/a-z0-9_-]{1,36}$``.
"""

import inspect
import os
import sys
import requests
from pathlib import Path

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from time import sleep
from typing import Any, Dict, List
from datetime import datetime
import re
import random

from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.orangex import OrangexSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
    '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
    '1d': 'D', '1w': 'W', '1M': 'M',
}

_TIF_MAP = {
    'post_only': 'good_til_cancelled',
    'gtc': 'good_til_cancelled',
    'ioc': 'immediate_or_cancel',
    'fok': 'fill_or_kill',
}


class OrangexSpotSdk(Base):
    """OrangeX spot SDK. Config keys follow the repo-wide spot convention."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        BaseSpot.check_subclass(type(self))

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 15)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
        self.save_header = config.get('save_header', False)
        self.testnet = config.get('testnet', False)
        self.redis_cache: RedisCache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.create_symbol_details = config.get('create_symbol_details', False)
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
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        self.session_unauth = OrangexSpotApi(
            "", "", "", self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = OrangexSpotApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    # ------------------------------------------------------------------
    # Symbols
    # ------------------------------------------------------------------

    def reformat_symbol(self, symbol):
        """Canonical ``BTCUSDT`` -> OrangeX spot native ``BTC-USDT-SPOT``."""
        if not symbol:
            return symbol
        s = str(symbol).upper().replace('_', '').replace('/', '')
        if s.endswith('-SPOT'):
            return s
        return re.sub(r'(USDT|USDC|USD|TRY|EUR|BTC|ETH)$', r'-\1-SPOT', s)

    def _unformat_symbol(self, native):
        """``BTC-USDT-SPOT`` -> ``BTCUSDT``."""
        return str(native or '').upper().replace('-', '').replace('_SPOT', '').replace('SPOT', '')

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def is_success(self, response):
        """OrangeX JSON-RPC: success = ``result`` present, no ``error``."""
        if not isinstance(response, dict):
            return False
        if 'error' in response:
            return False
        return 'result' in response

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        if self.is_show_error:
            mess = "*ERROR* " + str(func) + " | " + str(error)
            if html_error := self.extract_html_error(error):
                mess += " | html_error=" + str(html_error)
            if params:
                mess += " | params=" + str(params)
            self.log(mess)
        err_str = str(error).lower()
        if any(k in err_str for k in (
            'insufficient', 'balance', 'order does not exist',
            'bad request', 'invalid parameter', 'authentication failure',
            'instrument does not exist',
        )):
            return self.skip_message
        if func == 'get_price':
            return 0
        elif func == 'get_bid_ask':
            return 0, 0
        elif func == 'get_balance':
            return 0, 0
        elif func in ('place_order', 'batch_place_orders'):
            if any(k in err_str for k in ('insufficient', 'balance', 'minimum')):
                return self.skip_message
        elif func in ('cancel_order', 'cancel_orders'):
            if 'not found' in err_str or 'cancelled' in err_str:
                return self.skip_message
        if not self.debug:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------

    def get_price(self, symbol, is_ask=True, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                return val['ask'] if is_ask else val['bid']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': re_symbol, 'depth': 5})
            if self.is_success(response):
                data = response.get('result', {})
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_bid_ask(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                val = cache_dict['value']
                b, a = val.get('bid', 0), val.get('ask', 0)
                if not b or not a or float(b) >= float(a):
                    return 0, 0
                return b, a
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': re_symbol, 'depth': 5})
            if self.is_success(response):
                data = response.get('result', {})
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE, self._cache_key(), symbol,
                    {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_orderbook(self, symbol, limit=20, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': re_symbol, 'depth': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK, self._cache_key(), symbol,
                    response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_order_book(
                {'instrument_name': re_symbol, 'depth': limit})
            if not self.is_success(response):
                return self.error_message
            data = response.get('result', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_unauth.get_last_trades(
                {'instrument_name': re_symbol, 'count': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES, self._cache_key(), symbol,
                    response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            data = response.get('result', {})
            trades = data.get('trades', []) if isinstance(data, dict) else []
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    td = trade.get('tick_direction', '').lower()
                    is_buyer_maker = (td == 'sell')
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('amount', 0)),
                        'timestamp': int(trade.get('timestamp', 0)),
                        'is_buyer_maker': is_buyer_maker,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_my_trades(self, symbol, limit=100, delay=-1):
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_auth.get_user_trades_by_instrument(
                {'instrument_name': re_symbol, 'count': limit})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP.get(timeframe, '1')
            start_s = int(self._to_ms(start_time) / 1000) if start_time else None
            end_s = int(self._to_ms(end_time) / 1000) if end_time else None
            params = {'instrument_name': re_symbol, 'resolution': native_tf}
            if start_s:
                params['start_timestamp'] = start_s
            if end_s:
                params['end_timestamp'] = end_s
            response = self.session_auth.get_tradingview_chart_data(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            re_symbol = self.reformat_symbol(symbol)
            native_tf = _TIMEFRAME_MAP[timeframe]
            end_ms = self._to_ms(end_time) or int(datetime.now().timestamp() * 1000)
            if start_time is None:
                tf_minutes = {'1':1,'3':3,'5':5,'15':15,'30':30,'60':60,'120':120,
                              '240':240,'360':360,'720':720,'D':1440,'W':10080,'M':43200}
                mins = tf_minutes.get(native_tf, 1)
                start_ms = end_ms - mins * 60 * 1000 * int(limit)
            else:
                start_ms = self._to_ms(start_time)
            start_s = int(start_ms / 1000)
            end_s = int(end_ms / 1000)
            params = {
                'instrument_name': re_symbol,
                'resolution': native_tf,
                'start_timestamp': start_s,
                'end_timestamp': end_s,
            }
            response = self.session_auth.get_tradingview_chart_data(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('result', {})
            ts_arr = data.get('t', [])
            o_arr = data.get('o', [])
            h_arr = data.get('h', [])
            l_arr = data.get('l', [])
            c_arr = data.get('c', [])
            v_arr = data.get('v', [])
            normalized = []
            for i in range(len(ts_arr)):
                try:
                    ts = int(ts_arr[i])
                    if ts < 10**12:
                        ts *= 1000
                    normalized.append([
                        ts,
                        float(o_arr[i]),
                        float(h_arr[i]),
                        float(l_arr[i]),
                        float(c_arr[i]),
                        float(v_arr[i]) if i < len(v_arr) else 0.0,
                        0.0,
                        0,
                    ])
                except (ValueError, TypeError, IndexError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Tickers (synthesised — no bulk endpoint for spot)
    # ------------------------------------------------------------------

    def get_symbol_details(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_unauth.get_instruments({'kind': 'spot'})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """No bulk ticker — see get_ticker_note().

        OrangeX exposes no all-tickers RPC. The previous implementation
        synthesized a ticker per instrument by fanning out one order-book
        request per symbol (~578 sequential calls = minutes), producing an
        unusable blocking method. get_tickers now raises; use get_price /
        get_bid_ask for live data, or MyTrades for the account view.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            details = self.get_symbol_details(9999)
            if not self.is_success(details):
                raise Exception(details)
            instruments = details.get('result', [])
            if not isinstance(instruments, list):
                raise Exception(details)
            raise NotImplementedError(
                'OrangeX spot has no bulk ticker; per-instrument fanout of '
                'order books would block for minutes. Use get_price / '
                'get_bid_ask per symbol instead.')
            tickers = []
            for inst in instruments:
                if not isinstance(inst, dict):
                    continue
                if not inst.get('is_active', False):
                    continue
                name = inst.get('instrument_name', '')
                if not name:
                    continue
                ob_resp = self.session_unauth.get_order_book(
                    {'instrument_name': name, 'depth': 1})
                bid = 0.0
                ask = 0.0
                last = 0.0
                if self.is_success(ob_resp):
                    ob_data = ob_resp.get('result', {})
                    bids = ob_data.get('bids', [])
                    asks = ob_data.get('asks', [])
                    if bids:
                        bid = float(bids[0][0])
                    if asks:
                        ask = float(asks[0][0])
                    if bid and ask:
                        last = (bid + ask) / 2.0
                tickers.append({
                    'instrument_name': name,
                    'symbol': self._unformat_symbol(name),
                    'last_price': str(last),
                    'best_bid_price': str(bid),
                    'best_ask_price': str(ask),
                    'stats': {
                        'high': '0',
                        'low': '0',
                        'volume': '0',
                        'price_change': '0',
                    },
                    'timestamp': str(int(datetime.now().timestamp() * 1000)),
                })
            result = {'result': tickers}
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "",
                result, 9999)
            return result
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw, candidate_paths=[('result',)])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                enriched = dict(r)
                enriched['symbol'] = self._unformat_symbol(
                    enriched.get('instrument_name', enriched.get('symbol', '')))
                stats = enriched.get('stats', {}) or {}
                enriched['highPrice'] = stats.get('high', '0')
                enriched['lowPrice'] = stats.get('low', '0')
                enriched['volume'] = stats.get('volume', '0')
                enriched['priceChangePercent'] = stats.get('price_change', '0')
                rec = self.normalize_ticker_record(
                    enriched,
                    symbol_keys=('symbol',),
                    last_keys=('last_price', 'lastPrice'),
                    bid_keys=('best_bid_price', 'bidPrice', 'bid'),
                    ask_keys=('best_ask_price', 'askPrice', 'ask'),
                    high_keys=('highPrice',),
                    low_keys=('lowPrice',),
                    vol_keys=('volume',),
                    change_pct_keys=('priceChangePercent',),
                    ts_keys=('timestamp', 'ts'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by unified symbol (BTCUSDT).

        OrangeX instruments carry ``quantityPrec`` (int decimal places),
        ``tick_size`` (string price step), ``min_qty``, ``min_notional``,
        ``leverage`` (0 for spot).
        """
        def _precision_key(native):
            return str(native or '').upper().replace('-', '').replace('_SPOT', '').replace('SPOT', '')

        def _process_symbol_info(info):
            tick = info.get('tick_size', '0.01')
            min_qty = info.get('min_qty', info.get('min_trade_amount', '0'))
            return {
                'pricePrecision': len(common.float_to_str(tick).split('.')[-1]) if '.' in common.float_to_str(tick) else 0,
                'qtyPrecision': int(info.get('quantityPrec', 0)),
                'minStepPrice': float(tick),
                'minStepQty': float(min_qty),
                'sizeMultiplier': float(min_qty),
                'mintradeUSDT': float(info.get('min_notional', 0)),
                'mintradingQty': float(min_qty),
                'minLever': 1,
                'maxLever': max(1, int(info.get('leverage', 1) or 1)),
                'maxtradingQty': None,
                'tickSize': float(tick),
                'nativeSymbol': info.get('instrument_name', ''),
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if not info.get('is_active', False):
                    continue
                native = info.get('instrument_name', '')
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
        items = symbol_details.get('result', [])
        if not isinstance(items, list):
            return config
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
        return config

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------

    def get_account_wallet(self, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET, self._cache_key(), self._user_key())
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_assets_info({'asset_type': ['SPOT']})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET, self._cache_key(), self._user_key(),
                    response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE, self._cache_key(), self._user_key(token))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session_auth.get_assets_info({'asset_type': ['SPOT']})
            if self.is_success(response):
                data = response.get('result', [])
                for row in (data if isinstance(data, list) else []):
                    if str(row.get('currency', '')).upper() == str(token).upper():
                        avail = float(row.get('available', 0))
                        frozen = float(row.get('frozen', 0))
                        result = (avail, frozen)
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE, self._cache_key(),
                            self._user_key(token), result, 9999)
                        return result
                result = (0.0, 0.0)
                self.redis_cache.save_data(
                    self.redis_cache.BALANCE, self._cache_key(),
                    self._user_key(token), result, 9999)
                return result
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """OrangeX custom_order_id regex: ^[\\.A-Z\\:/a-z0-9_-]{1,36}$"""
        random_suffix = str(common.random_digits(8))
        if is_custom:
            cleaned = re.sub(r'[^0-9a-zA-Z_.:-]', '', name_strategy)
            return f"{cleaned}{random_suffix}"[:36]
        cleaned = re.sub(r'[^0-9a-zA-Z_.:-]', '', symbol)
        return f"{cleaned}{random_suffix}"[:36]

    def place_order(self, symbol, size, price, side, force='gtc',
                    orderType='limit', client_oid=None, **kwargs):
        """Place order via /private/buy or /private/sell.

        OrangeX spot uses separate buy/sell methods rather than a unified
        place-order with a side param. ``force`` maps to ``time_in_force``;
        ``post_only`` is a boolean flag on the order itself.
        """
        try:
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            re_symbol = self.reformat_symbol(symbol)
            tif = _TIF_MAP.get(force, 'good_til_cancelled')
            is_post_only = (force == 'post_only')
            params = {
                'instrument_name': re_symbol,
                'amount': common.float_to_str(size),
                'type': orderType.lower(),
                'time_in_force': tif,
                'post_only': is_post_only,
                'custom_order_id': client_oid,
            }
            if orderType.lower() == 'limit':
                params['price'] = common.float_to_str(price)
            method = 'private/buy' if str(side).lower() == 'buy' else 'private/sell'
            if method == 'private/buy':
                response = self.session_auth.buy(params)
            else:
                response = self.session_auth.sell(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orders):
        """Place multiple orders sequentially (no native batch endpoint)."""
        results = []
        for o in (orders or []):
            r = self.place_order(
                symbol, o.get('size', 0), o.get('price', 0),
                o.get('side', 'buy'), o.get('force', 'gtc'),
                o.get('orderType', 'limit'), o.get('client_oid'))
            results.append(r)
        return results

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            oid = orderId or clientOid
            if not oid:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel({'order_id': str(oid)})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderIds=None):
        """Cancel multiple orders by ID."""
        results = []
        for oid in (orderIds or []):
            r = self.cancel_order(symbol, orderId=oid)
            results.append(r)
        return results

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        oid = orderId or clientOid
        if delay > 0 and oid:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(str(oid)))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            if not oid:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order_state({'order_id': str(oid)})
            if self.is_success(response):
                if oid:
                    self.redis_cache.save_data(
                        self.redis_cache.ORDER_DETAIL, self._cache_key(),
                        self._user_key(str(oid)), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders_by_instrument(
                {'instrument_name': re_symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.OPEN_ORDER, self._cache_key(),
                    self._user_key(symbol), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol, limit=100, delay=-1):
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ALL_ORDER, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            response = self.session_auth.get_order_history_by_instrument(
                {'instrument_name': re_symbol, 'count': limit})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ALL_ORDER, self._cache_key(),
                    self._user_key(symbol), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ------------------------------------------------------------------
    # Lifecycle methods (required by BaseSpot)
    # ------------------------------------------------------------------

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
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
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
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                sleep(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            orders_list = all_orders.get('result', []) if isinstance(all_orders, dict) else []
            count_same_price = 0
            for order in orders_list:
                if not isinstance(order, dict):
                    continue
                inst = order.get('instrument_name', '')
                if inst not in [symbol, re_symbol] and self._unformat_symbol(inst) != symbol.upper():
                    continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "sell", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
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
            orders_list = all_orders.get('result', []) if isinstance(all_orders, dict) else []
            count_same_price = 0
            for order in orders_list:
                if not isinstance(order, dict):
                    continue
                inst = order.get('instrument_name', '')
                if inst not in [symbol, re_symbol] and self._unformat_symbol(inst) != symbol.upper():
                    continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "buy", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders=None):
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        re_symbol = self.reformat_symbol(symbol)
        orders_list = all_orders.get('result', []) if isinstance(all_orders, dict) else []
        orders_id = []
        count_same_price = 0
        for order in orders_list:
            if not isinstance(order, dict):
                continue
            inst = order.get('instrument_name', '')
            if inst not in [symbol, re_symbol] and self._unformat_symbol(inst) != symbol.upper():
                continue
            order_side = str(order.get('direction', order.get('side', ''))).lower()
            if order_side != str(side).lower():
                continue
            if skip_text_id is not None:
                cid = str(order.get('custom_order_id', order.get('clientOrderId', '')))
                if skip_text_id in cid:
                    continue
            if float(order.get('price', 0)) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            oid = order.get('order_id', order.get('orderId', order.get('id', '')))
            if oid:
                orders_id.append(str(oid))
        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)

    def total_assets(self, skip_token=None):
        skip_token = skip_token or []
        try:
            response = self.session_auth.get_assets_info({'asset_type': ['SPOT']})
            if not self.is_success(response):
                raise Exception(response)
            data = response.get('result', [])
            if not isinstance(data, list):
                return 0, 0, {}
            total_usd = 0.0
            usdt_free = 0.0
            assets = {}
            for row in data:
                currency = str(row.get('currency', '')).upper()
                if currency in skip_token:
                    continue
                free = float(row.get('available', 0))
                frozen = float(row.get('frozen', 0))
                mark = float(row.get('mark_price', 0))
                usd_val = (free + frozen) * mark if mark else 0.0
                total_usd += usd_val
                if currency == 'USDT':
                    usdt_free = free
                assets[currency] = [usd_val, free, frozen]
            return total_usd, usdt_free, assets
        except Exception as e:
            return self.log_error(e) or (0, 0, {})


if __name__ == "__main__":
    import env
