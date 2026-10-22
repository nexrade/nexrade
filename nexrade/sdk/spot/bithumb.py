import inspect
import re
import sys
import time
from pathlib import Path

from nexrade.utils import common
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Tuple
import requests
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.bithumb import BithumbSpotApi

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '3d': '3d', '1w': '1w', '1M': '1M',
}

EXCHANGE = "bithumb"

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
        # (none extracted — fill in manually)
            # derived labels (skip on match):
        '400': (INVALID_ORDER, TRADE_ERROR),
        'Bad Request(Bad Method)': (INVALID_ORDER, TRADE_ERROR),
        'Bad Request(SSL)': (INVALID_ORDER, TRADE_ERROR),
        'Bad Request.(Auth Data)': (AUTHENTICATION, GENERAL_ERROR),
        'Invalid Apikey': (AUTHENTICATION, GENERAL_ERROR),
        'Invalid Parameter': (INVALID_ORDER, TRADE_ERROR),
        'Method Not Allowed.(Access IP)': (PERMISSION_DENIED, GENERAL_ERROR),
        'Method Not Allowed.(Access)': (PERMISSION_DENIED, GENERAL_ERROR),
        'Missing request parameter error. Check the required parameters!': (INVALID_ORDER, TRADE_ERROR),
        'Not Member': (AUTHENTICATION, GENERAL_ERROR),
},
}

