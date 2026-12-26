import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import re
import random
import json
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_spot import BaseSpot
from nexrade.api.bitunix import BitunixSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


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
    'timeframes': {},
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
        'does not exist': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'Insufficient balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'rate limit': (RATE_LIMIT_EXCEEDED, TRADE_ERROR),
            # venue-doc labels:
        '20001': (BAD_SYMBOL, GENERAL_ERROR),
        '20002': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        '20003': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '20005': (INVALID_LEVERAGE, TRADE_ERROR),
        '20007': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '20008': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '20011': (PERMISSION_DENIED, GENERAL_ERROR),
        '20012': (NOT_SUPPORTED, GENERAL_ERROR),
        '20013': (PERMISSION_DENIED, GENERAL_ERROR),
        '20014': (AUTHENTICATION, GENERAL_ERROR),
        '20015': (NOT_SUPPORTED, GENERAL_ERROR),
        '30013': (INVALID_SIZE, TRADE_ERROR),
        '30014': (INVALID_PRICE, TRADE_ERROR),
        '30015': (INVALID_PRICE, TRADE_ERROR),
        '30016': (INVALID_SIZE, TRADE_ERROR),
        '30017': (INVALID_SIZE, TRADE_ERROR),
        '30039': (INVALID_SIZE, TRADE_ERROR),
        '30040': (PERMISSION_DENIED, GENERAL_ERROR),
        '403': (PERMISSION_DENIED, GENERAL_ERROR),
        '10002': (INVALID_ORDER, TRADE_ERROR),
        '10003': (AUTHENTICATION, GENERAL_ERROR),
        '10004': (PERMISSION_DENIED, GENERAL_ERROR),
        '10007': (AUTHENTICATION, GENERAL_ERROR),
        '10008': (INVALID_ORDER, TRADE_ERROR),
        '40008': (INSUFFICIENT_FUNDS, TRADE_ERROR),
},
}

