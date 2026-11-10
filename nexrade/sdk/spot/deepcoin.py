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
import inspect
from nexrade.api.deepcoin import DeepcoinSpotApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

# Deepcoin bar whitelist: 1m..30m lowercase, H/D/W/M/Y uppercase.
# No 3m / 2h / 6h / 8h — the venue rejects them (code 51 range error).
# Same whitelist as the swap market.
_TIMEFRAME_MAP = {
    '1m': '1m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '4h': '4H', '12h': '12H',
    '1d': '1D', '1w': '1W', '1M': '1M', '1y': '1Y',
}

# Public trades REQUIRE productGroup ('Spot' — swaps use 'SwapU'/'Swap').
_PRODUCT_GROUP = 'Spot'

# Spot candles cap at 300 per call (swaps allow 1000).
_MAX_CANDLE_LIMIT = 300

# Order terminal states.
_ORDER_CLOSED_STATES = ('canceled', 'filled')

# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. Same OKX-style envelope as the swap market:
# {'code': '0', 'msg': '', 'data': {..., 'sCode': '24', 'sMsg': 'OrderNotFound'}}
# — per-item sCode/sMsg INSIDE data, so the full response dict is what the
# handler stringifies. sCode values are matched by exact code.
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'SPOT',
    'supports_testnet': 'false',
    'timeframes': _TIMEFRAME_MAP,
    'sentinels': {
        'get_price': 0,
        'get_bid_ask': (0, 0),
        'get_balance': (0, 0),
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        '24': (ORDER_NOT_FOUND, CANCEL_ERROR),
        '31': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '36': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '100010': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        '44': (INVALID_SIZE, TRADE_ERROR),
        '49': (INVALID_PRICE, TRADE_ERROR),
        '194': (INVALID_SIZE, TRADE_ERROR),
        '195': (INVALID_SIZE, TRADE_ERROR),
        'unsupportedAction': (NOT_SUPPORTED, TRADE_ERROR),
        'localIDNotExist': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'no available': (NOT_SUPPORTED, TRADE_ERROR),
        'field is required': (OPERATION_FAILED, TRADE_ERROR),
        'not in acceptable range': (BAD_SYMBOL, TRADE_ERROR),
        'must be equal or lesser than': (INVALID_SIZE, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
    },
    # Bulk tickers work: /deepcoin/market/tickers?instType=SPOT returns the
    # full spot list (~170 instruments).
    'unsupported_methods': (),
}


class DeepcoinSpotSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required spot method is missing.
        from nexrade.sdk.base_spot import BaseSpot
        BaseSpot.check_subclass(type(self))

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
        self.testnet = config.get('testnet', False)  # No-op: Deepcoin has no testnet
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
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'SPOT'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = DeepcoinSpotApi("", "", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = DeepcoinSpotApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()

    def is_success(self, json):
        if not isinstance(json, dict):
            return False
        code = json.get('code')
        if code == '0' or code == 0:
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    def reformat_symbol(self, symbol):
        """Map between canonical (``BTCUSDT``) and Deepcoin native (``BTC-USDT``).

        Recognizing the native form too — i.e. stripping the dash so
        downstream normalizers land on ``BTCUSDT`` instead of the bogus
        ``BTCUSDT-USDT`` that ``clean_symbol`` would otherwise produce.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper()
        if '_' in s:
            # Not a Deepcoin separator — normalize the canonical form first.
            s = s.replace('_', '')
        if '-' in s:
            # Native -> canonical (reverse mapping).
            return self.clean_symbol(s)
        return re.sub(r"(USDT|USDC|USD)$", r"-\1", s)

    # ── Market data ───────────────────────────────────────────────────────────

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # Deepcoin caps sz at 400 (code 51 beyond that) and returns only
            # the levels that exist anyway — clamp instead of failing.
            sz = max(1, min(int(limit), 400))
            params = {'instId': re_symbol, 'sz': str(sz)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=150):
        try:
            re_symbol = self.reformat_symbol(symbol)
            sz = max(1, min(int(limit), 400))
            params = {'instId': re_symbol, 'sz': str(sz)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            # Unlike OKX, Deepcoin's books `data` is a flat dict
            # {'bids': [...], 'asks': [...]} — NOT a single-element list.
            data = response.get('data') or {}
            if isinstance(data, list):
                data = data[0] if data else {}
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
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0
                return float(ask) if is_ask else float(bid)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                if isinstance(data, list):
                    data = data[0] if data else {}
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return ask if is_ask else bid
            return 0
        except Exception as e:
            self.log_error(e)
            return 0

    def get_bid_ask(self, symbol, delay=-1):
        """Return (bid, ask) tuple from orderbook. One API call for both."""
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': '1'}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data') or {}
                if isinstance(data, list):
                    data = data[0] if data else {}
                asks = data.get('asks', [])
                bids = data.get('bids', [])
                if not asks or not bids:
                    return 0, 0
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid >= ask:
                    return 0, 0
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                return bid, ask
            return 0, 0
        except Exception as e:
            self.log_error(e)
            return 0, 0

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SPOT"}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        Deepcoin spot tickers use ``instId`` like ``BTC-USDT`` and OKX
        short field names (``last``, ``bidPx``, ``askPx``, ``open24h``,
        ``high24h``, ``low24h``, ``vol24h``, ``volCcy24h``). The shared helper
        strips ``-`` from symbols via ``clean_symbol``, so the native form is
        converted to canonical first.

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
                native = r.get('instId') or r.get('symbol')
                if native:
                    r = {**r, 'symbol': self.reformat_symbol(native)}
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol',),
                    high_keys=('highPrice', 'high24h', 'high'),
                    low_keys=('lowPrice', 'low24h', 'low'),
                    vol_keys=('volume', 'vol24h', 'volCcy24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'volCcy24h', 'vol24h', 'qv'),
                    ts_keys=('ts', 'timestamp', 't'),
                )
                if rec:
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            # trades REQUIRE productGroup ('Spot')
            params = {'instId': re_symbol, 'productGroup': _PRODUCT_GROUP, 'limit': str(min(int(limit), 500))}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Deepcoin wraps trades in `{'code': '0', 'data': [...]}` with fields
        ``px`` / ``sz`` / ``side`` / ``ts`` (OKX naming).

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
                    price = float(trade.get('px', trade.get('price', trade.get('p', 0))))
                    quantity = float(trade.get('sz', trade.get('qty', trade.get('size', 0))))
                    timestamp = int(trade.get('ts', trade.get('time', trade.get('timestamp', 0))))
                    is_buyer_maker = self.parse_buyer_maker(trade)
                    if is_buyer_maker is None and 'side' in trade:
                        side = trade['side'].lower() if isinstance(trade['side'], str) else ''
                        is_buyer_maker = (side == 'sell' or side == 's' or side == 'ask')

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

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": timeframe,
                "after": str(end_time),
                "limit": str(min(int(limit), _MAX_CANDLE_LIMIT)),
            }
            if start_time:
                params["before"] = str(start_time)
            response = self.session_unauth.get_candlesticks(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            native_tf = _TIMEFRAME_MAP[timeframe]
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": native_tf,
                "limit": str(min(int(limit), _MAX_CANDLE_LIMIT)),
            }
            if start_ms:
                params["before"] = str(int(start_ms))
            if end_ms:
                params["after"] = str(int(end_ms))
            response = self.session_unauth.get_candlesticks(params)
            if not self.is_success(response):
                return self.error_message
            candles = response.get('data', [])
            normalized = []
            for c in candles:
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                # Deepcoin candle fields: [ts, o, h, l, c, vol, volCcy].
                # vol (index 5) is base-currency amount on spot (same layout
                # as swap); volCcy (index 6) is the quote turnover. vol is
                # used as unified "volume" to match the base-volume
                # convention across this repo's SDKs.
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[5]),
                    0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SPOT"}
            response = self.session_unauth.get_instruments(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Precision map keyed by the unified symbol (BTCUSDT — the native
        BTC-USDT collapses to the same key via ``clean_symbol``).

        Spot convention (mirrors ``nexrade.sdk.spot.binance/gate``):
        ``mintradeAmount`` / ``mintradingQty`` / ``minStepQty`` /
        ``minStepPrice`` / ``qtyPrecision`` / ``pricePrecision``.
        ``symbol=None`` returns every pair; an unknown symbol returns ``{}``.
        ``delay`` is the freshness window for the instrument list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('-', '').replace('_', '')

        def _process_symbol_info(info):
            tick_sz = info.get('tickSz') or '0'
            lot_sz = info.get('lotSz') or '0'
            min_sz = info.get('minSz') or '0'
            try:
                price_precision = common.get_precision_float(float(tick_sz)) if float(tick_sz) > 0 else 0
            except Exception:
                price_precision = 0
            try:
                qty_precision = common.get_precision_float(float(lot_sz)) if float(lot_sz) > 0 else 0
            except Exception:
                qty_precision = 0
            return {
                'mintradeAmount': float(min_sz),
                'mintradingQty': float(min_sz),
                'minStepQty': float(lot_sz),
                'minStepPrice': float(tick_sz),
                'qtyPrecision': qty_precision,
                'pricePrecision': price_precision,
            }

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']
        if symbol is None:
            for info in items:
                if not isinstance(info, dict) or info.get('instType') != 'SPOT':
                    continue
                key = _precision_key(info.get('instId'))
                if not key:
                    continue
                try:
                    config[key] = _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue
            return config
        wanted = _precision_key(symbol)
        for info in items:
            if not isinstance(info, dict) or info.get('instType') != 'SPOT':
                continue
            key = _precision_key(info.get('instId'))
            if key == wanted:
                try:
                    config[wanted] = _process_symbol_info(info)
                except (TypeError, ValueError):
                    pass
                return config
        return config

    # ── Account ───────────────────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SPOT'}
            response = self.session_auth.get_balances(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(), self._user_key(''), response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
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
            if not self.is_success(response):
                raise Exception(response)
            # Spot balances are a FLAT list (no OKX-style data[0].details):
            # data: [{ccy, bal, frozenBal, availBal}, ...]
            balance = 0
            available = 0
            for item in response.get('data') or []:
                if item.get('ccy') == token:
                    balance = float(item.get('bal') or 0)
                    available = float(item.get('availBal') or 0)
                    break
            self.redis_cache.save_data(
                self.redis_cache.BALANCE,
                self._cache_key(),
                self._user_key(token),
                {'balance': balance, 'available': available},
                9999
            )
            return balance, available
        except Exception as e:
            return self.log_error(e)

    def total_assets(self, skip_token=[]):
        total = 0
        usdt = 0
        assets = {}

        balances = self.get_account_wallet()
        ticker = self.get_tickers()
        prices = {}

        if not self.is_success(ticker) or not self.is_success(balances):
            return total, usdt, assets

        for item in ticker.get('data') or []:
            if item.get('instId'):
                prices[item['instId'].replace('-', '')] = float(item['last']) if item.get('last') not in ('', None) else 0

        for item in balances.get('data') or []:
            currency = item.get('ccy')
            if currency in skip_token:
                continue
            locked = float(item.get('frozenBal') or 0)
            free = float(item.get('availBal') or 0)
            balance = locked + free
            if balance == 0:
                continue
            if currency == 'USDT':
                total += balance
                usdt = free
            else:
                symbol = f"{currency}USDT"
                price = prices.get(symbol, 0)
                amount = price * balance
                assets[currency] = [amount, free, locked]
                total += amount

        return total, usdt, assets

    def get_my_trades(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_TRADES, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SPOT', 'limit': str(min(int(limit), 100))}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['begin'] = str(startTime)
            if endTime:
                params['end'] = str(endTime)
            response = self.session_auth.get_fills(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MY_TRADES, self._cache_key(), self._user_key(symbol), response, 60)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    # ── Orders ────────────────────────────────────────────────────────────────

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', symbol)
        return f"{cleaned}{random_suffix}"

    def place_order(self, symbol, size, price, side, force='post_only', orderType='limit',
                    clientOid=None, tgtCcy='base_ccy'):
        """Place a spot order. ``tdMode`` is always 'cash'.

        Market-buy-by-quote-cost: pass ``orderType='market'`` with
        ``tgtCcy='quote_ccy'`` — ``size`` is then the USDT cost, not the base
        amount. Default ``tgtCcy='base_ccy'`` sizes in base currency.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            ord_type = orderType.lower()
            if ord_type == 'limit' and force in ('post_only', 'fok', 'ioc'):
                ord_type = force
            # Deepcoin ordType whitelist: limit / market / post_only / ioc.
            if ord_type == 'fok':
                ord_type = 'ioc'

            if clientOid is None:
                clientOid = self.create_client_oid(symbol)

            params = {
                "instId": re_symbol,
                "tdMode": 'cash',
                "side": side.lower(),
                "ordType": ord_type,
                "sz": common.float_to_str(size),
                "tgtCcy": tgtCcy,
                "clOrdId": clientOid,
            }
            if ord_type != 'market':
                params['px'] = common.float_to_str(price)

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                data = response.get('data')
                # Spot place replies carry data as a DICT with sCode
                # (swaps use a list) — accept both shapes.
                records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
                if records and str(records[0].get('sCode', '0')) != '0':
                    # Per-item failure: envelope code is '0' but sCode != '0'.
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def batch_place_orders(self, symbol, orderList):
        """Place multiple orders sequentially (no spot batch endpoint)."""
        results = []
        for o in (orderList or []):
            r = self.place_order(
                symbol, o.get('size', o.get('sz', 0)), o.get('price', o.get('px', 0)),
                o.get('side', 'buy'), o.get('force', 'post_only'),
                o.get('orderType', 'limit'), o.get('clientOid'))
            results.append(r)
        return results

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {"instId": re_symbol}
            if orderId is not None:
                params['ordId'] = str(orderId)
            elif clientOid is not None:
                params['clOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.get_order(params)
            if self.is_success(response) and response.get('data'):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            # Not in the live book — try the finished-orders endpoint.
            response = self.session_auth.get_finish_order(params)
            if self.is_success(response) and response.get('data'):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_open_orders(self, symbol=None, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.OPEN_ORDER, self._cache_key(), self._user_key(symbol or 'all'))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            # v2 orders-pending: instType filters the product line; instId
            # narrows to one symbol. index starts at 1.
            params = {"instType": "SPOT", "index": "1", "limit": "50"}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_pending_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.OPEN_ORDER, self._cache_key(), self._user_key(symbol or 'all'), response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_history_orders(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(f"hist-{symbol}"))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SPOT", "limit": str(min(int(limit), 100))}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['begin'] = str(startTime)
            if endTime:
                params['end'] = str(endTime)
            response = self.session_auth.get_order_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(f"hist-{symbol}"), response, 300)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {"instId": re_symbol}
            if orderId is not None:
                params['ordId'] = str(orderId)
            elif clientOid is not None:
                params['clOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                data = response.get('data')
                records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
                if records and str(records[0].get('sCode', '0')) != '0':
                    raise Exception(response)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        """Cancel multiple orders one by one.

        Deepcoin's /trade/batch-cancel-order is swap-only (spot replies
        unsupportedAction), so the spot SDK cancels per-order instead.
        """
        ids = orderId if orderId else clientOid
        if not ids:
            raise Exception("Null Id and Oid")
        results = []
        for oid in ids:
            if orderId:
                results.append(self.cancel_order(symbol, orderId=oid))
            else:
                results.append(self.cancel_order(symbol, clientOid=oid))
        return results

    def cancel_all_orders(self, symbol=None):
        """Cancel every open spot order.

        No native spot cancel-all (the venue's cancel-all endpoint is
        swap-only): fetch pending orders, then batch through cancel_orders.
        """
        try:
            pending = self.get_open_orders(symbol)
            if not self.is_success(pending):
                raise Exception(pending)
            orders = pending.get('data') or []
            results = []
            for o in orders:
                if o.get('ordId'):
                    r = self.cancel_order(o.get('instId'), orderId=o['ordId'])
                    if isinstance(r, dict) and r.get('data') is not None:
                        results.append(r)
            return {"code": "0", "data": results, "msg": ""}
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        # /trade/replace-order is swap-only; spot has no amend route.
        current_function = inspect.currentframe().f_code.co_name
        return self.unsupported_method(current_function)

    def cancel_side_orders(self, symbol, side="BUY", skip_price=0, skip_text_id=None, all_orders={}):
        if all_orders == {}:
            all_orders = self.get_open_orders(symbol)
        if not self.is_success(all_orders):
            sleep(0.5)
            return self.skip_message

        re_symbol = self.reformat_symbol(symbol)
        orders_ids = []

        count_same_price = 0
        for singleOrder in all_orders.get('data') or []:
            if singleOrder.get('instId') not in [symbol, re_symbol]:
                continue
            if singleOrder.get('side', '').lower() != side.lower():
                continue

            if skip_text_id is not None:
                if skip_text_id in str(singleOrder.get('clOrdId')):
                    continue
            px = singleOrder.get('px') or '0'
            if float(px) == skip_price and count_same_price == 0:
                count_same_price = count_same_price + 1
                continue

            orders_ids.append(singleOrder['ordId'])

        if orders_ids:
            self.cancel_orders(symbol, orders_ids)
            sleep(0.5)

    def open_buy(self, symbol, qty, price_precision, bid_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if bid_price == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", clientOid=clientOid)
            sleep(1)
        return placeOrder

    def open_sell(self, symbol, qty, price_precision, ask_price=0):
        placeOrder = self.error_message
        while placeOrder == self.error_message:
            if ask_price == 0:
                ask_price = self.get_price(symbol, True)
            if ask_price == 0:
                sleep(0.5)
                continue
            ask_price = common.update_precision(float(ask_price), price_precision)
            clientOid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", clientOid=clientOid)
            sleep(1)
        return placeOrder

    def open_sell_skip_existing(self, symbol, qty, price_precision, ask_price=0, client_oid=None, skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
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
            count_same_price = 0
            for singleOrder in all_orders.get('data') or []:
                if singleOrder.get('instId') not in [symbol, re_symbol]:
                    continue
                if float(singleOrder.get('px') or 0) == float(ask_price):
                    count_same_price = count_same_price + 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "SELL", 0, skip_text_id, all_orders)

            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, ask_price, "SELL", clientOid=client_oid)
            sleep(1)
        return placeOrder

    def open_buy_skip_existing(self, symbol, qty, price_precision, bid_price=0, client_oid=None, skip_text_id=None):
        placeOrder = self.error_message
        re_symbol = self.reformat_symbol(symbol)
        while placeOrder == self.error_message:
            if bid_price == 0:
                bid_price = self.get_price(symbol, False)
            if float(bid_price) == 0:
                sleep(0.5)
                continue
            bid_price = common.update_precision(float(bid_price), price_precision)
            all_orders = self.get_open_orders(symbol)
            if not self.is_success(all_orders):
                sleep(0.5)
                continue
            count_same_price = 0
            for singleOrder in all_orders.get('data') or []:
                if singleOrder.get('instId') not in [symbol, re_symbol]:
                    continue
                if float(singleOrder.get('px') or 0) == float(bid_price):
                    count_same_price = count_same_price + 1
            if count_same_price == 1:
                return self.skip_message
            self.cancel_side_orders(symbol, "BUY", 0, skip_text_id, all_orders)
            if client_oid is None:
                client_oid = self.create_client_oid(symbol)
            placeOrder = self.place_order(symbol, qty, bid_price, "BUY", clientOid=client_oid)
            sleep(1)
        return placeOrder

    @staticmethod
    def order_normalize(raw):
        """Normalize Deepcoin order response to unified dict.

        Input:  raw result from get_order, e.g. {code, msg, data: [{ordId, avgPx, state, ...}]}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        try:
            data = raw.get("data")
            records = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
            item = records[0] if records else {}
        except (IndexError, TypeError, AttributeError):
            return None
        if not isinstance(item, dict) or "ordId" not in item:
            return None
        return {
            "orderId": item.get("ordId"),
            "avgPrice": item.get("avgPx"),
            "status": item.get("state"),
        }


if __name__ == "__main__":
    import env

DeepcoinSpotSdk.EXCHANGE_INFO = EXCHANGE_INFO