class BithumbSpotSdk(Base):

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

        # Cache delays for different endpoints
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
            'get_order': 30,
            'get_history_orders': 100,
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = 'bithumb'
        self.redis_index = config.get('redis_index', 0)
        self.redis_cache = resolve_cache(config)
        # Per-instance cache populated by get_precision(); reserved as a
        # project-wide convention even if no caller in this SDK currently
        # reads it back.
        self.qtyPrecisions = {}

        # Initialize API clients
        self.session_unauth = BithumbSpotApi(None, None, self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = BithumbSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def reformat_symbol(self, symbol: str) -> str:
        """Convert unified BTCKRW → wire ``BTC_KRW``.

        Bithumb's wire format is ``BASE_QUOTE`` (e.g. ``BTC_KRW``,
        ``ETH_BTC``). The unified format used elsewhere in nexrade is
        ``BASEQUOTE`` with no separator. We must detect the trailing
        quote currency and insert the underscore.

        Tested quotes are tried longest-first (``USDT`` before ``USD``)
        so a ``BTCUSDT`` symbol is recognised as a USDT pair, not a USD
        pair. Anything that doesn't match a known quote is returned
        unchanged — the SDK's call sites still strip ``KRW`` themselves
        for the legacy default path.

        Args:
            symbol: unified-format symbol (``BTCKRW``, ``ETHUSDT``,
                ``ETHBTC``, …) or already-wire (``BTC_KRW``).

        Returns:
            The wire-format symbol, or ``symbol`` unchanged if no
            recognised quote suffix was found.
        """
        if not symbol:
            return symbol
        # Longest first so ``USDT`` is matched before ``USD``.
        for quote in ('USDT', 'USDC', 'KRW', 'BTC', 'ETH', 'USD'):
            if symbol.endswith(quote) and len(symbol) > len(quote):
                return f"{symbol[:-len(quote)]}_{quote}"
        return symbol

    def is_success(self, json: Dict) -> bool:
        """Check if API response indicates success.

        Bithumb envelopes look like ``{"status": "0000", "data": ...}`` for
        success and ``{"status": "5300", "message": "...", "data": ...}``
        for errors. The ``status`` code is the only reliable signal — the
        ``data`` field is present on both success and failure envelopes,
        so falling back to ``'data' in json`` would silently treat errors
        (e.g. invalid parameters, insufficient balance) as success.
        """
        return isinstance(json, dict) and json.get('status') == '0000'

    def get_bid_ask(self, symbol: str, delay: int = 0) -> Tuple[float, float]:
        """Get best bid/ask prices for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '' or float(bid) >= float(ask):
                        return 0, 0
                    return bid, ask

        try:
            order_currency, _ = symbol.replace('KRW', ''), 'KRW'
            response = self.session_unauth.get_orderbook(order_currency)
            
            if not self.is_success(response):
                raise Exception(response)
                
            orderbook = response['data']
            if not orderbook['bids'] or not orderbook['asks']:
                return 0, 0
                
            bid = float(orderbook['bids'][0]['price'])
            ask = float(orderbook['asks'][0]['price'])
            
            if bid >= ask:
                return 0, 0

            # Save to cache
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
        

    def get_history_orders(self, symbol: str, start_time: int, end_time: int, limit: int = 100) -> Dict:
        """Get historical orders.

        Bithumb's per-order ``order_date`` field is sometimes a Unix-ms
        integer, sometimes a ``YYYY-MM-DD HH:MM:SS`` string in KST.
        The previous implementation did ``int(order.get('order_date', 0))``
        which raised ``ValueError`` on string dates and silently dropped
        the whole row. We now coerce both shapes to ms; rows we can't
        parse are dropped without taking down the call.
        """
        def _to_ms(value):
            if value is None or value == 0:
                return 0
            if isinstance(value, (int, float)):
                v = int(value)
                # Bithumb's int dates are ms (13 digits); seconds are 10.
                return v if v >= 10**12 else v * 1000
            if isinstance(value, str):
                # Try int parse first (e.g. "1700000000000" as a string).
                try:
                    v = int(value)
                    return v if v >= 10**12 else v * 1000
                except (ValueError, TypeError):
                    pass
                # Fall back to KST datetime string.
                try:
                    kst = datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
                    ts_utc = kst - timedelta(hours=9)
                    return int(ts_utc.replace(tzinfo=timezone.utc).timestamp() * 1000)
                except (ValueError, TypeError):
                    return 0
            return 0

        try:
            order_currency = symbol.replace('KRW', '')
            params = {
                'order_currency': order_currency,
                'payment_currency': 'KRW',
                'type': 'completed'  # Get completed orders
            }
            response = self.session_auth.get_order_detail(params)

            if not self.is_success(response):
                raise Exception(response)

            # Filter orders within the time range. Rows with a missing
            # or unparseable date resolve to 0 ms; the caller's
            # start_time / end_time window then narrows from there.
            orders = [
                order for order in response['data']
                if start_time <= _to_ms(order.get('order_date')) <= end_time
            ]
            return orders[:limit]

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol: str, order_list: list, batch_mode: str = 'single') -> Dict:
        """Place multiple orders"""
        try:
            order_currency = symbol.replace('KRW', '')
            prepared_orders = []
            
            for order in order_list:
                params = {
                    "order_currency": order_currency,
                    "payment_currency": "KRW",
                    "units": str(order['quantity']),
                    "price": str(order['price']),
                    "type": "bid" if order['side'].lower() == "buy" else "ask"
                }
                prepared_orders.append(params)
                
            response = self.session_auth.batch_orders({"orders": prepared_orders})
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def create_client_oid(self,symbol,is_custom=False,name_strategy="LOCKTR"):
        '''IMPORTANT classify strategy by name_strategy'''
        '''w == true => oid = lock'''
        '''w == false => oid = symbol'''
        random_suffix = str(common.random_digits(10))
        # if is_custom:
        #     return f"{name_strategy}{random_suffix}"  
        # _cleaned_symbols = symbol.replace("$", "")
        # return f"{_cleaned_symbols}{random_suffix}"
        if is_custom:
            # Ensure name_strategy only contains valid characters
            cleaned_strategy = re.sub(r'[^0-9a-zA-Z_-]', '', name_strategy)
            return f"{cleaned_strategy}{random_suffix}"[:32]  # Max 32 chars
        
        # Remove all invalid characters from symbol (not just $)
        cleaned_symbol = re.sub(r'[^0-9a-zA-Z_-]', '', symbol)
        return f"{cleaned_symbol}{random_suffix}"[:32]  # Max 32 chars
    
    def open_buy(self, symbol: str, qty: float, price_precision: int, bid_price: float = 0) -> Dict:
        """Place buy order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                self.sleep_custom(0.5)
                continue

            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            self.sleep_custom(1)
            
        return place_order

    def open_sell(self, symbol: str, qty: float, price_precision: int, ask_price: float = 0) -> Dict:
        """Place sell order"""
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                self.sleep_custom(0.5)
                continue

            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            self.sleep_custom(1)
            
        return place_order

    def open_sell_skip_existing(self, symbol: str, qty: float, price_precision: int, ask_price: float = 0, orders_id: list = []) -> Dict:
        """Place sell order skipping if similar order exists"""
        place_order = self.error_message
        
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                self.sleep_custom(1)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                self.sleep_custom(0.5)
                continue
                
            count_same_price = 0
            for order in all_orders:
                if order['order_currency'] != symbol.replace('KRW', ''):
                    continue
                if float(order['price']) == float(ask_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "sell", orders_id, 0, "LOCKTR", all_orders)

            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            self.sleep_custom(1)
            
        return place_order

    def open_buy_skip_existing(self, symbol: str, qty: float, price_precision: int, bid_price: float = 0, orders_id: list = []) -> Dict:
        """Place buy order skipping if similar order exists"""
        place_order = self.error_message
        
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                self.sleep_custom(0.5)
                continue
                
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                self.sleep_custom(0.5)
                continue
                
            count_same_price = 0
            for order in all_orders:
                if order['order_currency'] != symbol.replace('KRW', ''):
                    continue
                if float(order['price']) == float(bid_price):
                    count_same_price += 1
                    
            if count_same_price == 1:
                return self.skip_message
                
            self.cancel_side_orders(symbol, "buy", orders_id, 0, all_orders)

            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            self.sleep_custom(1)
            
        return place_order

    def cancel_side_orders(self, symbol: str, side: str = "buy", orders_id: list = [], skip_price: float = 0, 
                          skip_text_id: str = "LOCKTR", all_orders: Dict = None) -> None:
        """Cancel all orders for a side"""
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)
            
        if not self.is_success(all_orders):
            self.sleep_custom(0.5)
            return self.skip_message
            
        order_currency = symbol.replace('KRW', '')
        if not orders_id:
            count_same_price = 0
            cancel_ids = []
            
            for order in all_orders:
                if order['order_currency'] != order_currency:
                    continue
                    
                order_side = "buy" if order['type'] == "bid" else "sell"
                if order_side.lower() == side.lower():
                    if 'client_order_id' in order:
                        if symbol.replace("$", "") not in str(order['client_order_id']):
                            continue
                        if skip_text_id in str(order['client_order_id']):
                            continue
                            
                if float(order['price']) == skip_price and count_same_price == 0:
                    count_same_price += 1
                    continue
                    
                if order_side.upper() == side.upper():
                    cancel_ids.append(order['order_id'])
                    
            orders_id = cancel_ids
            
        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                self.sleep_custom(1)

    def total_assets(self, skip_token: list = []) -> Tuple[float, float, Dict]:
        """Get total assets value"""
        total = 0
        krw = 0
        assets = {}
        
        # Get balances
        balances = self.get_account_wallet()
        if not self.is_success(balances):
            return total, krw, assets
            
        # Get current prices (route through the cached wrapper — calling
        # ``session_unauth.get_ticker`` directly bypasses Redis and hits
        # Bithumb every time, which rate-limits UI refresh loops).
        prices = {}
        ticker_response = self.get_tickers(delay=-1)
        if self.is_success(ticker_response):
            ticker_data = ticker_response['data']
            for currency, info in ticker_data.items():
                if currency != 'date':
                    prices[currency] = float(info['closing_price'])
        
        # Calculate total assets
        for currency, balance in balances.items():
            if currency.startswith('total_'):
                currency_code = currency.replace('total_', '').upper()
                if currency_code in skip_token:
                    continue
                    
                balance_value = float(balance)
                if currency_code == 'KRW':
                    total += balance_value
                    krw = float(balances.get(f'available_{currency_code.lower()}', 0))
                else:
                    if currency_code in prices:
                        amount = prices[currency_code] * balance_value
                        assets[currency_code] = amount
                        total += amount
                
        return total, krw, assets


    def get_klines(self, symbol: str, timeframe: str, start_time: int, end_time: int, limit: int = 200) -> list:
        """Get candlestick/kline data for a symbol.

        Bithumb's public REST API does not expose a dedicated OHLCV
        endpoint, so we bucket the recent-trades stream into candles here.
        Delegates to :meth:`get_kline_normalize` to keep the bucketing
        logic in a single place. The previous implementation only returned
        an empty list — this restores real data.

        Returns:
            list of ``[ts, open, high, low, close, volume, quoteVolume,
            count]`` candles in ascending timestamp order, or ``[]`` on
            error.
        """
        return self.get_kline_normalize(symbol, timeframe, start_time, end_time, limit)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            order_currency = symbol.replace('KRW', '').replace('/', '').replace('-', '').replace('_', '')
            response = self.session_unauth.get_trades(order_currency)
            if not self.is_success(response):
                return self.error_message

            trades = response.get('data', []) if isinstance(response, dict) else []
            if not isinstance(trades, list) or not trades:
                return []

            tf_map_seconds = {
                '1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800,
                '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '8h': 28800, '12h': 43200,
                '1d': 86400, '3d': 259200, '1w': 604800, '1M': 2592000,
            }
            bucket_seconds = tf_map_seconds.get(timeframe, 60)
            bucket_ms = bucket_seconds * 1000

            buckets = {}
            for tr in trades:
                if not isinstance(tr, dict):
                    continue
                try:
                    ts_raw = tr.get('transaction_date') or tr.get('time') or tr.get('timestamp')
                    if isinstance(ts_raw, str):
                        try:
                            dt = datetime.strptime(ts_raw, '%Y-%m-%d %H:%M:%S')
                            ts_ms = int(dt.timestamp() * 1000)
                        except Exception:
                            ts_ms = int(float(ts_raw))
                            if ts_ms < 10**12:
                                ts_ms *= 1000
                    else:
                        ts_ms = int(ts_raw)
                        if ts_ms < 10**12:
                            ts_ms *= 1000

                    price = float(tr.get('price', 0))
                    qty = float(tr.get('units_traded', tr.get('quantity', 0)))
                except Exception:
                    continue

                bucket = (ts_ms // bucket_ms) * bucket_ms
                if start_ms and bucket < start_ms:
                    continue
                if end_ms and bucket > end_ms:
                    continue

                if bucket not in buckets:
                    buckets[bucket] = {'o': price, 'h': price, 'l': price, 'c': price, 'v': qty, 'qv': price * qty, 'n': 1, 'first_ts': ts_ms, 'last_ts': ts_ms}
                else:
                    b = buckets[bucket]
                    if ts_ms < b['first_ts']:
                        b['first_ts'] = ts_ms
                        b['o'] = price
                    if ts_ms > b['last_ts']:
                        b['last_ts'] = ts_ms
                        b['c'] = price
                    if price > b['h']:
                        b['h'] = price
                    if price < b['l']:
                        b['l'] = price
                    b['v'] += qty
                    b['qv'] += price * qty
                    b['n'] += 1

            normalized = []
            for ts, b in buckets.items():
                normalized.append([ts, b['o'], b['h'], b['l'], b['c'], b['v'], b['qv'], b['n']])
            normalized.sort(key=lambda x: x[0])
            if limit and len(normalized) > limit:
                normalized = normalized[-limit:]
            return normalized
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay: int = 0) -> Dict:
        """Get trading pair details"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            # Get all available symbols from ticker
            response = self.session_unauth.get_ticker('ALL')
            
            if not self.is_success(response):
                raise Exception(response)
                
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
            
    def get_precision(self, symbol_details: Dict = None, delay: int = 999) -> Dict:
        """Get symbol precision details"""
        if symbol_details is None:
            symbol_details = self.get_symbol_details(delay)
            
        config = {}
        if self.is_success(symbol_details):
            for currency, info in symbol_details['data'].items():
                if currency == 'date':
                    continue
                
                # Get price and volume information
                price = float(info.get('closing_price', '0'))
                volume = float(info.get('units_traded', '0'))
                
                # Calculate precisions based on actual values
                price_str = info.get('closing_price', '0')
                volume_str = info.get('units_traded', '0')
                
                # Determine price precision from the closing price string
                price_precision = 0
                if '.' in price_str:
                    price_precision = len(price_str.split('.')[-1])
                
                # Determine quantity precision from the volume string
                qty_precision = 0
                if '.' in volume_str:
                    qty_precision = len(volume_str.split('.')[-1])
                    
                # Default minimum trading quantity based on volume
                min_trading_qty = 0.0001
                if volume > 0:
                    min_trading_qty = min(0.0001, round(volume * 0.00001, qty_precision))
                    
                # Calculate minimum price step based on current price
                min_step_price = 1000  # Default step for KRW
                if price > 1000000:  # For high-priced assets
                    min_step_price = 1000
                elif price > 100000:
                    min_step_price = 100
                elif price > 10000:
                    min_step_price = 10
                elif price > 1000:
                    min_step_price = 1
                
                symbol = f"{currency}KRW"
                config[symbol] = {
                    'mintradeAmount': 1000,  # Minimum trade amount in KRW (fixed by Bithumb)
                    'mixtradingQty': min_trading_qty,  # Minimum trading quantity
                    'minStepQty': min_trading_qty,    # Minimum quantity increment
                    'minStepPrice': min_step_price,   # Minimum price increment
                    'qtyPrecision': qty_precision,    # Quantity decimal places
                    'pricePrecision': price_precision # Price decimal places
                }
        # Side effect: populate the per-instance cache that other SDKs in
        # this repo use as the read-back store for ``get_precision()``.
        # Subsequent calls can read ``self.qtyPrecisions`` without going
        # back to the exchange.
        self.qtyPrecisions = dict(config)
        return config

    def get_tickers(self, delay: int = 0) -> Dict:
        """Get ticker data for all symbols"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_unauth.get_ticker('ALL')

            if not self.is_success(response):
                raise Exception(response)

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

    def get_tickers_normalize(self, delay: int = 0):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bithumb returns ``{"data": {"date": ..., "BTC": {...}, ...}}`` where
        each currency key holds a single ticker record and ``date`` is metadata.
        We re-shape each entry into ``{symbol: ..., lastPrice: closing_price,
        ...}`` before delegating to the shared normalize helper.

        Returns:
            list[dict]: one dict per currency, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            data = raw.get('data', {}) if isinstance(raw, dict) else {}
            normalized = []
            for currency, info in data.items():
                if currency == 'date' or not isinstance(info, dict):
                    continue
                payload = dict(info)
                payload.setdefault('symbol', currency)
                # Bithumb keys several fields with "_price" suffix and
                # Korean-style naming (closing_price, opening_price, ...).
                rec = self.normalize_ticker_record(
                    payload,
                    symbol_keys=('symbol',),
                    last_keys=('closing_price', 'lastPrice', 'last', 'trade_price'),
                    open_keys=('opening_price', 'openPrice', 'open'),
                    high_keys=('max_price', 'highPrice', 'high'),
                    low_keys=('min_price', 'lowPrice', 'low'),
                    vol_keys=('volume_24h', 'acc_trade_volume_24h', 'volume'),
                    quote_vol_keys=('value_24h', 'acc_trade_value_24h', 'quoteVolume'),
                    change_pct_keys=('fluctate_24H', 'signed_change_rate', 'change_rate'),
                    change_keys=('fluctate_24H', 'signed_change_price', 'change_price'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_account_wallet(self, delay: int = 0) -> Dict:
        """Get account wallet information"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(),
                self._user_key('')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_auth.get_balance()
            
            if not self.is_success(response):
                raise Exception(response)
                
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

    def cancel_order(self, symbol: str, order_id: str, client_oid: str = None) -> Dict:
        """Cancel a single order"""
        try:
            order_currency = symbol.replace('KRW', '')
            params = {
                'order_id': order_id,
                'order_currency': order_currency,
                'payment_currency': 'KRW'
            }
            
            response = self.session_auth.cancel_order(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol: str, order_ids: list = None, client_oids: list = None) -> Dict:
        """Cancel multiple orders.

        Accepts either ``order_ids`` (exchange-assigned), ``client_oids``
        (our ``client_order_id``), or both. Each cancel is sent as a
        separate API call because Bithumb's ``/trade/cancel`` endpoint
        takes one order per request — there's no batch cancel endpoint.
        """
        try:
            order_currency = symbol.replace('KRW', '')
            order_ids = list(order_ids or [])
            client_oids = list(client_oids or [])

            if not order_ids and not client_oids:
                raise Exception("No order IDs provided")

            results = []
            for order_id in order_ids:
                params = {
                    'order_id': order_id,
                    'order_currency': order_currency,
                    'payment_currency': 'KRW',
                }
                response = self.session_auth.cancel_order(params)
                if self.is_success(response):
                    results.append(response)
                else:
                    raise Exception(response)

            for client_oid in client_oids:
                params = {
                    'client_order_id': client_oid,
                    'order_currency': order_currency,
                    'payment_currency': 'KRW',
                }
                response = self.session_auth.cancel_order(params)
                if self.is_success(response):
                    results.append(response)
                else:
                    raise Exception(response)

            return results

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol: str, order_id: str = None, client_oid: str = None, delay: int = 0) -> Dict:
        """Get information about an order"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0 and order_id:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            order_currency = symbol.replace('KRW', '')
            params = {
                'order_id': order_id,
                'order_currency': order_currency,
                'payment_currency': 'KRW'
            }
            
            response = self.session_auth.get_order_detail(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id or client_oid),
                response,
                9999
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol: str = None, delay: int = 0) -> Dict:
        """Get list of open orders"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all')
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            params = {}
            if symbol:
                params['order_currency'] = symbol.replace('KRW', '')
                params['payment_currency'] = 'KRW'
                
            response = self.session_auth.get_order_detail(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # Filter for open orders only. Bithumb's per-order `status` field
            # uses ``placed`` (open, no fills), ``pending`` (queued), and
            # ``processing`` (partial fill in flight) for live states; the
            # terminal states are ``cancel`` and ``completed``. Treating the
            # complement of the terminal set as "open" means any new state
            # Bithumb adds is conservatively included rather than silently
            # dropped.
            TERMINAL_STATES = {'cancel', 'completed', 'canceled'}
            open_orders = [order for order in response['data']
                         if order.get('status') not in TERMINAL_STATES]
                
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                open_orders,
                30
            )
            return open_orders
            
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol: str, limit: int = 50, delay: int = 0) -> Dict:
        """Get order book for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            order_currency, _ = symbol.replace('KRW', ''), 'KRW'
            response = self.session_unauth.get_orderbook(order_currency)
            
            if not self.is_success(response):
                raise Exception(response)

            # Save to cache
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
            order_currency = symbol.replace('KRW', '')
            response = self.session_unauth.get_orderbook(order_currency)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {})
            raw_bids = data.get('bids', [])[:limit]
            raw_asks = data.get('asks', [])[:limit]

            bids = sorted([[float(e['price']), float(e['quantity'])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e['price']), float(e['quantity'])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids, "asks": asks}

        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol: str, is_ask: bool = True, delay: int = 0) -> float:
        """Get price for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        # Check cache
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    bid, ask = cache_dict['value']['bid'], cache_dict['value']['ask']
                    if bid == '' or ask == '':
                        return 0
                    if float(bid) >= float(ask):
                        return 0
                    return float(ask) if is_ask else float(bid)

        try:
            bid, ask = self.get_bid_ask(symbol)
            return ask if is_ask else bid

        except Exception as e:
            return self.log_error(e)
       
    def place_order(self, symbol: str, size: str, price: str, side: str, 
                   order_type: str = 'limit', client_oid: str = '') -> Dict:
        """Place a new order"""
        try:
            order_currency = symbol.replace('KRW', '')
            params = {
                "order_currency": order_currency,
                "payment_currency": "KRW",
                "units": str(size),
                "price": str(price),
                "type": "bid" if side.lower() == "buy" else "ask"
            }

            response = self.session_auth.create_order(params)
            
            if self.is_success(response):
                return response
                
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_balance(self, token: str, delay: int = 0) -> Tuple[float, float]:
        """Get balance for specific token"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            response = self.session_auth.get_balance()
            
            if not self.is_success(response):
                raise Exception(response)
                
            balance_data = response['data']
            token_lower = token.lower()
            
            total = float(balance_data.get(f'total_{token_lower}', 0))
            available = float(balance_data.get(f'available_{token_lower}', 0))
            result = (total, available)
            
            self.redis_cache.save_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token),
                result,
                9999
            )
            return result
            
        except Exception as e:
            return self.log_error(e)

    def log(self, message=""):
        """Logging utility function"""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, params=None, *args, **kwargs):
