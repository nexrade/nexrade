import inspect
import os
import random
import re
import sys
import time
from pathlib import Path

import requests

root_dir = Path(__file__).resolve().parents[3]  # project root (nexrade/sdk/spot -> repo root)
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from datetime import datetime, timedelta
from time import sleep
from typing import Any, Dict

from nexrade.sdk.base import Base
from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.weex import WeexSpotApi
from nexrade.utils import common
from nexrade.utils.normalize import normalize_ticker_record, unwrap_tickers_response
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# WEEX spot interval strings — kept in canonical nexrade form because WEEX
# accepts them verbatim. See https://www.weex.com/api-doc/ai.
_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
}


class WeexSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required spot method is missing.
        # BaseSpot.REQUIRED_METHODS is the authoritative 31-method checklist.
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
        self.redis_cache: RedisCache = config.get(
            'redis_cache', RedisCacheManager.get_instance(self.redis_index))
        self.error_waiting = config.get('error_waiting', self.error_waiting)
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

        self.session_unauth = WeexSpotApi('', '', self.timeout,
            scraping=self.scraping, save_header=self.save_header)
        self.session_auth = WeexSpotApi(self.api_key, self.secret, self.passphrase,
            self.timeout, proxies=self.proxies, save_header=self.save_header)

        if self.create_symbol_details:
            self.symbol_details = self.get_precision()

    def is_success(self, json):
        if not isinstance(json, dict):
            return isinstance(json, list)
        # transport-level failure from the API layer ({'error': str})
        if 'error' in json:
            return False
        if 'code' in json and 'msg' in json:
            return json.get('code') == 0 or json.get('code') == '0'
        # bare success shape (ticker, depth)
        if 'bids' in json and 'asks' in json:
            return True
        if 'symbol' in json and 'lastPrice' in json:
            return True
        return True  # assume success for list responses, etc.

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def _default_handle_error(self, func, error, params=None, *args, **kwargs):
        if self.is_show_error:
            mess = f"*ERROR* {func} | {error}"
            if html_error := self.extract_html_error(error):
                mess += f" | html_error={html_error}"
            if params:
                mess += f" | params={params}"
            self.log(mess)
        if func == 'get_price':
            return 0
        elif func == 'get_bid_ask':
            return 0, 0
        elif func == 'get_balance':
            return 0, 0
        elif func in ('place_order', 'batch_place_orders'):
            err = str(error).lower()
            # WEEX error code 1044 = invalid ACCESS_KEY, 1021 = timestamp
            # outside recvWindow, 2010 = order would immediately trigger.
            # Treat anything with explicit code as non-retryable.
            if any(t in err for t in ('"code":-1044', '"code":-2010', '"code":-1021',
                                       'insufficient', 'balance not enough')):
                return self.skip_message
        elif func in ('cancel_order', 'cancel_orders'):
            if 'order not found' in str(error).lower() or '"code":-2013' in str(error):
                return self.skip_message
        if self.debug == False:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    def reformat_symbol(self, symbol):
        """WEEX spot uses uppercase no-delimiter form (``BTCUSDT``)."""
        if not symbol:
            return symbol
        return symbol.upper().replace('-', '').replace('/', '').replace('_', '')

    def _order_list(self, response):
        """Open orders / history may be a bare list or wrapped in ``data``.

        Both ``GET /api/v3/openOrders`` and ``GET /api/v3/allOrders`` return
        bare lists in the spot API.
        """
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            data = response.get('data')
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                for k in ('list', 'orders', 'rows'):
                    if isinstance(data.get(k), list):
                        return data[k]
        return []

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': 5}
            response = self.session_unauth.get_book_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            # response is a flat list of {bidPrice, askPrice, ...}
            if not isinstance(response, list) or len(response) == 0:
                return 0, 0
            best = response[0] if isinstance(response[0], dict) else response
            bid = float(best.get('bidPrice', 0))
            ask = float(best.get('askPrice', 0))
            if bid <= 0 or ask <= 0 or bid >= ask:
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
        # WEEX spot accepts exactly one depth value: ``15``. Other integers
        # return ``-1142 Parameter 'limit' is invalid``. Clamp so callers
        # asking for a deeper book silently get the deepest allowed instead
        # of a 400.
        if limit != 15:
            limit = 15
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': 15}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response):
                return self.error_message
            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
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
            params = {'symbol': self.reformat_symbol(symbol), 'limit': limit}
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
        """Normalize market trades to [{'price','quantity','timestamp','is_buyer_maker'}, ...]."""
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self._order_list(response)
            if not isinstance(trades, list):
                return []
            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'isBuyerMaker' in trade:
                        is_buyer_maker = bool(trade['isBuyerMaker'])
                    ts = int(trade.get('time', trade.get('timestamp', 0)))
                    # WEEX emits ms already (verified against live trades).
                    if 0 < ts < 10 ** 12:
                        ts *= 1000
                    normalized.append({
                        'price': float(trade.get('price', 0)),
                        'quantity': float(trade.get('qty',
                                          trade.get('quantity',
                                                    trade.get('size', 0)))),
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
            response = self.session_unauth.get_price_ticker(params)
            if not self.is_success(response):
                raise Exception(response)
            data = self._order_list(response)
            if not data:
                return 0
            row = data[0] if isinstance(data[0], dict) else response
            price = float(row.get('price', 0))
            if price <= 0:
                # /ticker/price has no bid/ask; fall back to the orderbook
                # so get_price is useful even when only depth is cached.
                bid, ask = self.get_bid_ask(symbol)
                if bid <= 0 or ask <= 0:
                    return 0
                price = ask if is_ask else bid
            else:
                self.redis_cache.save_data(
                    self.redis_cache.BEST_PRICE,
                    self._cache_key(),
                    symbol,
                    {"bid": price, "ask": price},
                    30)
            return price
        except Exception as e:
            return self.log_error(e)

    def get_klines(self, symbol, timeframe, start_time=None, end_time=None, limit=200):
        try:
            native_tf = _TIMEFRAME_MAP.get(timeframe, timeframe)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': native_tf,
                'limit': int(limit),
            }
            if start_time:
                params['startTime'] = self._to_ms(start_time)
            if end_time:
                params['endTime'] = self._to_ms(end_time)
            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                raise Exception(response)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        """Normalize WEEX klines to [ts,o,h,l,c,vol,quote_vol,trades] ascending.

        WEEX klines return 11 fields per candle:
          [ts_ms, open, high, low, close, volume, close_time, quote_volume,
           trades, taker_buy_volume, taker_buy_quote_volume]
        Index 0 is already in milliseconds (verified live), unlike many
        other exchanges where it's seconds.
        """
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            params = {
                'symbol': self.reformat_symbol(symbol),
                'interval': native_tf,
                'limit': int(limit),
            }
            if start_ms:
                params['startTime'] = start_ms
            if end_ms:
                params['endTime'] = end_ms
            response = self.session_unauth.get_klines(params)
            if not self.is_success(response):
                return self.error_message
            candles = self._order_list(response)
            if not isinstance(candles, list):
                return self.error_message
            normalized = []
            for c in candles:
                if not isinstance(c, list) or len(c) < 5:
                    continue
                ts = int(c[0])
                # ts is already ms - no scaling needed.
                o = float(c[1])
                h = float(c[2])
                l = float(c[3])
                cl = float(c[4])
                v = float(c[5]) if len(c) > 5 else 0.0
                qv = float(c[7]) if len(c) > 7 else 0.0
                n = int(c[8]) if len(c) > 8 else 0
                normalized.append([ts, o, h, l, cl, v, qv, n])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        """All tickers (paginated). Returns bare list per WEEX."""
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
            # /ticker/24hr without symbol returns all symbols.
            response = self.session_unauth.get_ticker({})
            if not self.is_success(response):
                raise Exception(response)
            data = self._order_list(response)
            self.redis_cache.save_data(
                self.redis_cache.TICKER, self._cache_key(), "", data, 30)
            return data
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        """Return all 24h tickers in the unified nexrade schema."""
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw) if isinstance(raw, dict) \
                else (raw if isinstance(raw, list) else [])
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # WEEX field names already match the canonical schema on
                # lastPrice/bidPrice/askPrice/openPrice/highPrice/lowPrice;
                # volume/quoteVolume are the BASE/QUOTE volumes respectively
                # (verified live). Pass through the helper - it accepts all
                # those names via its default key tuples.
                rec = self.normalize_ticker_record(r)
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
            response = self.session_unauth.get_exchange_info({})
            if not self.is_success(response):
                raise Exception(response)
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "",
                response, 9999)
            return response
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Normalize symbol info into the canonical precision dict.

        WEEX spot's exchangeInfo returns ``symbols`` with ``baseAsset``,
        ``quoteAsset``, ``baseAssetPrecision``, ``quotePrecision``, ``filters``
        containing PRICE_FILTER (tickSize) and LOT_SIZE (stepSize + minQty).
        """
        def create_symbol_lookup(tickers):
            return {item.get('symbol'): item for item in tickers or []}

        def _process(info, ticker_lookup):
            sym = info.get('symbol')
            if not sym:
                return None
            tick_size = step_size = min_qty = 0.0
            for f in info.get('filters', []):
                ft = f.get('filterType')
                if ft == 'PRICE_FILTER':
                    tick_size = float(f.get('tickSize', 0))
                elif ft == 'LOT_SIZE':
                    step_size = float(f.get('stepSize', 0))
                    min_qty = float(f.get('minQty', 0))
            price_prec = common.decimals_from_step(tick_size) if tick_size > 0 \
                else int(info.get('quotePrecision', 0) or 0)
            qty_prec = common.decimals_from_step(step_size) if step_size > 0 \
                else int(info.get('baseAssetPrecision', 0) or 0)
            # MIN_NOTIONAL or NOTIONAL filter carries minimum order cost.
            min_notional = 0.0
            for f in info.get('filters', []):
                if f.get('filterType') in ('MIN_NOTIONAL', 'NOTIONAL'):
                    min_notional = float(f.get('minNotional',
                                               f.get('notional', 0)) or 0)
                    break
            # If the exchange doesn't publish a min-notional, fall back to
            # bid * minQty on the matching ticker.
            if min_notional == 0 and sym in ticker_lookup:
                bid = float(ticker_lookup[sym].get('bidPrice', 0))
                if bid > 0 and min_qty > 0:
                    min_notional = round(min_qty * bid, 4)
            return {
                'mintradeAmount': min_notional,
                'mintradingQty': min_qty,
                'minStepQty': step_size,
                'minStepPrice': tick_size,
                'qtyPrecision': qty_prec,
                'pricePrecision': price_prec,
                'allowTradingAPI': info.get('status', '') == 'TRADING',
            }

        symbol_details = self.get_symbol_details(delay)
        tickers = self.get_tickers(9999)
        symbol_lookup = create_symbol_lookup(tickers) if self.is_success(tickers) else {}

        config = {}
        if not isinstance(symbol_details, dict):
            return config
        for info in symbol_details.get('symbols', []):
            if not isinstance(info, dict):
                continue
            sym = info.get('symbol', '')
            if symbol is not None and sym != symbol:
                continue
            if info.get('status') and info.get('status') != 'TRADING':
                continue
            entry = _process(info, symbol_lookup)
            if entry:
                config[sym] = entry
        return config[symbol] if symbol else config

    def get_account_wallet(self, delay=-1):
        """Per-coin balance breakdown: returns a list of coin dicts.

        WEEX spot GET /api/v3/account returns ``{"accountType":"SPOT", ...}``
        or a per-coin breakdown. The wrapper here normalises to a dict
        keyed by coin name with ``free`` / ``frozen`` (alias of locked).
        """
        try:
            response = self.session_auth.get_account({})
            if not self.is_success(response):
                return {}
            # WEEX may return either a wrapped dict or a list of per-coin dicts.
            if isinstance(response, list):
                rows = response
            elif isinstance(response, dict):
                if response.get('code') in (0, '0') and 'balances' in response:
                    rows = response['balances']
                elif 'balances' in response:
                    rows = response['balances']
                elif 'data' in response:
                    rows = response['data'] if isinstance(response['data'], list) \
                        else [response['data']]
                else:
                    rows = [response]
            else:
                return {}
            assets = {}
            for row in rows:
                coin = row.get('asset') or row.get('coinName') or row.get('ccy')
                if not coin:
                    continue
                assets[coin.upper()] = {
                    'free': float(row.get('free') or row.get('available') or 0),
                    'frozen': float(row.get('locked') or row.get('frozen') or 0),
                    'equity': float(row.get('equity', 0)) or None,
                }
            return assets
        except Exception as e:
            return self.log_error(e) or {}

    def get_balance(self, token=None):
        """Single-token balance as (total, available).

        ``token`` is normalised to upper-case to match the asset keys
        in ``get_account_wallet``.
        """
        wallet = self.get_account_wallet()
        if not wallet:
            return 0, 0
        if token is None:
            token = next(iter(wallet), None)
        if token is None:
            return 0, 0
        entry = wallet.get(token.upper()) or {}
        free = float(entry.get('free', 0))
        frozen = float(entry.get('frozen', 0))
        return free + frozen, free

    def total_assets(self, skip_token=None):
        """Return ``(total_usd, usdt_free, assets_dict)``.

        WEEX spot's tickers carry ``lastPrice`` per symbol but no stable USDT
        valuation endpoint. We use the USDT-quoted price for each asset
        when available; non-UST assets are skipped from the USD total
        rather than guessing at a value.
        """
        try:
            wallet = self.get_account_wallet()
            if not wallet:
                return 0, 0, {}
            assets = {}
            total_usd = 0.0
            usdt_free = float(wallet.get('USDT', {}).get('free', 0))
            symbols = self.get_tickers(9999)
            sym_to_price = {}
            for t in (symbols or []):
                sym = t.get('symbol', '')
                last = float(t.get('lastPrice', 0))
                if sym and last > 0:
                    sym_to_price[sym] = last
            skip = {t.upper() for t in (skip_token or ['USDT'])}
            for coin, entry in wallet.items():
                cu = coin.upper()
                free = float(entry.get('free', 0))
                frozen = float(entry.get('frozen', 0))
                if cu == 'USDT':
                    total_usd += free + frozen
                else:
                    # try USDT pairs first (BTCUSDT, ETHUSDT, ...)
                    price = sym_to_price.get(f'{cu}USDT')
                    if price is None and cu.endswith('USDT'):
                        # token whose base asset is itself USDT-quoted
                        # (e.g. WIFUSDT) - try WIF/USDT directly
                        base = cu[:-4]
                        price = sym_to_price.get(f'{base}USDT')
                    if price is not None:
                        total_usd += (free + frozen) * price
                if cu not in skip:
                    assets[cu] = [round(total_usd, 6), free, frozen]
            return round(total_usd, 6), usdt_free, assets
        except Exception as e:
            return self.log_error(e) or (0, 0, {})

    # ── Order lifecycle ─────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, force='GTC', orderType='limit',
                    clientOid=None, **kwargs):
        """Place a spot order.

        ``side`` is 'buy' or 'sell'; ``orderType`` is 'limit' or 'market'.
        ``force`` (GTC/IOC/FOK) maps to ``timeInForce`` for limit orders.
        Additional kwargs (``quoteOrderQty``, etc.) are forwarded as-is.
        """
        try:
            symbol = self.reformat_symbol(symbol)
            side = side.lower()
            ot = orderType.lower()
            tif = force.upper() if force.lower() in ('gtc', 'ioc', 'fok') else 'GTC'
            if clientOid is None:
                clientOid = self.create_client_oid(symbol)
            params = {
                'symbol': symbol,
                'side': side,
                'type': ot,
                'quantity': common.float_to_str(size),
                'clientOrderId': clientOid,
            }
            if ot != 'market':
                params['price'] = common.float_to_str(price)
                params['timeInForce'] = tif
            params.update({k: v for k, v in kwargs.items() if v is not None})
            response = self.session_auth.place_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, orders):
        """Batch place. ``orders`` is a list of dicts, each a single-order payload."""
        try:
            response = self.session_auth.batch_order({'orders': orders})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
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
            symbol = self.reformat_symbol(symbol)
            params = {'symbol': symbol}
            if orderId:
                params['orderId'] = str(orderId)
            elif clientOid:
                params['clientOrderId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.ORDER_DETAIL,
                        self._cache_key(),
                        self._user_key(orderId or clientOid),
                        response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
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
            params = {}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                if delay > 0:
                    self.redis_cache.save_data(
                        self.redis_cache.OPEN_ORDER,
                        self._cache_key(),
                        self._user_key(symbol or ''),
                        response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, start_time=None, end_time=None,
                           limit=100, delay=-1):
        """Order history. ``limit`` is WEEX's page size."""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        try:
            params = {'limit': int(limit)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            if start_time:
                params['startTime'] = self._to_ms(start_time)
            if end_time:
                params['endTime'] = self._to_ms(end_time)
            response = self.session_auth.get_all_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_my_trades(self, symbol=None, start_time=None, end_time=None,
                      limit=100, delay=-1):
        """Trade history (fills)."""
        try:
            params = {'limit': int(limit)}
            if symbol:
                params['symbol'] = self.reformat_symbol(symbol)
            if start_time:
                params['startTime'] = self._to_ms(start_time)
            if end_time:
                params['endTime'] = self._to_ms(end_time)
            response = self.session_auth.get_my_trades(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Cancellation ─────────────────────────────────────────────────────

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderId is not None:
                params['orderId'] = str(orderId)
            elif clientOid is not None:
                params['clientOrderId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Batch cancel. Either ``orderId`` or ``clientOid`` list."""
        try:
            params = {'symbol': self.reformat_symbol(symbol)}
            if orderId:
                params['orderIds'] = ','.join(str(i) for i in orderId)
            elif clientOid:
                params['clientOrderIds'] = ','.join(str(i) for i in clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_orders(params)
            if self.is_success(response):
                return response
            raise Exception(response)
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
            place_order = self.place_order(symbol, qty, bid_price, "BUY",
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
            place_order = self.place_order(symbol, qty, ask_price, "SELL",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision,
                                ask_price=0, client_oid=None, skip_text_id=None):
        place_order = self.error_message
        re_symbol = self.reformat_symbol(symbol)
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
            count_same_price = 0
            for order in all_orders:
                if order.get('symbol') not in [symbol, re_symbol]:
                    continue
                if order.get('side', '').lower() != 'sell':
                    continue
                if skip_text_id is not None:
                    text = order.get('clientOrderId', '') or order.get('text', '')
                    if skip_text_id in str(text):
                        continue
                if float(order.get('price', 0)) == float(ask_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision,
                               bid_price=0, client_oid=None, skip_text_id=None):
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
            count_same_price = 0
            for order in all_orders:
                if order.get('symbol') not in [symbol, re_symbol]:
                    continue
                if order.get('side', '').lower() != 'buy':
                    continue
                if skip_text_id is not None:
                    text = order.get('clientOrderId', '') or order.get('text', '')
                    if skip_text_id in str(text):
                        continue
                if float(order.get('price', 0)) == float(bid_price):
                    count_same_price += 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY",
                                           clientOid=client_oid)
            sleep(1)
        return place_order

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0,
                           skip_text_id=None, all_orders=None):
        """Cancel open orders on one side.

        Filters orders by symbol + side, drops the first matching order at
        ``skip_price`` (used to keep one ref-price pin around), skips orders
        whose ``clientOrderId``/``text`` contains ``skip_text_id`` (when set),
        and cancels the rest. Batches are sized at 5 to match WEEX's cancel
        endpoint quota.
        """
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_id = []
        count_same_price = 0

        for order in all_orders:
            if order.get('symbol') not in [symbol, re_symbol]:
                continue
            if order.get('side', '').lower() != side.lower():
                continue
            if skip_text_id is not None:
                text = order.get('clientOrderId', '') or order.get('text', '')
                if skip_text_id in str(text):
                    continue
            price = float(order.get('price', 0))
            if price == skip_price and count_same_price == 0:
                count_same_price += 1
                continue
            order_id = order.get('orderId') or order.get('id') or order.get('uuid')
            if order_id:
                orders_id.append(str(order_id))

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                sleep(1)
        return self.skip_message

    # ── Position polling ──────────────────────────────────────────────

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                data = order.get('data') if isinstance(order, dict) else order
                if isinstance(data, list) and data:
                    state = str(data[0].get('status', '')).upper()
                elif isinstance(data, dict):
                    state = str(data.get('status', '')).upper()
                else:
                    state = ''
                if state in ('CANCELED', 'CANCELLED', 'FILLED', 'EXPIRED', 'REJECTED'):
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)


if __name__ == "__main__":
    import env
