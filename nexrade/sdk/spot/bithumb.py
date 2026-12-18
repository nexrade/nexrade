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
from nexrade.api.bithumb import BithumbSpotApiV2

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

        # Initialize API clients — the v2 (JWT) surface for both public and
        # authenticated traffic; the legacy v1 envelope is no longer used.
        self.session_unauth = BithumbSpotApiV2(None, None, self.timeout, scraping=self.scraping, testnet=self.testnet)
        self.session_auth = BithumbSpotApiV2(self.api_key, self.secret, self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def reformat_symbol(self, symbol: str) -> str:
        """Convert unified ``BTCKRW`` to the v2 market code ``KRW-BTC``.

        Bithumb's v2 API addresses markets as ``QUOTE-BASE`` (``KRW-BTC``,
        ``BTC-ETH``, ``USDT-BTC``). The unified format used elsewhere in
        nexrade is ``BASEQUOTE`` with no separator, so the trailing quote
        currency is detected and moved to the front.

        Tested quotes are tried longest-first (``USDT`` before ``USD``) so a
        ``BTCUSDT`` symbol is recognised as a USDT pair, not a USD pair.
        Anything that doesn't match a known quote is returned unchanged.

        Args:
            symbol: unified-format symbol (``BTCKRW``, ``ETHUSDT``,
                ``ETHBTC``, …) or already-wire (``KRW-BTC``).

        Returns:
            The v2 market code, or ``symbol`` unchanged if no recognised
            quote suffix was found.
        """
        if not symbol:
            return symbol
        # Longest first so ``USDT`` is matched before ``USD``.
        for quote in ('USDT', 'USDC', 'KRW', 'BTC', 'ETH', 'USD'):
            if symbol.endswith(quote) and len(symbol) > len(quote):
                return f"{quote}-{symbol[:-len(quote)]}"
        return symbol

    def _market(self, symbol: str) -> str:
        """v2 market code from a unified symbol (tolerates the wire form)."""
        if '-' in symbol:
            return symbol
        return self.reformat_symbol(symbol)

    def is_success(self, json: Dict) -> bool:
        """Check if API response indicates success.

        The v2 API returns the payload directly (an object, a list, or a
        ``data``/``has_next``/``next_key`` page object) and signals failure
        with an ``error`` object: ``{"error": {"name": ..., "message": ...}}``.
        There is no success status code any more — the absence of ``error``
        plus a recognisable payload shape is the signal.
        """
        if json is None:
            return False
        if isinstance(json, dict) and 'error' in json:
            return False
        if isinstance(json, dict):
            # Success shapes the v2 API returns: a paged result (data /
            # has_next), an order object (order_id / uuid / created_at), a
            # market limits object (market + bid/ask limits), an account
            # row, or a plain market object (market). Each endpoint returns
            # one of these bare objects or a list of them.
            return any(k in json for k in (
                'data', 'order_id', 'uuid', 'created_at', 'market',
                'currency', 'bid_fee', 'ask_fee',
            ))
        if isinstance(json, list):
            return len(json) > 0
        return False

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
            params = {'markets': self._market(symbol)}
            response = self.session_unauth.get_orderbook(params)
            
            if not self.is_success(response):
                raise Exception(response)
                
            # v2 returns a list with one orderbook per requested market.
            book = response[0] if isinstance(response, list) else response
            units = book.get('orderbook_units') or []
            if not units:
                return 0, 0
            bid = float(units[0]['bid_price'])
            ask = float(units[0]['ask_price'])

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
        """Get historical (finished) orders via ``GET /v2/orders/history``.

        The endpoint takes ``start_time``/``end_time`` in Unix ms and
        returns ``{data: [...], has_next, next_key}``. The window is capped
        at 7 days per request — callers needing more page through with
        ``next_key`` themselves or split the range.

        Returns the list of order rows (v2 field names: ``order_id``,
        ``market``, ``side``, ``order_type``, ``state``, ``price``,
        ``volume``, ``created_at``, ...).
        """
        try:
            params = {
                'market': self._market(symbol),
                'states[]': 'done',
                'states[]': 'cancel',
                'start_time': str(self._to_ms(start_time) or ''),
                'end_time': str(self._to_ms(end_time) or ''),
                'limit': str(limit),
                'order_by': 'desc',
            }
            params = {k: v for k, v in params.items() if v != ''}
            response = self.session_auth.get_history_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            rows = response.get('data', []) if isinstance(response, dict) else []
            return rows[:limit]

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def batch_place_orders(self, symbol: str, order_list: list, batch_mode: str = 'single') -> Dict:
        """Place multiple orders on one market via ``POST /v2/orders/batch``
        (max 30 orders per request)."""
        try:
            market = self._market(symbol)
            prepared_orders = []

            for order in order_list:
                item = {
                    "market": market,
                    "side": "bid" if order['side'].lower() == "buy" else "ask",
                    "order_type": order.get('order_type', 'limit'),
                    "volume": str(order['quantity']),
                }
                if str(order.get('price') or '0') != '0':
                    item["price"] = str(order['price'])
                if order.get('client_oid'):
                    item["client_order_id"] = order['client_oid']
                prepared_orders.append(item)

            response = self.session_auth.batch_orders({"batch_orders": prepared_orders})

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

    def open_sell_skip_existing(self, symbol: str, qty: float, price_precision: int, ask_price: float = 0, client_oid: str = None, skip_text_id: str = None) -> Dict:
        """Place sell order skipping if similar order exists"""
        place_order = self.error_message

        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if float(ask_price) == 0:
                self.sleep_custom(1)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                self.sleep_custom(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if float(order.get('price') or 0) == float(ask_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "sell", 0, skip_text_id or "LOCKTR", all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "sell", client_oid=client_oid)
            self.sleep_custom(1)

        return place_order

    def open_buy_skip_existing(self, symbol: str, qty: float, price_precision: int, bid_price: float = 0, client_oid: str = None, skip_text_id: str = None) -> Dict:
        """Place buy order skipping if similar order exists"""
        place_order = self.error_message

        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                self.sleep_custom(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)

            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                self.sleep_custom(0.5)
                continue

            count_same_price = 0
            for order in all_orders:
                if float(order.get('price') or 0) == float(bid_price):
                    count_same_price += 1

            if count_same_price == 1:
                return self.skip_message

            self.cancel_side_orders(symbol, "buy", 0, skip_text_id or "LOCKTR", all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "buy", client_oid=client_oid)
            self.sleep_custom(1)

        return place_order

    def cancel_side_orders(self, symbol: str, side: str = "buy", skip_price: float = 0,
                           skip_text_id: str = "LOCKTR", all_orders: Dict = None) -> None:
        """Cancel all orders for a side. ``all_orders=None`` means "fetch the
        open-order list", matching the other spot SDKs."""
        if all_orders is None:
            all_orders = self.get_open_orders(symbol)

        if not self.is_success(all_orders):
            self.sleep_custom(0.5)
            return self.skip_message

        market = self._market(symbol)
        orders_id = []
        count_same_price = 0
        for order in all_orders:
            if order.get('market') != market:
                continue

            # v2 rows carry side as 'bid'/'ask'
            order_side = "buy" if order.get('side') == 'bid' else "sell"
            if order_side.lower() == side.lower():
                client_order_id = order.get('client_order_id')
                if client_order_id:
                    base = symbol.replace("$", "")
                    if base and base not in str(client_order_id):
                        continue
                    if skip_text_id and skip_text_id in str(client_order_id):
                        continue

            if float(order.get('price') or 0) == skip_price and count_same_price == 0:
                count_same_price += 1
                continue

            if order_side.upper() == side.upper():
                orders_id.append(order['order_id'])

        if orders_id:
            cancel_status = self.error_message
            while cancel_status == self.error_message:
                cancel_status = self.cancel_orders(symbol, orders_id[:5])
                self.sleep_custom(1)

    def total_assets(self, skip_token: list = []) -> Tuple[float, float, Dict]:
        """Get total assets value (in KRW) from the v2 account rows."""
        total = 0.0
        krw = 0.0
        assets = {}

        balances = self.get_account_wallet()
        rows = balances if isinstance(balances, list) else []
        if not rows:
            return total, krw, assets

        # Current prices from the cached ticker board.
        prices = {}
        tickers = self.get_tickers_normalize(delay=-1)
        for row in tickers:
            sym = row.get('symbol', '')
            prices[sym] = float(row.get('lastPrice') or 0)

        for row in rows:
            if not isinstance(row, dict):
                continue
            currency = (row.get('currency') or '').upper()
            if currency in skip_token:
                continue
            available = float(row.get('balance') or 0)
            locked = float(row.get('locked') or 0)
            amount = available + locked
            if amount <= 0:
                continue

            if currency == 'KRW':
                total += amount
                krw = available
            else:
                price = prices.get(f"{currency}KRW", 0)
                value = price * amount
                assets[currency] = value
                total += value

        return total, krw, assets

    # Bithumb's candle routes: /minutes/<n> (1,3,5,15,30,60,120,240) and
    # /days, /weeks, /months with NO size suffix (live-verified: the
    # suffixed day/week/month forms 404, and there is no /hours route, so
    # every intraday unit is expressed in minutes).
    _CANDLE_SIZE = {'1m': ('minutes', '1'), '3m': ('minutes', '3'), '5m': ('minutes', '5'),
                    '15m': ('minutes', '15'), '30m': ('minutes', '30'), '1h': ('minutes', '60'),
                    '2h': ('minutes', '120'), '4h': ('minutes', '240'), '6h': ('minutes', '240'),
                    '8h': ('minutes', '240'), '12h': ('minutes', '240'),
                    '1d': ('days', ''), '3d': ('days', ''), '1w': ('weeks', ''), '1M': ('months', '')}

    def get_klines(self, symbol: str, timeframe: str, start_time: int, end_time: int, limit: int = 200) -> list:
        """Real OHLCV candles via ``GET /v1/candles/<unit>/<n>``.

        Replaces the legacy trade-bucketing workaround — Bithumb's v2 public
        API serves candle data directly. The unified 8-field candle shape
        (ts/open/high/low/close/volume/quote_volume/count) is built here.
        """
        return self.get_kline_normalize(symbol, timeframe, start_time, end_time, limit)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            unit, size = self._CANDLE_SIZE[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            # ``count`` is required by the docs; ``to`` is an optional
            # ISO-8601 cursor (newest candle to end at), NOT a millisecond
            # timestamp — sending ``to=1`` is rejected with a 400.
            params = {'market': self._market(symbol), 'count': str(max(1, min(int(limit or 200), 200)))}
            if end_ms:
                params['to'] = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
            candle_path = f'{unit}/{size}' if size else unit
            response = self.session_unauth.get_candles(candle_path, params)
            if not self.is_success(response):
                return self.error_message

            # v2 candle rows are newest-first {candle_date_time_utc, opening_price,
            # high_price, low_price, trade_price, candle_acc_trade_volume, ...}
            rows = response if isinstance(response, list) else []
            normalized = []
            for c in rows:
                if not isinstance(c, dict):
                    continue
                try:
                    ts_raw = c.get('candle_date_time_utc') or c.get('candle_date_time_kst')
                    ts = int(datetime.strptime(ts_raw, '%Y-%m-%dT%H:%M:%S').replace(
                        tzinfo=timezone.utc).timestamp() * 1000)
                except (ValueError, TypeError):
                    continue
                if start_ms and ts < start_ms:
                    continue
                if end_ms and ts > end_ms:
                    continue
                normalized.append([
                    ts,
                    float(c.get('opening_price') or 0),
                    float(c.get('high_price') or 0),
                    float(c.get('low_price') or 0),
                    float(c.get('trade_price') or 0),
                    float(c.get('candle_acc_trade_volume') or 0),
                    float(c.get('candle_acc_trade_price') or 0),
                    0,
                ])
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
            # v2 market list: [{market: 'KRW-BTC', korean_name, ...}, ...]
            response = self.session_unauth.get_markets({'isDetails': 'true'})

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
            
    def get_precision(self, symbol=None, delay: int = 999) -> Dict:
        """Get per-market order limits via ``GET /v1/orders/chance``.

        Bithumb publishes no price/quantity precision in the public market
        list — the per-market limits live only on the authenticated
        order-chance endpoint: ``market.bid.price_unit`` (price step),
        ``market.bid.min_total`` / ``market.ask.min_total`` (minimum order
        value) and ``market.max_total`` (maximum). Price and quantity
        decimals are the venue-wide ``4`` Bithumb documents.

        ``symbol`` may be a single unified symbol (``BTCKRW``); when omitted,
        every KRW market from the market list is queried (one request per
        market — pass ``create_symbol_details=False`` and a symbol to avoid
        the fan-out).
        """
        def _f(value, default=0.0):
            try:
                return float(value)
            except (TypeError, ValueError):
                return default

        def _row(market_info):
            bid = market_info.get('bid') or {}
            ask = market_info.get('ask') or {}
            return {
                'mintradeAmount': _f(market_info.get('bid', {}).get('min_total')),
                'mintradingQty': 0.0,
                'minStepQty': 0.0,
                'minStepPrice': _f(bid.get('price_unit')),
                'qtyPrecision': 4,
                'pricePrecision': common.decimals_from_step(_f(bid.get('price_unit')) or 0.0),
            }

        config = {}
        try:
            if symbol:
                markets = [self._market(symbol)]
            else:
                details = self.get_symbol_details(delay)
                markets = [m.get('market') for m in (details if isinstance(details, list) else [])
                           if isinstance(m, dict) and m.get('market', '').startswith('KRW-')]
            for market in markets:
                response = self.session_auth.get_order_chance({'market': market})
                if not self.is_success(response):
                    continue
                quote, _, base = market.partition('-')
                config[f"{base}{quote}"] = _row(response.get('market') or {})
        except Exception as e:
            return self.log_error(e)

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
            # v2 ticker REQUIRES ``markets`` (repeated key; the v1 ``ALL``
            # shorthand is gone). One request covers the whole KRW board.
            details = self.get_symbol_details(0)
            markets = [m.get('market') for m in (details if isinstance(details, list) else [])
                       if isinstance(m, dict) and str(m.get('market', '')).startswith('KRW-')]
            if not markets:
                markets = ['KRW-BTC']
            # ``markets`` is a single COMMA-joined value (the repeated-key
            # form answers with one row; live-verified) and the venue caps
            # a request at 200 markets, so the ~490-market KRW board is
            # fetched in chunks of 200 and the rows concatenated.
            response = []
            for i in range(0, len(markets), 200):
                chunk = ','.join(markets[i:i + 200])
                part = self.session_unauth.get_ticker({'markets': chunk})
                if not self.is_success(part):
                    raise Exception(part)
                response.extend(part if isinstance(part, list) else [])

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

        v2 ``/v1/ticker`` returns a list of rows shaped like Upbit's:
        ``{market: 'KRW-BTC', trade_price, opening_price, high_price,
        low_price, acc_trade_price_24h, acc_trade_volume_24h,
        signed_change_rate, ...}``.

        Returns:
            list[dict]: one dict per market, in the unified schema
                (``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``).
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            rows = raw if isinstance(raw, list) else (raw.get('data') or [] if isinstance(raw, dict) else [])
            normalized = []
            for row in rows:
                if not isinstance(row, dict) or not row.get('market'):
                    continue
                payload = dict(row)
                quote, _, base = row['market'].partition('-')
                payload['symbol'] = f"{base}{quote}"
                rec = self.normalize_ticker_record(
                    payload,
                    symbol_keys=('symbol',),
                    last_keys=('trade_price', 'trade_price_24h', 'lastPrice', 'last'),
                    open_keys=('opening_price', 'openPrice', 'open'),
                    high_keys=('high_price', 'highPrice', 'high'),
                    low_keys=('low_price', 'lowPrice', 'low'),
                    vol_keys=('acc_trade_volume_24h', 'volume'),
                    quote_vol_keys=('acc_trade_price_24h', 'quoteVolume'),
                    change_pct_keys=('signed_change_rate', 'change_rate'),
                    change_keys=('signed_change_price', 'change_price'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_account_wallet(self, delay: int = 0) -> Dict:
        """Get account wallet information (``GET /v1/accounts``).

        The response is a list of ``{currency, balance, locked,
        avg_buy_price, unit_currency}`` rows — one per asset.
        """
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
            response = self.session_auth.get_accounts()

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
        """Cancel a single order via ``DELETE /v2/order`` — by ``order_id``
        or, when omitted, by ``client_order_id``. The market is not part of
        this endpoint's parameters."""
        try:
            if order_id:
                params = {'order_id': order_id}
            elif client_oid:
                params = {'client_order_id': client_oid}
            else:
                raise Exception("No order ID provided")

            response = self.session_auth.cancel_order(params)

            if self.is_success(response):
                return response

            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def cancel_orders(self, symbol: str, order_ids: list = None, client_oids: list = None) -> Dict:
        """Cancel multiple orders.

        Accepts either ``order_ids`` (exchange-assigned) or ``client_oids``
        (our ``client_order_id``), or both. The v2 API has one cancel
        endpoint per order (``DELETE /v2/order`` takes a single id), so each
        cancel is sent as a separate request.
        """
        try:
            order_ids = list(order_ids or [])
            client_oids = list(client_oids or [])

            if not order_ids and not client_oids:
                raise Exception("No order IDs provided")

            results = []
            for order_id in order_ids:
                response = self.session_auth.cancel_order({'order_id': order_id})
                if self.is_success(response):
                    results.append(response)
                else:
                    raise Exception(response)

            for client_oid in client_oids:
                response = self.session_auth.cancel_order({'client_order_id': client_oid})
                if self.is_success(response):
                    results.append(response)
                else:
                    raise Exception(response)

            return results

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_order(self, symbol: str, order_id: str = None, client_oid: str = None, delay: int = 0) -> Dict:
        """Get information about an order (``GET /v2/order``)."""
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
            params = {}
            if order_id:
                params['order_id'] = order_id
            elif client_oid:
                params['client_order_id'] = client_oid
            else:
                raise Exception("No order ID provided")

            response = self.session_auth.get_order(params)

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
        """Get list of open orders (``GET /v2/orders/pending``).

        The pending endpoint already returns only live orders (``wait`` /
        ``watch``), so no state filtering is needed — every row is open.
        """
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
            params = {'state': 'wait', 'limit': '1000', 'order_by': 'desc'}
            if symbol:
                params['market'] = self._market(symbol)

            response = self.session_auth.get_pending_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            rows = response.get('data', []) if isinstance(response, dict) else []

            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                rows,
                30
            )
            return rows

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
            params = {'markets': self._market(symbol)}
            response = self.session_unauth.get_orderbook(params)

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
            params = {'markets': self._market(symbol)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            book = response[0] if isinstance(response, list) else response
            raw = book.get('orderbook_units', [])[:limit]

            bids = sorted([[float(e['bid_price']), float(e['bid_size'])] for e in raw],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e['ask_price']), float(e['ask_size'])] for e in raw],
                          key=lambda x: x[0])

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
                   order_type: str = 'limit', client_oid: str = None) -> Dict:
        """Place a new order via ``POST /v2/orders``.

        The v2 API supports ``client_order_id`` (letters, digits, ``-``,
        ``_``; 1-36 chars) — unlike v1's ``/trade/place``. ``side`` maps to
        the API's ``bid`` / ``ask``.
        """
        try:
            params = {
                "market": self._market(symbol),
                "side": "bid" if side.lower() == "buy" else "ask",
                "order_type": order_type,
                "volume": str(size),
            }
            if str(price or '0') != '0':
                params["price"] = str(price)
            if client_oid:
                params["client_order_id"] = client_oid[:36]

            response = self.session_auth.create_order(params)

            if self.is_success(response):
                return response

            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.log_error(e)

    def get_balance(self, token: str, delay: int = 0) -> Tuple[float, float]:
        """Get balance for a token: ``(total, available)``.

        ``total`` is ``balance + locked`` from the v1 ``/v1/accounts``
        row; ``available`` is the row's ``balance`` (free to trade).
        """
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
            response = self.session_auth.get_accounts()

            if not self.is_success(response):
                raise Exception(response)

            for row in response if isinstance(response, list) else []:
                if not isinstance(row, dict):
                    continue
                if row.get('currency', '').upper() == token.upper():
                    available = float(row.get('balance') or 0)
                    locked = float(row.get('locked') or 0)
                    result = (available + locked, available)
                    self.redis_cache.save_data(
                        self.redis_cache.BALANCE,
                        self._cache_key(),
                        self._user_key(token),
                        result,
                        9999
                    )
                    return result

            return 0, 0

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
        """Get the user's trade history (``GET /v2/orders/history``).

        v2 exposes order history rather than a fills feed; finished orders
        (``done`` / ``cancel``) are the closest surface the private API
        serves for completed activity.
        """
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
            params = {
                'market': self._market(symbol),
                'states[]': 'done',
                'states[]': 'cancel',
                'limit': str(limit),
                'order_by': 'desc',
            }
            response = self.session_auth.get_history_orders(params)

            if not self.is_success(response):
                raise Exception(response)

            rows = response.get('data', []) if isinstance(response, dict) else []

            self.redis_cache.save_data(
                self.redis_cache.MY_TRADES,
                self._cache_key(),
                self._user_key(symbol),
                rows,
                30
            )
            return rows

        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol: str, limit: int = 100, delay: int = 0) -> Dict:
        """Get list of recent public trades (``GET /v1/trades/ticks``)."""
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
            params = {'market': self._market(symbol), 'count': str(min(limit, 200))}
            response = self.session_unauth.get_trades(params)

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
                    # v2 trade rows: {market, trade_price, trade_volume,
                    # trade_date (iso8601, ms), side: bid|ask, ...}
                    price = float(trade.get('trade_price', trade.get('cont_price', 0)))
                    quantity = float(trade.get('trade_volume', trade.get('units_traded', 0)))

                    raw_ts = trade.get('trade_date', trade.get('timestamp', 0))
                    timestamp = 0
                    if isinstance(raw_ts, (int, float)) or str(raw_ts).isdigit():
                        timestamp = int(raw_ts)
                        if 0 < timestamp < 10**12:
                            timestamp = timestamp * 1000
                    elif isinstance(raw_ts, str):
                        try:
                            timestamp = int(datetime.strptime(
                                raw_ts, '%Y-%m-%dT%H:%M:%S.%f%z').timestamp() * 1000)
                        except (ValueError, TypeError):
                            timestamp = 0

                    # side: 'bid' = buy (taker bought), 'ask' = sell
                    is_buyer_maker = (str(trade.get('side', '')).lower() == 'ask')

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
    spot_client = BithumbSpotSdk({'debug': True})
    tickers = spot_client.get_tickers()
    print(tickers)