class BitunixSpotSdk(Base):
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
            'get_currencies': 1000
        }
        self.delays = config.get('delays',None) or self._delays

        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.qtyPrecisions = {}
        
        self.session_unauth = BitunixSpotApi("", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = BitunixSpotApi(self.api_key, self.secret, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        
        if self.create_symbol_details:
            self.load_symbols()

    def reformat_symbol(self, symbol):
        """Convert unified BTCUSDT to native BTC_USDT format."""
        return re.sub(r"(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

    def is_success(self, json_data):
        """Check if API response is successful"""
        if isinstance(json_data, dict):
            # Check for Bitunix success response
            if 'code' in json_data:
                return json_data.get('code') in [0, '0'] or json_data.get('success') == True
            
            # Check for orderbook data
            if 'bids' in json_data and 'asks' in json_data:
                return len(json_data['bids']) >= 0 or len(json_data['asks']) >= 0
            
            # Check for account balance
            if 'balances' in json_data:
                return True
            
            # Check for order response
            if 'orderId' in json_data:
                return True
        
        if isinstance(json_data, list):
            return True
        
        return False

    def log(self, message=""):
        """Log message"""
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

#     def _default_handle_error(self, func, error, *args, **kwargs):
#         """Handle errors based on function type"""
#         mess = f"*ERROR* {func} {error} {kwargs} {args}"
#         self.log(mess)
#         print(mess)
#
#         if func == 'get_price':
#             return 0
#         elif func == 'get_bid_ask':
#             return 0, 0
#         elif func == 'get_balance':
#             return 0, 0
#         elif func == 'place_order' or func == 'batch_place_orders':
#             # Handle common trading errors
#             error_str = str(error)
#             err = error_str.lower()
#             if any(x in error_str for x in ['Insufficient balance', 'insufficient', 'balance']):
#                 return self.skip_message
#             if 'rate limit' in err:
#                 sleep(random.randint(self.error_waiting * 2, self.error_waiting * 5))
#                 return self.skip_message
#         elif func == 'cancel_order' or func == 'cancel_orders':
#             err = str(error).lower()
#             if any(x in err for x in ['not found', 'does not exist', 'cancelled']):
#                 return self.skip_message
#
#         sleep(random.randint(self.error_waiting, (self.error_waiting + 10) * 2))
#         return self.error_message
    def get_price(self, symbol, is_ask=True, delay=-1):
        """Get best bid or ask price for a symbol"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                if cache_dict['value']['bid'] == '' or cache_dict['value']['ask'] == '':
                    return 0
                if float(cache_dict['value']['bid']) >= float(cache_dict['value']['ask']):
                    return 0
                return float(cache_dict['value']['ask'] if is_ask else cache_dict['value']['bid'])
        
        try:
            # Get precision first to call depth API
            precision = self._get_symbol_precision(symbol)
            response = self.session_unauth.get_depth({'symbol': symbol, 'precision': precision})
            
            if not self.is_success(response):
                raise Exception(response)
            
            data = response.get('data', {})
            asks = data.get('asks', [])
            bids = data.get('bids', [])
            
            if not bids or not asks:
                return 0
            
            bid = float(bids[0]['price'])
            ask = float(asks[0]['price'])
            
            if bid >= ask:
                return 0
            
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return ask if is_ask else bid
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_bid_ask(self, symbol, delay=-1):
        """Get both bid and ask prices"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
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
                return float(bid), float(ask)
        
        try:
            precision = self._get_symbol_precision(symbol)
            response = self.session_unauth.get_depth({'symbol': symbol, 'precision': precision})
            
            if not self.is_success(response):
                raise Exception(response)
            
            data = response.get('data', {})
            asks = data.get('asks', [])
            bids = data.get('bids', [])
            
            if not bids or not asks:
                return 0, 0
            
            bid = float(bids[0]['price'])
            ask = float(asks[0]['price'])
            
            if bid >= ask:
                return 0, 0
            
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol,
                {"bid": bid, "ask": ask},
                30
            )
            return bid, ask
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_orderbook(self, symbol, limit=150, delay=-1):
        """Get order book depth"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            precision = self._get_symbol_precision(symbol)
            response = self.session_unauth.get_depth({'symbol': symbol, 'precision': precision})
            
            if not self.is_success(response):
                raise Exception(response)
            
            # Transform to standard format
            data = response.get('data', {})
            orderbook = {
                'bids': [[item['price'], item['volume']] for item in data.get('bids', [])],
                'asks': [[item['price'], item['volume']] for item in data.get('asks', [])],
                'ts': data.get('ts', '')
            }
            
            self.redis_cache.save_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(),
                symbol,
                orderbook,
                30
            )
            return orderbook
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def _get_symbol_precision(self, symbol):
        """Return Bitunix's ``precision`` param for the depth endpoint.

        Bitunix expects a *price step* (string) such as ``"0.01"``, ``"0.1"``
        or ``"1"`` — NOT a decimal count. We derive it from
        ``pricePrecision`` (e.g. 2 decimals → ``"0.01"``); if that fails we
        fall back to ``minStepPrice`` from the precision endpoint, then to
        ``"0.01"``.
        """
        precision_data = self.get_precision(symbol, 9999)
        info = precision_data.get(symbol) if symbol in precision_data else None
        if info:
            step = info.get('minStepPrice')
            if step:
                # Normalize to plain decimal string with no scientific notation
                s = f"{float(step):f}".rstrip('0').rstrip('.') or '0'
                return s if s != '0' else '0.01'
            decimals = int(info.get('pricePrecision', 2))
            return f"{10 ** -decimals:f}".rstrip('0').rstrip('.') or '0.01'
        return '0.01'

    def get_my_trades(self, symbol, start_time, end_time, limit=100, delay=-1):
        """Get user's trade history"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        try:
            # Bitunix doesn't have a direct my trades endpoint, use order history
            response = self.session_auth.get_order_history({
                'symbol': symbol,
                'startTime': datetime.fromtimestamp(start_time/1000).isoformat(),
                'endTime': datetime.fromtimestamp(end_time/1000).isoformat(),
                'pageSize': limit
            })

            if not self.is_success(response):
                raise Exception(response)

            data = response.get('data', {})
            orders = data.get('data', [])

            # Transform to trades format
            trades = []
            for order in orders:
                if order.get('status') in ['2', '3', '7']:  # Filled or partially filled
                    trades.append({
                        'id': order.get('orderId'),
                        'symbol': order.get('symbol'),
                        'price': order.get('avgPrice', order.get('price')),
                        'qty': order.get('dealVolume', '0'),
                        'commission': order.get('fee', '0'),
                        'commissionAsset': order.get('feeCoin', ''),
                        'time': order.get('ctime'),
                        'isMaker': order.get('type') == '1',
                        'side': 'BUY' if order.get('side') == '2' else 'SELL'
                    })
            
            return trades
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_market_trades(self, symbol, limit=1000, delay=-1):
        """Get recent market trades - not available in Bitunix API"""
        current_function = inspect.currentframe().f_code.co_name
        # Bitunix doesn't have public trades endpoint, return empty list
        return []

    def get_market_trades_normalize(self, symbol, limit=500):
        return []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        """Get candlestick/kline data"""
        try:
            # Convert timeframe to Bitunix format (minutes)
            interval_map = {
                '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
                '1h': '60', '2h': '120', '4h': '240', '6h': '360', '12h': '720',
                '1d': 'D', '1w': 'W', '1M': 'M'
            }
            interval = interval_map.get(timeframe, '1')
            
            response = self.session_unauth.get_kline_history({
                'symbol': symbol,
                'interval': interval,
                'limit': limit
            })
            
            if not self.is_success(response):
                raise Exception(response)
            
            data = response.get('data', [])
            
            # Transform to standard format
            klines = []
            for item in data:
                klines.append({
                    'timestamp': item.get('ts'),
                    'open': item.get('open'),
                    'high': item.get('high'),
                    'low': item.get('low'),
                    'close': item.get('close'),
                    'volume': item.get('volume', '0')
                })
            
            return klines

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def get_orderbook_normalize(self, symbol, limit=20):
        """Canonical-shape orderbook dict for indicator input.

        Returns ``{"bids": [[p, q], ...], "asks": [[p, q], ...]}`` with
        bids sorted descending by price and asks ascending. Empty dict on
        failure.
        """
        try:
            precision = self._get_symbol_precision(symbol)
            response = self.session_unauth.get_depth({
                'symbol': symbol, 'precision': precision, 'limit': limit,
            })
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])
            bids = sorted(
                [[float(b['price']), float(b['quantity'])] for b in raw_bids],
                key=lambda x: x[0], reverse=True,
            )[:limit]
            asks = sorted(
                [[float(a['price']), float(a['quantity'])] for a in raw_asks],
                key=lambda x: x[0],
            )[:limit]
            return {"bids": bids, "asks": asks}
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None,
                            end_time=None, limit=200):
        """8-field canonical kline shape consumed by nexrade.indicators.

        Returns ``[[ts_ms, o, h, l, c, vol, quote_vol, trades_count], ...]``
        sorted ascending in time. Empty list on failure or unsupported
        timeframe.
        """
        try:
            interval_map = {
                '1m': '1', '3m': '3', '5m': '5', '15m': '15', '30m': '30',
                '1h': '60', '2h': '120', '4h': '240', '6h': '360',
                '12h': '720', '1d': 'D', '1w': 'W', '1M': 'M',
            }
            if timeframe not in interval_map:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            response = self.session_unauth.get_kline_history({
                'symbol': symbol,
                'interval': interval_map[timeframe],
                'startTime': start_ms,
                'endTime': end_ms,
                'limit': limit,
            })
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', [])
            normalized = []
            for item in data:
                ts = int(item.get('ts', 0))
                if ts > 0 and ts < 10**11:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(item.get('open', 0)),
                    float(item.get('high', 0)),
                    float(item.get('low', 0)),
                    float(item.get('close', 0)),
                    float(item.get('volume', 0)),
                    float(item.get('quoteVol', item.get('quoteVolume', 0))),
                    int(item.get('count', 0)),
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def get_symbol_details(self, delay=-1):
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
            response = self.session_unauth.get_coin_pairs({})

            if not self.is_success(response):
                raise Exception(response)
            
            symbols = response.get('data', [])
            
            self.redis_cache.save_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(),
                "",
                symbols,
                9999
            )
            return symbols
            
        except Exception as e:
            return self.handle_error(current_function, e, self.exchange)

    def get_tickers(self, delay=-1):
        """Get all tickers - Bitunix doesn't have a single ticker endpoint"""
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
            # Get all symbols first
            symbols_response = self.get_symbol_details(9999)
            if not isinstance(symbols_response, list):
                raise Exception("Failed to get symbols")

            # Get last price for each symbol
            tickers = []
            for symbol_info in symbols_response[:50]:  # Limit to avoid rate limits
                symbol = f"{symbol_info['base']}_{symbol_info['quote']}"
                try:
                    price_response = self.session_unauth.get_last_price({'symbol': symbol})
                    if self.is_success(price_response):
                        tickers.append({
                            'symbol': symbol,
                            'lastPrice': price_response.get('data', '0'),
                            'base': symbol_info['base'],
                            'quote': symbol_info['quote']
                        })
                except Exception:
                    continue

            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                "",
                tickers,
                9999
            )
            return tickers

        except Exception as e:
            return self.handle_error(current_function, e, self.exchange)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Bitunix doesn't expose a single tickers endpoint, so ``get_tickers``
        iterates ``get_symbol_details`` and fetches a last price per symbol.
        Only ``symbol`` and ``lastPrice`` are populated; other fields default
        to ``0``.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [self.normalize_ticker_record(r) for r in records]
            return [r for r in normalized if r]
        except Exception as e:
            try:
                return self.log_error(e) or []
            except Exception:
                return []

    def get_precision(self, symbol=None, delay=999):
        """Get precision information for symbols"""
        def _process_symbol_info(info):
            """Helper function to process a single symbol's configuration."""
            # Get step sizes from precisions array if available, otherwise calculate
            precisions = info.get('precisions', [])
            # precisions is sorted ascending: [smallest, ..., largest]
            # The smallest is the step size
            min_step_qty = float(precisions[0]) if precisions else common.format_decimal_price(int(info.get('basePrecision', 8)))
            min_step_price = float(precisions[0]) if precisions else common.format_decimal_price(int(info.get('quotePrecision', 8)))

            return {
                'mintradeAmount': float(info.get('minAmount', 0)),      # Minimum quote/trade amount
                'mintradingQty': float(info.get('minVolume', 0)),      # Minimum base/trading quantity
                'minStepQty': min_step_qty,                            # Quantity step size
                'minStepPrice': min_step_price,                        # Price step size
                'qtyPrecision': int(info.get('basePrecision', 8)),     # Quantity decimal precision
                'pricePrecision': int(info.get('quotePrecision', 8)),  # Price decimal precision
            }

        # Convert unified symbol format to native format if provided
        if symbol:
            reformatted_symbol = self.reformat_symbol(symbol)
        else:
            reformatted_symbol = None

        symbol_details = self.get_symbol_details(delay)

        if not isinstance(symbol_details, list):
            return {}

        config = {}

        for info in symbol_details:
            symbol_name = f"{info['base']}_{info['quote']}"

            # Check if we're looking for a specific symbol
            if reformatted_symbol and symbol_name != reformatted_symbol:
                continue

            config[symbol_name] = _process_symbol_info(info)

            if reformatted_symbol:
                # Return with the requested symbol format (without underscore)
                return {symbol: config[symbol_name]}

        return config

    def get_account_wallet(self, delay=-1):
        """Get account balance"""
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
            response = self.session_auth.get_account({})
            
            if not self.is_success(response):
                raise Exception(response)
            
            # Transform to standard format
            balances = []
            for item in response.get('data', []):
                balances.append({
                    'asset': item.get('coin'),
                    'free': str(float(item.get('balance', 0)) - float(item.get('balanceLocked', 0))),
                    'locked': item.get('balanceLocked', '0')
                })
            
            wallet = {'balances': balances}
            
            self.redis_cache.save_data(
                self.redis_cache.WALLET,
                self._cache_key(),
self._user_key(''),
                wallet,
                9999
            )
            return wallet
            
        except Exception as e:
            return self.handle_error(current_function, e, f"{EXCHANGE}")

    def get_balance(self, token, delay=-1):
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
                return float(cache_dict['value']['balance']), float(cache_dict['value']['available'])
        
        try:
            response = self.get_account_wallet(delay)
            
            if self.is_success(response):
                for balance in response['balances']:
                    if balance['asset'] == token:
                        total = float(balance['free']) + float(balance['locked'])
                        available = float(balance['free'])
                        result = {'balance': total, 'available': available}
                        
                        self.redis_cache.save_data(
                            self.redis_cache.BALANCE,
                            self._cache_key(),
                            self._user_key(token),
                            result,
                            9999
                        )
                        return total, available
                return 0, 0
            
            raise Exception(response)
            
        except Exception as e:
            return self.handle_error(current_function, e, token)

    def place_order(self, symbol, size, price, side, order_type='LIMIT', force='GTC', client_oid=None):
        """Place an order"""
        try:
            # Convert side to Bitunix format (1: Sell, 2: Buy)
            side_map = {'SELL': 1, 'BUY': 2}
            bitunix_side = side_map.get(side.upper(), 2)
            
            # Convert order type (1: Limit, 2: Market)
            type_map = {'LIMIT': 1, 'MARKET': 2}
            bitunix_type = type_map.get(order_type.upper(), 1)
            
            response = self.session_auth.place_order({
                'symbol': symbol,
                'side': bitunix_side,
                'type': bitunix_type,
                'volume': common.float_to_str(size),
                'price': common.float_to_str(price)
            })
            
            if self.is_success(response):
                return response.get('data', response)
            
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def batch_place_orders(self, symbol, order_list):
        """Place multiple orders"""
        try:
            # Transform order_list to Bitunix format
            bitunix_orders = []
            for order in order_list:
                side_map = {'SELL': 1, 'BUY': 2}
                type_map = {'LIMIT': 1, 'MARKET': 2}
                
                bitunix_orders.append({
                    'symbol': symbol,
                    'side': side_map.get(order.get('side', 'BUY').upper(), 2),
                    'type': type_map.get(order.get('type', 'LIMIT').upper(), 1),
                    'volume': str(order.get('quantity', 0)),
                    'price': str(order.get('price', 0))
                })
            
            response = self.session_auth.place_batch_orders({'orderList': bitunix_orders})
            
            if not self.is_success(response):
                raise Exception(response)
            
            return response.get('data', response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def cancel_order(self, symbol, order_id=None, client_oid=None):
        """Cancel an order"""
        try:
            if not order_id:
                raise Exception("orderId is required for Bitunix")
            
            order_id_list = [{'orderId': order_id, 'symbol': symbol}]
            response = self.session_auth.cancel_order({'orderIdList': order_id_list})

            if self.is_success(response):
                return response

            raise Exception(response)

        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def cancel_orders(self, symbol, order_ids=[], client_oids=[]):
        """Cancel multiple orders"""
        try:
            if not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.strip():
                raise ValueError('symbol is required')
            # Validate both lists before sending any cancellation.
            orders, clients = [], []
            for values, targets in ((order_ids, orders), (client_oids, clients)):
                if values is None:
                    continue
                if not isinstance(values, (list, tuple)):
                    values = [values]
                for oid in values:
                    if type(oid) is int and oid > 0:
                        oid = str(oid)
                    if (not isinstance(oid, str) or not oid.strip() or oid != oid.strip()
                            or oid in ('.', '..') or any(c in oid for c in '/?#\\')):
                        raise ValueError('invalid cancellation ID')
                    targets.append(oid)
            if clients:
                return self.unsupported_method('cancel_orders(client_oids)')
            order_id_list = [{'orderId': oid, 'symbol': symbol} for oid in orders]
            
            if not order_id_list:
                # Cancel all open orders if no specific IDs provided
                open_orders = self.get_open_orders(symbol)
                if isinstance(open_orders, list):
                    order_id_list = [{'orderId': o['orderId'], 'symbol': symbol} for o in open_orders]
            
            if not order_id_list:
                return []
            
            response = self.session_auth.cancel_order({'orderIdList': order_id_list})
            
            if self.is_success(response):
                return response
            
            raise Exception(response)
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def get_order(self, symbol, order_id=None, client_oid=None, delay=-1):
        """Get order details"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_key = self._user_key(order_id or client_oid)
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                cache_key
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            if not order_id:
                raise Exception("orderId is required for Bitunix")
            
            response = self.session_auth.get_order_detail({'orderId': order_id})
            
            if not self.is_success(response):
                raise Exception(response)
            
            order_data = response.get('data', {})
            
            self.redis_cache.save_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(),
                self._user_key(order_id),
                order_data,
                9999
            )
            return order_data
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_open_orders(self, symbol=None, delay=-1):
        """Get open orders"""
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
            if not symbol:
                raise Exception("symbol is required for Bitunix")
            
            response = self.session_auth.get_open_orders({'symbol': symbol})
            
            if not self.is_success(response):
                raise Exception(response)
            
            orders = response.get('data', [])
            
            # Transform to standard format
            standard_orders = []
            for order in orders:
                standard_orders.append({
                    'orderId': order.get('orderId'),
                    'symbol': order.get('symbol'),
                    'price': order.get('price'),
                    'quantity': order.get('volume'),
                    'executedQty': order.get('dealVolume', '0'),
                    'status': order.get('status'),
                    'type': 'LIMIT' if order.get('type') == '1' else 'MARKET',
                    'side': 'BUY' if order.get('side') == '2' else 'SELL',
                    'time': order.get('ctime'),
                    'clientOrderId': order.get('orderId')  # Bitunix doesn't have separate client order ID
                })
            
            self.redis_cache.save_data(
                self.redis_cache.OPEN_ORDER,
                self._cache_key(),
                self._user_key(symbol or 'all'),
                standard_orders,
                9999
            )
            return standard_orders
            
        except Exception as e:
            return self.handle_error(current_function, e, symbol)

    def get_history_orders(self, symbol, start_time, end_time, limit=100):
        """Get historical orders"""
        try:
            response = self.session_auth.get_order_history(
                symbol=symbol,
                start_time=datetime.fromtimestamp(start_time/1000).isoformat(),
                end_time=datetime.fromtimestamp(end_time/1000).isoformat(),
                page_size=limit
            )
            
            if not self.is_success(response):
                raise Exception(response)
            
            data = response.get('data', {})
            orders = data.get('data', [])
            
            # Transform to standard format
            standard_orders = []
            for order in orders:
                standard_orders.append({
                    'orderId': order.get('orderId'),
                    'symbol': order.get('symbol'),
                    'price': order.get('price'),
                    'quantity': order.get('volume'),
                    'executedQty': order.get('dealVolume', '0'),
                    'status': order.get('status'),
                    'type': 'LIMIT' if order.get('type') == '1' else 'MARKET',
                    'side': 'BUY' if order.get('side') == '2' else 'SELL',
                    'time': order.get('ctime')
                })
            
            return standard_orders
            
        except Exception as e:
            current_function = inspect.currentframe().f_code.co_name
            return self.handle_error(current_function, e, symbol)

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        """Cancel orders for a specific side"""
        if not all_orders or all_orders == {}:
            all_orders = self.get_open_orders(symbol)
        
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message
        
        orders_to_cancel = []
        count_same_price = 0
        
        for order in all_orders:
            if order['symbol'] != symbol:
                continue
            if order['side'] != side:
                continue
            
            if skip_text_id and skip_text_id in str(order.get('clientOrderId', '')):
                continue
            
            if float(order['price']) == skip_price:
                if count_same_price == 0:
                    count_same_price += 1
                    continue
            
            orders_to_cancel.append(order['orderId'])
        
        if orders_to_cancel:
            for order_id in orders_to_cancel:
                self.cancel_order(symbol, order_id)
                sleep(0.5)

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        """Open buy order at best bid"""
        place_order = self.error_message
        while place_order == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        """Open sell order at best ask"""
        place_order = self.error_message
        while place_order == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            sleep(1)
        return place_order

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        """Open sell order, skip if already exists at price"""
        place_order = self.error_message
        retry_count = 0
        max_retries = 10
        
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
                if ask_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))
                    continue
            
            ask_price = common.update_precision(float(ask_price), price_precision)
            
            all_orders = self.get_open_orders(symbol)
            if not isinstance(all_orders, list):
                sleep(min(0.3 * retry_count, 1.0))
                continue
            
            count_same_price = sum(1 for order in all_orders 
                                 if float(order['price']) == float(ask_price))
            
            if count_same_price == 1:
                return self.skip_message
            
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, ask_price, "SELL", client_oid=client_oid)
            
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))
        
        return place_order

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        """Open buy order, skip if already exists at price"""
        place_order = self.error_message
        retry_count = 0
        max_retries = 10
        
        while place_order == self.error_message and retry_count < max_retries:
            retry_count += 1
            
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
                if bid_price == 0:
                    sleep(min(0.5 * retry_count, 2.0))
                    continue
            
            bid_price = common.update_precision(float(bid_price), price_precision)
            
            all_orders = self.get_open_orders(symbol)
            if not isinstance(all_orders, list):
                sleep(min(0.3 * retry_count, 1.0))
                continue
            
            count_same_price = sum(1 for order in all_orders 
                                 if float(order['price']) == float(bid_price))
            
            if count_same_price == 1:
                return self.skip_message
            
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid == None:
                client_oid = self.create_client_oid(symbol)
            place_order = self.place_order(symbol, qty, bid_price, "BUY", client_oid=client_oid)
            
            if place_order == self.error_message:
                sleep(min(0.5 * retry_count, 2.0))
        
        return place_order

    def total_assets(self, skip_token=[]):
        """Calculate total assets in USDT"""
        total = 0
        usdt = 0
        assets = {}
        
        balances = self.get_account_wallet()
        tickers = self.get_tickers()
        prices = {}
        
        if not isinstance(tickers, list) or not self.is_success(balances):
            return total, usdt, assets
        
        for ticker in tickers:
            symbol = ticker.get('symbol', '')
            prices[symbol] = float(ticker.get('lastPrice', 0))
        
        for balance in balances.get('balances', []):
            asset = balance['asset']
            if asset in skip_token:
                continue
            
            free = float(balance['free'])
            locked = float(balance['locked'])
            
            if free + locked == 0:
                continue
            
            if asset == 'USDT':
                total += free + locked
                usdt = free
            else:
                symbol = f"{asset}_USDT"
                price = prices.get(symbol, 0)
                amount = price * (free + locked)
                assets[asset] = [amount, free, locked]
                total += amount
        
        return total, usdt, assets

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        """Create client order ID"""
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        _cleaned_symbols = symbol.replace("$", "").replace("_", "")
        return f"{_cleaned_symbols}{random_suffix}"

    def get_currencies(self, delay=-1):
        """Get coin/currency information"""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)
        
        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                ""
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        
        try:
            response = self.session_unauth.get_coins({})
            
            if not self.is_success(response):
                raise Exception(response)
            
            coins = response.get('data', [])
            
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "",
                coins,
                99999
            )
            return coins
            
        except Exception as e:
            return self.handle_error(current_function, e, self.exchange)


if __name__ == "__main__":
    # import env
    import json
    
    def caculator_score(dfKlines,per):
        return len((dfKlines[( (dfKlines['close']<dfKlines['open']) &(dfKlines['low']*(1+per/100)<dfKlines['close']) ) | ( (dfKlines['close']>dfKlines['open']) &(dfKlines['low']*(1+per/100)<dfKlines['open']) )]))

    spot_client = BitunixSpotSdk({
        })
    print (spot_client.get_bid_ask("BTCUSDT"))
    symbol_details= (spot_client.get_symbol_details())
    scores_1min={}
    scores_2min={}
    scores_3min={}
    raise
    for info in symbol_details:
        # print (info['symbol'])
        symbol= info['symbol']
        klines=spot_client.get_klines(symbol,1,None,None)
        print (len(klines))
        # print (klines)

        if not spot_client.is_success(klines) or len(klines)==0:
            continue
        
        df_klines_1m=pd.DataFrame(klines)
        df_klines_1m['low'] = df_klines_1m['low'].astype(float)
        df_klines_1m['close'] = df_klines_1m['close'].astype(float)
        df_klines_1m['open'] = df_klines_1m['open'].astype(float)
        df_klines_1m['high'] = df_klines_1m['high'].astype(float)
        df_klines_1m['data'] = pd.to_datetime(df_klines_1m['timestamp'], format='ISO8601')

        ohlc_dict = {                                                                                                             
            'open': 'first',                                                                                                    
            'high': 'max',                                                                                                       
            'low': 'min',                                                                                                        
            'close': 'last',                                                                                                    
        }
        dfKlines2m=df_klines_1m.set_index('data').resample('2min').apply(ohlc_dict)
        dfKlines3m=df_klines_1m.set_index('data').resample('3min').apply(ohlc_dict)
                # dfKlines5m=dfKlines1m.set_index('data').resample('5min').apply(ohlc_dict)
                
        scores_1min[symbol]= caculator_score(df_klines_1m,1.5)
        scores_2min[symbol]= caculator_score(dfKlines2m,2)
        scores_3min[symbol]= caculator_score(dfKlines3m,3)
        # break
    sortArr = sorted(scores_1min.items(), key=lambda x: abs(x[1]))
              
    for item in sortArr:
        print (f"{item[0]} {item[1]}")

BitunixSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