#         """Default error handler for API calls.
#
#         Maps common Bithumb failure modes to sentinel returns so bots in
#         tight retry loops can distinguish "permanent failure, give up"
#         (``skip_message``) from "transient failure, sleep and retry"
#         (``error_message``). Matches are substring scans against the
#         full error string — Bithumb wraps the API envelope in the
#         exception so both the numeric status code (e.g. ``"status": "5600"``)
#         and the human message (Korean by default, sometimes English) end
#         up in ``str(error)``.
#         """
#         if self.is_show_error:
#             mess = f"*ERROR* {func} | {error}"
#             if html_error := self.extract_html_error(error):
#                 mess += f" | html_error={html_error}"
#             if params:
#                 mess += f" | params={params}"
#             self.log(mess)
#
#         err_str = str(error).lower()
#
#         # Hard-fail numeric codes — these mean "no amount of retrying
#         # will fix it" (bad credentials, bad params). Returning
#         # ``error_message`` lets the bot sleep + retry once; if it keeps
#         # happening the operator will see a clear signal in logs.
#         if func in ('place_order', 'cancel_order', 'cancel_orders',
#                     'batch_place_orders', 'create_order', 'get_balance',
#                     'get_account_wallet', 'get_order', 'get_open_orders'):
#             if any(code in err_str for code in (
#                 '"status": "5100"', "invalid api key",          # bad creds
#                 '"status": "5200"', "signature mismatch",       # bad sig
#                 '"status": "5500"', "unauthorized ip",          # IP not whitelisted
#                 '"status": "5600"',                              # service down
#             )):
#                 # fall through to the default sleep+retry below
#                 pass
#
#         # Soft-fail patterns — these mean "this specific call should be
#         # skipped, but the connection/auth is fine; keep trading other pairs".
#         # Korean and English variants are both listed because Bithumb's
#         # server-side messages have been observed in either language.
#         skip_patterns = (
#             "잔액이 부족합니다",      # Insufficient balance
#             "insufficient",            # English fallback (insufficient funds, etc.)
#         )
#         order_not_found_patterns = (
#             "주문이 존재하지 않습니다",    # Order not found
#             "주문을 찾을 수 없습니다",      # Cannot find order
#             "already canceled",
#             "이미 취소된",
#             "이미 체결",                # Already executed (so cancel is moot)
#             "already executed",
#         )
#         below_min_patterns = (
#             "최소 주문",                # Below minimum order amount
#             "below min",
#         )
#
#         if func in ('place_order', 'batch_place_orders'):
#             if any(p in err_str for p in skip_patterns):
#                 return self.skip_message
#             if any(p in err_str for p in below_min_patterns):
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             if any(p in err_str for p in order_not_found_patterns):
#                 return self.skip_message
#
#         # Numeric sentinels for single-value getters.
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#
#         if not self.debug:
#             time.sleep(self.error_waiting)
#         return self.error_message
    def get_my_trades(self, symbol: str, limit: int = 100, delay: int = 0) -> Dict:
        """Get user's trade history"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol)
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            order_currency = symbol.replace('KRW', '')
            params = {
                'order_currency': order_currency,
                'payment_currency': 'KRW'
            }
            response = self.session_auth.get_order_detail(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol),
                response,
                30
            )
            return response
            
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol: str, limit: int = 100, delay: int = 0) -> Dict:
        """Get list of market trades"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                    return cache_dict['value']

        try:
            order_currency = symbol.replace('KRW', '')
            response = self.session_unauth.get_trades(order_currency)

            if not self.is_success(response):
                raise Exception(response)

            self.redis_cache.save_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(),
                symbol,
                response,
                30
            )
            return response

        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Bithumb: Korean exchange format

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            # Bithumb returns either a list directly (public endpoint) or a
            # wrapped response with a `data` key. Use the unified helper
            # to extract the trade list regardless of shape.
            trades = self.unwrap_trades_response(response, candidate_paths=[('data',)])
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    # Handle common field variations
                    price = float(trade.get('price', trade.get('cont_price', 0)))
                    quantity = float(trade.get('units_traded', trade.get('amount', 0)))

                    # Timestamp can be a unix-ms int OR a string like
                    # '2026-06-20 14:31:38' (bithumb's transaction_date in
                    # Asia/Seoul, UTC+9). Convert the string to UTC ms.
                    raw_ts = trade.get('timestamp', trade.get('transaction_date', 0))
                    if isinstance(raw_ts, str):
                        try:
                            # bithumb's transaction_date is in KST (UTC+9)
                            kst = datetime.strptime(raw_ts, '%Y-%m-%d %H:%M:%S')
                            ts_utc = kst - timedelta(hours=9)
                            timestamp = int(ts_utc.replace(tzinfo=timezone.utc).timestamp() * 1000)
                        except (ValueError, TypeError):
                            timestamp = 0
                    else:
                        timestamp = int(raw_ts)
                        if 0 < timestamp < 10000000000:
                            timestamp = timestamp * 1000

                    # Bithumb uses 'type': 'bid' or 'ask'
                    trade_type = str(trade.get('type', '')).lower()
                    is_buyer_maker = (trade_type == 'ask')  # ask = sell

                    normalized.append({
                        'price': price,
                        'quantity': quantity,
                        'timestamp': timestamp,
                        'is_buyer_maker': is_buyer_maker
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
    
    spot_client =BithumbSpotSdk({'debug':True})
    tickers=spot_client.get_tickers()
    print(tickers)
    # orderbook=spot_client.get_orderbook("BTCUSDT","100")

BithumbSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
