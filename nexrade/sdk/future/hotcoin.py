import os
import re
import sys
import requests
from math import isfinite
from pathlib import Path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
import random
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.sdk.base_future import BaseFuture
from nexrade.api.hotcoin import HotcoinFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]


# Hotcoin perpetual kline intervals — note there is NO monthly interval and
# no 8h interval on this platform.
_TIMEFRAME_MAP = {
    '1m': '1min', '3m': '3min', '5m': '5min', '15m': '15min', '30m': '30min',
    '1h': '1hour', '2h': '2hour', '4h': '4hour', '6h': '6hour', '12h': '12hour',
    '1d': 'day', '1w': 'week',
}

# Order `status` is an int: 0 unfilled, 1 partially filled, 2 filled,
# -1 cancelled. `reason` 0 none / 1 system / 2 user explains cancellations.
_FILLED_STATUS = 2
_CANCELLED_STATUS = -1
_ACTIVE_STATUSES = (0, 1, 2)  # accepted / on-book / done — limit loops break
_TERMINAL_STATUSES = (2, -1)  # nothing left to do with the order

# Native detailSide enums, grouped by the trade direction they imply.
_BUY_SIDES = ('open_long', 'close_short')
_SELL_SIDES = ('open_short', 'close_long')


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
    'contract_size_field': 'unitAmount',  # base-asset units per contract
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
        'exceed': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'invalid': (OPERATION_FAILED, TRADE_ERROR),
        'minimum': (INVALID_COST, TRADE_ERROR),
        'not exist': (OPERATION_FAILED, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'notional': (OPERATION_FAILED, TRADE_ERROR),
        'risk': (RISK_LIMIT_EXCEEDED, TRADE_ERROR),
        '不存在': (OPERATION_FAILED, TRADE_ERROR),
        '不足': (OPERATION_FAILED, TRADE_ERROR),
        '已完成': (OPERATION_FAILED, TRADE_ERROR),
        '已撤': (OPERATION_FAILED, TRADE_ERROR),
        '已经': (OPERATION_FAILED, TRADE_ERROR),
        '无效': (OPERATION_FAILED, TRADE_ERROR),
        '最小': (OPERATION_FAILED, TRADE_ERROR),
        '超出': (OPERATION_FAILED, TRADE_ERROR),
        '超过': (OPERATION_FAILED, TRADE_ERROR),
        '非法': (OPERATION_FAILED, TRADE_ERROR),
        '风险': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class HotcoinFutureSdk(Base):
    """Hotcoin USDT-M perpetual futures SDK.

    The API layer reuses the spot platform's Huobi-style query signing, but
    the contract gateway diverges in two ways worth remembering:

      - the signature payload canonicalizes the host ``api.hotcoin.top``
        (NOT the request host), and
      - business params for order endpoints ride in an UNSIGNED JSON body —
        only the auth params are signed.

    Order model: no ``reduceOnly`` flag — intent is folded into the
    ``detailSide`` enum (``open_long`` / ``open_short`` / ``close_long`` /
    ``close_short``), and ``amount`` is denominated in integer CONTRACTS
    (btcusdt contract = 0.001 BTC; see ``get_precision()[...]['unitAmount']``
    / ``contractMultiplier``). Symbols are exchange-native lowercase
    (``btcusdt``); callers pass unified ``BTCUSDT`` and ``reformat_symbol``
    bridges the two. There are no client order ids on this platform — every
    order is tracked by its exchange ``id``.
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        # Fail fast if any required futures method is missing.
        BaseFuture.check_subclass(type(self), name=EXCHANGE)

        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        # Accepted for credential-shape parity; the perpetual API signs with
        # api_key + secret only (no passphrase header).
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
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
        # No separate contract testnet host — the flag is forwarded anyway so
        # the constructor honours the repo-wide contract (no-op there).
        self.session_unauth = HotcoinFutureApi(
            "", "", "", self.timeout, scraping=self.scraping,
            save_header=self.save_header, testnet=self.testnet,
        )
        self.session_auth = HotcoinFutureApi(
            self.api_key, self.secret, self.passphrase, self.timeout,
            proxies=self.proxies, save_header=self.save_header,
            testnet=self.testnet,
        )
        if self.create_symbol_details:
            self.load_symbols()
        # Hedge mode exists per-account (selectedMode/dualPosition) but the
        # platform default is one-way, and open/close lives in detailSide.
        self.is_hedge_mode = False

    def is_success(self, json):
        if isinstance(json, list):
            return True
        if not isinstance(json, dict):
            return False
        if 'error' in json:
            return False
        # Gateway auth/param failures arrive as bare {"message": "..."} with
        # NO code field — must not be misread as a success dict (order acks,
        # order rows, position configs are all bare dicts too). The same rule
        # covers the error_message/skip_message sentinels ({'msg': ...}), so
        # is_success(log_error(...)) is correctly False.
        if ('message' in json or 'msg' in json) and 'code' not in json:
            return False
        code = json.get('code')
        if code is not None:
            try:
                # Both 0 and 200 appear as success codes across the platform
                # (live traffic uses 200; doc examples for some endpoints
                # show 0).
                return int(code) in (0, 200)
            except (TypeError, ValueError):
                return False
        return True

    def reformat_symbol(self, symbol):
        """BTCUSDT -> btcusdt (native contract codes are lowercase, no
        separators). Passes through anything already native."""
        return re.sub(r'[^A-Za-z0-9]', '', str(symbol)).lower()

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
#             # Non-retryable rejections (messages may arrive in Chinese from
#             # this gateway) — retrying in a loop would just spin:
#             #   insufficient margin/balance, below minimum size/notional,
#             #   invalid param, price/amount precision, leverage/risk limits.
#             if 'insufficient' in err or '不足' in err:
#                 return self.skip_message
#             if 'minimum' in err or '最小' in err or 'notional' in err:
#                 return self.skip_message
#             if 'invalid' in err or '无效' in err or '非法' in err:
#                 return self.skip_message
#             if 'exceed' in err or '超过' in err or '超出' in err:
#                 return self.skip_message
#             if 'risk' in err or '风险' in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             # Order already filled/cancelled/gone — treat as "nothing to do".
#             if 'not exist' in err or 'not found' in err or '不存在' in err:
#                 return self.skip_message
#             if '已撤' in err or '已完成' in err or '已经' in err:
#                 return self.skip_message
#             if 'invalid' in err or '无效' in err:
#                 return self.skip_message
#         if self.debug is False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    @staticmethod
    def _detail_side(side, reduce):
        """Map (side, reduce) to the native detailSide enum. Accepts an
        already-native detailSide string (passthrough)."""
        s = str(side).lower()
        if '_' in s:
            return s
        if s in ('buy', 'long', 'b'):
            return 'close_short' if reduce else 'open_long'
        if s in ('sell', 'short', 's'):
            return 'close_long' if reduce else 'open_short'
        raise ValueError(f"Unsupported side: {side}")

    @staticmethod
    def _order_status(order):
        """Int status out of a bare order dict, or None."""
        if not isinstance(order, dict):
            return None
        try:
            return int(order.get('status'))
        except (TypeError, ValueError):
            return None

    # ── Market data ───────────────────────────────────────────────────────────

    def get_price(self, symbol, is_ask=True, delay=-1):
        bid, ask = self.get_bid_ask(symbol, delay)
        if not bid or not ask:
            return 0
        return ask if is_ask else bid

    def get_bid_ask(self, symbol, delay=-1):
        """(bid, ask) from the top of the contract order book.

        There is no book-ticker endpoint — the depth feed (size=5) is the
        cheapest source of the best bid/ask. Sizes are in contracts.
        """
        symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                bid, ask = cacheDict['value']['bid'], cacheDict['value']['ask']
                if bid == '' or ask == '' or float(bid) >= float(ask):
                    return 0, 0
                return float(bid), float(ask)
        try:
            response = self.session_unauth.get_orderbook(
                {'contractCode': symbol, 'size': 5})
            if not self.is_success(response) or not isinstance(response, dict):
                raise Exception(response)
            asks = response.get('asks') or []
            bids = response.get('bids') or []
            if not asks or not bids:
                raise Exception(response)
            # asks ascending / bids descending — best of book is index 0.
            ask = float(asks[0][0])
            bid = float(bids[0][0])
            if bid >= ask:
                # Locked/crossed book — refuse to quote a tradable price.
                return 0, 0
            self.redis_cache.save_data(
                self.redis_cache.BEST_PRICE,
                self._cache_key(),
                symbol, {"bid": bid, "ask": ask}, 30,
            )
            return bid, ask
        except Exception as e:
            return self.log_error(e)

    def get_orderbook(self, symbol, limit=20, delay=-1):
        symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDERBOOK,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'contractCode': symbol, 'size': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDERBOOK,
                    self._cache_key(),
                    symbol, response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        # Depth rows are [price, size(contracts), cumulativeSize] — NO
        # envelope ({"asks": [...], "bids": [...]}).
        symbol = self.reformat_symbol(symbol)
        try:
            params = {'contractCode': symbol, 'size': limit}
            response = self.session_unauth.get_orderbook(params)
            if not self.is_success(response) or not isinstance(response, dict):
                return self.error_message
            raw_bids = response.get('bids') or []
            raw_asks = response.get('asks') or []
            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids],
                          key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks],
                          key=lambda x: x[0])
            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=50, delay=-1):
        # The fills endpoint takes no limit param — `limit` is kept for
        # signature parity and applied by the normalize layer.
        symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MARKET_TRADES,
                self._cache_key(), symbol,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_fills({'contractCode': symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MARKET_TRADES,
                    self._cache_key(),
                    symbol, response, 60,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """Normalize fills rows ``[price, amount(contracts), 'long'|'short',
        ts_ms, id]`` to the unified ``[{price, quantity, timestamp,
        is_buyer_maker}, ...]`` schema.

        The direction field is the TAKER side (live-verified against the
        book): 'long' = taker bought at the ask → the maker was the seller
        → ``is_buyer_maker=False``; 'short' mirrors it.
        """
        symbol = self.reformat_symbol(symbol)
        try:
            trades = self.get_market_trades(symbol, limit)
            rows = trades.get('data') if isinstance(trades, dict) else trades
            if not isinstance(rows, list):
                return []
            normalized = []
            for row in rows[:limit]:
                try:
                    normalized.append({
                        'price': float(row[0]),
                        'quantity': float(row[1]),  # contracts, not base units
                        'timestamp': int(row[3]),
                        'is_buyer_maker': str(row[2]).lower() == 'short',
                    })
                except (IndexError, ValueError, TypeError):
                    continue
            return normalized
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        # The nav list (/public): per-contract metadata AND live stats.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.SYMBOL_DETAILS,
                self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.SYMBOL_DETAILS,
                    self._cache_key(),
                    "", response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Build the canonical precision dict from the nav list.

        ``qtyPrecision`` is always 0 — ``amount`` is integer contracts. The
        API exposes no minimum-notional field, so ``mintradeUSDT`` is
        derived: minTradeUnit × unitAmount × last price.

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

        def _process_symbol_info(item):
            price_prec = int(item.get('minQuoteDigit', 0) or 0)
            unit_amount = float(item.get('unitAmount', 0) or 0)
            min_trade_unit = float(item.get('minTradeUnit', 1) or 1)
            price = float(item.get('price', 0) or 0)
            return {
                'pricePrecision': price_prec,
                'qtyPrecision': 0,
                'minStepPrice': common.format_decimal_price(price_prec),
                'minStepQty': min_trade_unit,
                'sizeMultiplier': min_trade_unit,
                'minQty': min_trade_unit,
                'mintradeUSDT': round(min_trade_unit * unit_amount * price, 8) if price else 0,
                'minLever': 1,
                'maxLever': int(item.get('maxLever', 1) or 1),
                'maxtradingQty': None,
                # Contract face in base units (btcusdt = 0.001 BTC). Bots
                # sized in base units must divide: contracts = size / unitAmount.
                'contractMultiplier': unit_amount,
                'unitAmount': unit_amount,
                # 0 = linear (USDT/USDC-settled), 1 = inverse (coin-settled)
                'direction': int(item.get('direction', 0) or 0),
                'quote': item.get('quote', 'USDT'),
                'tradeStatus': item.get('tradeStatus'),
                'allowTradingAPI': item.get('tradeStatus') == 0,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                native = info.get('code')
                if not native:
                    continue
                key = _precision_key(native)
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details):
            return config
        items = symbol_details.get('data') or []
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


    def get_tickers(self, delay=-1):
        # CoinGecko-style ticker feed (/public/contracts) — bid/ask/volumes.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(), "",
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_contracts_gecko({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.TICKER,
                    self._cache_key(),
                    "", response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """24hr tickers in the unified schema.

        The gecko feed has no open/change fields — ``fluctuation`` (24h
        percent) lives on the nav feed, so the two are merged per symbol and
        ``openPrice``/``priceChange`` are derived from last + percent.
        ``tickerId`` is 'BTC_USDT' — clean_symbol unifies it to BTCUSDT.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            nav = {}
            details = self.get_symbol_details(999)
            if self.is_success(details) and isinstance(details, dict):
                for item in details.get('data') or []:
                    code = str(item.get('code', '')).upper()
                    if code:
                        nav[code] = item
            normalized = []
            for r in records:
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('tickerId', 'symbol', 'contractCode'),
                    quote_vol_keys=('targetVolume', 'quoteVolume', 'qv'),
                )
                if not rec:
                    continue
                n = nav.get(rec.get('symbol', ''))
                if n:
                    try:
                        last = float(rec.get('lastPrice') or 0)
                        fluc = float(n.get('fluctuation', 0) or 0)
                        rec['priceChangePercent'] = fluc
                        if last and fluc != -100:
                            open_price = last / (1 + fluc / 100)
                            rec['openPrice'] = open_price
                            rec['priceChange'] = last - open_price
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass
                # Inverse USD and linear USDT/USDC use different contract types.
                native = r.get('tickerId')
                if native and r.get('productType') == 'perpetual':
                    kind = '1' if self.reformat_symbol(native).endswith('usd') else '0'
                    if str(r.get('contractType')) == kind:
                        self._attach_ticker_funding(
                            rec, r.get('nextFundingRate'),
                            r.get('nextFundingRateTimestamp'), r.get('markPrice'))
                normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_funding_rate_normalize(self, symbol):
        """Match the next rate, not the already settled fundingRate."""
        try:
            code = self.reformat_symbol(symbol)
            # USD contracts are inverse; USDT and USDC are linear.
            contract_type = '1' if code.endswith('usd') else '0'
            response = self.session_unauth.get_contracts_gecko({})
            if not self.is_success(response):
                raise ValueError(response)
            for row in response['data']:
                if (not isinstance(row, dict)
                        or self.reformat_symbol(row.get('tickerId')) != code
                        or row.get('productType') != 'perpetual'
                        or str(row.get('contractType')) != contract_type):
                    continue
                rate = float(row['nextFundingRate'])
                if not isfinite(rate):
                    return self.error_message
                return {
                    'funding_rate': rate,
                    'next_funding_time': self._next_funding_ms(row.get('nextFundingRateTimestamp')),
                    'mark_price': self._as_float(row.get('markPrice')),
                }
            return self.error_message
        except Exception as e:
            self.log_error(e)
            return self.error_message

    def get_klines(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        symbol = self.reformat_symbol(symbol)
        try:
            kline = _TIMEFRAME_MAP.get(timeframe)
            if kline is None:
                raise Exception(
                    f"Unsupported timeframe: {timeframe} "
                    f"(Hotcoin perpetual has no monthly candles)")
            params = {
                'contractCode': symbol,
                'kline': kline,
                'size': min(int(limit), 2000),
            }
            start_ms = self._to_ms(start_time)
            if start_ms:
                params['since'] = start_ms
            # end_time is not honoured server-side — get_kline_normalize
            # trims client-side.
            response = self.session_unauth.get_candles(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        # Candle rows are [ts_ms, LOW, HIGH, OPEN, CLOSE, vol(contracts),
        # quote_amount] ascending — note the non-standard l/h/o/c order
        # (live-verified), remapped to the unified o/h/l/c below.
        symbol = self.reformat_symbol(symbol)
        try:
            response = self.get_klines(symbol, timeframe, start_time, end_time, limit)
            if not self.is_success(response):
                return self.error_message
            end_ms = self._to_ms(end_time)
            normalized = []
            for candle in response.get('data') or []:
                try:
                    ts = int(candle[0])
                    if end_ms and ts > end_ms:
                        continue
                    normalized.append([
                        ts,
                        float(candle[3]),  # open
                        float(candle[2]),  # high
                        float(candle[1]),  # low
                        float(candle[4]),  # close
                        float(candle[5]),  # volume (contracts)
                        float(candle[6]) if len(candle) > 6 else 0.0,  # quote volume
                        0,  # trade count not provided by the platform
                    ])
                except (IndexError, ValueError, TypeError):
                    continue
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    # ── Account & positions ───────────────────────────────────────────────────

    def get_account_wallet(self, delay=-1):
        # Bare LIST of per-currency perpetual assets: {currencyCode,
        # availableBalance, frozenBalance, positionAccountRights, orderMargin,
        # realizedSurplus, unRealizedSurplus, bizType}.
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.WALLET,
                self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account_assets({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.WALLET,
                    self._cache_key(),
                    self._user_key(''), response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_balance(self, token, delay=-1):
        """(equity, available) for one currency in the perpetual wallet."""
        try:
            wallet = self.get_account_wallet(delay)
            if not isinstance(wallet, list):
                return 0, 0
            token = str(token).upper()
            for row in wallet:
                if not isinstance(row, dict):
                    continue
                if str(row.get('currencyCode', '')).upper() == token:
                    equity = float(row.get('positionAccountRights', 0) or 0)
                    available = float(row.get('availableBalance', 0) or 0)
                    return equity, available
            return 0, 0
        except Exception as e:
            return self.log_error(e)

    def my_position(self, delay=-1):
        # GET /position/list-all — bare list of position rows across all
        # contracts: {contractCode, side long|short, amount (contracts),
        # price (avg open), markPrice, unRealizedSurplus, lever, type
        # 0 cross/1 isolated, size (position value), liqudatePrice (sic), ...}
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.MY_POSITION,
                self._cache_key(), self._user_key(''),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_all_positions({})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.MY_POSITION,
                    self._cache_key(),
                    self._user_key(''), response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def my_position_normalize(self, delay=-1):
        """Open positions in the unified nexrade position schema.

        ``size`` is integer CONTRACTS (not base units). Margin mode is the
        int ``type`` field (0 cross / 1 isolated) and the liquidation field
        carries the exchange's own 'liqudatePrice' typo — both are mapped
        explicitly below. Zero-amount rows are dropped by skip_zero.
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
                        symbol_keys=('contractCode', 'symbol'),
                        size_keys=('amount',),
                        side_map={'long': 'long', 'short': 'short'},
                        entry_keys=('price',),
                        mark_keys=('markPrice',),
                        pnl_keys=('unRealizedSurplus',),
                        liq_keys=('liqudatePrice', 'liquidatePrice', 'liquidationPrice'),
                        notional_keys=('size', 'positionValue'),
                        margin_mode_keys=('type',),
                        margin_mode_map={0: 'cross', 1: 'isolated',
                                         '0': 'cross', '1': 'isolated'},
                        leverage_keys=('lever',),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    # ── Orders ────────────────────────────────────────────────────────────────

    def place_order(self, symbol, size, price, side, reduce,
                    force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        """Place a contract order. Returns the bare ack ``{"id": "..."}``.

        ``size`` is INTEGER CONTRACTS (base-units callers must divide by
        ``get_precision()[symbol]['unitAmount']`` first). ``side`` accepts
        'BUY'/'SELL' (mapped with ``reduce`` to the detailSide enum) or a
        native detailSide string directly. ``force='post_only'`` sets
        beMaker=1; ``force='ioc'`` sets ioc=1. ``clientOid`` and
        ``marginMode`` are ignored — the platform has no client order ids,
        and margin type is a position config (see ``set_leverage``).
        """
        try:
            symbol = self.reformat_symbol(symbol)
            detail_side = self._detail_side(side, reduce)
            amount = int(float(size))
            if amount < 1:
                # amount is integer contracts — anything below one contract
                # is un-placeable; don't spin in the order loops.
                return self.skip_message
            body = {
                'type': 11 if str(orderType).lower() == 'market' else 10,
                'side': detail_side,
                'amount': amount,
            }
            if body['type'] == 10:
                body['price'] = common.float_to_str(price)
            f = str(force or '').lower()
            if f == 'post_only':
                body['beMaker'] = 1
            elif f == 'ioc':
                body['ioc'] = 1
            response = self.session_auth.place_order(
                {'contractCode': symbol, 'body': body})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        """Bare order dict: {id, status (int: 0/1/2/-1), amount, dealAmount,
        avgPrice, price, detailSide, systemType, reason, createdDate, ...}."""
        symbol = self.reformat_symbol(symbol)
        if delay > 0 and orderId:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.ORDER_DETAIL,
                self._cache_key(), self._user_key(str(orderId)),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            if not orderId:
                # No clientOid support on this platform — id-only queries.
                raise Exception("Null Id — Hotcoin futures orders are id-only")
            response = self.session_auth.get_order(
                {'contractCode': symbol, 'id': orderId})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.ORDER_DETAIL,
                    self._cache_key(),
                    self._user_key(str(orderId)), response, 300,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order_detail(self, symbol, orderId, delay=-1):
        """Envelope-wrapped order detail incl. dealDetails[] (per-fill
        records), positionId and dualPosition flag."""
        symbol = self.reformat_symbol(symbol)
        try:
            response = self.session_auth.get_order_detail(
                {'contractCode': symbol, 'orderId': orderId})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        # Bare LIST of open order dicts for ONE symbol — the platform has no
        # all-symbol open-orders endpoint.
        symbol = self.reformat_symbol(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.PENDING_ORDERS,
                self._cache_key(), self._user_key(symbol),
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_open_orders({'contractCode': symbol})
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.PENDING_ORDERS,
                    self._cache_key(),
                    self._user_key(symbol), response, 30,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            if not orderId:
                raise Exception("Null Id — Hotcoin futures orders are id-only")
            symbol = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_order(
                {'contractCode': symbol, 'id': orderId})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol):
        """Cancel ALL open orders for one symbol (DELETE .../orders)."""
        try:
            symbol = self.reformat_symbol(symbol)
            response = self.session_auth.cancel_orders({'contractCode': symbol})
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_all_orders(self, symbols=None):
        """Account-wide cancel — BEST EFFORT.

        The platform has neither a global cancel-all nor an all-symbol
        open-orders endpoint (GET .../list is per-contract). Without an
        explicit ``symbols`` list, candidate symbols are derived from open
        positions plus the recent deal record; resting orders on a symbol in
        neither set would be missed.
        """
        try:
            if symbols is None:
                candidates = set()
                positions = self.session_auth.get_all_positions({})
                if isinstance(positions, list):
                    for p in positions:
                        if isinstance(p, dict) and p.get('contractCode'):
                            candidates.add(str(p['contractCode']).lower())
                deals = self.session_auth.get_deal_record({'page': 1, 'pageSize': 50})
                if self.is_success(deals) and isinstance(deals, dict):
                    rows = (deals.get('data') or {}).get('data') or []
                    for d in rows:
                        if isinstance(d, dict) and d.get('contractCode'):
                            candidates.add(str(d['contractCode']).lower())
            else:
                candidates = {self.reformat_symbol(s) for s in symbols}
            results = []
            for code in sorted(candidates):
                response = self.session_auth.cancel_orders({'contractCode': code})
                results.append(response)
            return results
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid, delay=0)
            status = self._order_status(order)
            if status in _TERMINAL_STATUSES:
                break
            cancel_status = self.cancel_order(symbol, orderid)
            if cancel_status == self.skip_message:
                break  # already filled/cancelled — nothing to do
            if cancel_status != self.error_message:
                # The cancel ack ({"code":200,"data":null}) is not terminal by
                # itself — keep polling until the order leaves the book.
                cancel_status = self.error_message
            sleep(1)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY',
                           orders_id=None, skip_price=0, all_order=None):
        """Cancel open orders on one side of one symbol.

        ``side`` is matched literally (the flip convention: closing a long
        means passing ``'SELL'``). The reduce flag is read from the order's
        own ``detailSide`` (``open_*`` / ``close_*`` prefix). Matching ids go
        out through the JSON-body batch-delete endpoint in chunks of 50.
        """
        symbol = self.reformat_symbol(symbol)
        skipNewOrder = False
        if orders_id is None:
            orders_id = []
        if all_order is None or all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if not orders_id:
            order_list = all_order if isinstance(all_order, list) else []
            want_side = str(side).upper()
            want_prefix = 'close' if reduce else 'open'
            for single_order in order_list:
                if not isinstance(single_order, dict):
                    continue
                detail_side = str(single_order.get('detailSide', '')).lower()
                if not detail_side.startswith(want_prefix):
                    continue
                ord_side = ('BUY' if detail_side in _BUY_SIDES
                            else 'SELL' if detail_side in _SELL_SIDES else '')
                if ord_side != want_side:
                    continue
                if float(single_order.get('price', 0) or 0) == skip_price:
                    continue
                oid = single_order.get('id')
                if oid is not None:
                    orders_id.append(oid)
        if orders_id:
            for i in range(0, len(orders_id), 50):
                self.session_auth.batch_cancel_orders(
                    {'contractCode': symbol, 'body': orders_id[i:i + 50]})
            sleep(1)

    def set_leverage(self, symbol, leverage):
        """Leverage is PER-SIDE and bound to the margin type — read the
        current position config (0 cross / 1 isolated), then set both the
        long and the short side. Returns both acks."""
        try:
            code = self.reformat_symbol(symbol)
            lever = int(leverage)
            margin_type = 0
            configs = self.session_auth.get_position_configs({'contractCode': code})
            if isinstance(configs, dict) and configs.get('type') is not None:
                try:
                    margin_type = int(configs.get('type'))
                except (TypeError, ValueError):
                    margin_type = 0
            results = []
            for side in ('long', 'short'):
                response = self.session_auth.set_leverage({
                    'contractCode': code,
                    'body': {'type': margin_type, 'lever': lever, 'side': side},
                })
                if not self.is_success(response):
                    raise Exception(response)
                results.append(response)
            return results
        except Exception as e:
            return self.log_error(e)

    def modify_order(self, symbol, newPrice, newSize,
                     orderId=None, clientOid=None, newClientOid=None,
                     side=None, origQty=None):
        """No native amend endpoint — cancel + recreate.

        Returns the NEW order's place ack (``{"id": ...}``), so callers must
        track the new id (the fill loops below swap ``placeOrder`` over).
        The original order is fetched to recover ``detailSide``/``systemType``
        when ``side`` is not supplied; ``origQty`` skips part of that
        roundtrip. ``self.skip_message`` if the original is already gone
        (filled/cancelled) — nothing to replace.
        """
        try:
            if orderId is None:
                raise Exception("Null Id — Hotcoin futures orders are id-only")
            orderType = 'limit'
            if side is None:
                original = self.get_order(symbol, orderId)
                if not self.is_success(original) or not isinstance(original, dict) \
                        or 'id' not in original:
                    raise Exception(original)
                side = original.get('detailSide')
                if origQty is None:
                    origQty = original.get('amount')
                if newPrice is None:
                    newPrice = original.get('price')
                try:
                    if int(original.get('systemType', 10)) == 11:
                        orderType = 'market'
                except (TypeError, ValueError):
                    pass
                force = 'post_only' if original.get('mustMaker') == 1 else 'gtc'
            else:
                force = 'gtc'
            reduce = str(side).lower().startswith('close')
            cancel_result = self.cancel_order(symbol, orderId)
            if cancel_result == self.error_message:
                return self.error_message
            # skip_message here means the order was already terminal — the
            # replacement below is still attempted (cancel raced a fill only
            # if the fill left residual size, which the exchange rejects
            # itself; place_order failures route through log_error).
            return self.place_order(
                symbol,
                newSize if newSize else origQty,
                newPrice, side, reduce,
                force=force, orderType=orderType,
            )
        except Exception as e:
            return self.log_error(e)

    # ── Position lifecycle helpers ────────────────────────────────────────────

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

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('id'))
            status = self._order_status(orderStatus)
            if status in _ACTIVE_STATUSES:
                break
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('id'))
            status = self._order_status(orderStatus)
            if status in _ACTIVE_STATUSES:
                break
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool,
                        price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        time_in_force = 'post_only'
        is_ask = reduce if is_long else not reduce
        orderType = 'limit'
        if is_market:
            is_ask = not is_ask
            time_in_force = "gtc"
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
        """Normalize a Hotcoin order response to the unified dict.

        Input:  place ack {"id"} or bare order row {"id", "status" int,
                "avgPrice", "price", "dealAmount", ...}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        if "id" not in raw:
            return None
        return {
            "orderId": raw.get("id"),
            "avgPrice": raw.get("avgPrice"),
            "status": raw.get("status"),
        }

    def open_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "BUY" if is_long else "SELL"
        reduce = False
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.09)
            if placeOrder == self.skip_message:
                return self.skip_message
            orderStatus = self.get_order(symbol, placeOrder.get('id'), delay=0)
            status = self._order_status(orderStatus)
            if status == _FILLED_STATUS:
                return orderStatus
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                continue
            elif status is None:
                continue
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.05)
                continue
            if float(tempPrice) != float(orderStatus.get('price', 0) or 0):
                replaceOrder = self.modify_order(
                    symbol,
                    common.float_to_str(tempPrice),
                    None,
                    placeOrder.get('id'),
                    None,
                    side=side,
                    origQty=qty,
                )
                if replaceOrder == self.skip_message:
                    return orderStatus
                # Cancel+recreate mints a NEW order id — track it.
                if isinstance(replaceOrder, dict) and replaceOrder.get('id'):
                    placeOrder = replaceOrder

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "SELL" if is_long else "BUY"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, placeOrder.get('id'), delay=0)
            status = self._order_status(orderStatus)
            if status == _FILLED_STATUS:
                break
            elif status == _CANCELLED_STATUS:
                placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                continue
            elif status is None:
                continue
            tempPrice = self.get_price(symbol, is_ask)
            if tempPrice == 0:
                sleep(0.4)
                continue
            if float(tempPrice) != float(orderStatus.get('price', 0) or 0):
                replaceOrder = self.modify_order(
                    symbol,
                    common.float_to_str(tempPrice),
                    None,
                    placeOrder.get('id'),
                    None,
                    side=side,
                    origQty=qty,
                )
                if replaceOrder == self.skip_message:
                    return orderStatus
                # Cancel+recreate mints a NEW order id — track it.
                if isinstance(replaceOrder, dict) and replaceOrder.get('id'):
                    placeOrder = replaceOrder
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None,
                                limit=100, delay=-1):
        """Trade (deal) record — per-fill history with realized profit.

        Envelope ``data``: {data: [{contractCode, amount, price, size,
        profit, fee, detailSide, makerTaker, orderId, createDate string}],
        pageNum, pageSize, totalCount}. The platform has no closed-position
        PnL feed; ``profit`` per deal is the closest equivalent.
        """
        cache_key = self._user_key(symbol or '')
        if delay > 0:
            cacheDict = self.redis_cache.get_data(
                self.redis_cache.HISTORICAL_POSITION,
                self._cache_key(), cache_key,
            )
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'page': 1, 'pageSize': min(int(limit), 100)}
            if symbol:
                params['contractCode'] = self.reformat_symbol(symbol)
            start_ms = self._to_ms(startTime)
            end_ms = self._to_ms(endTime)
            if start_ms:
                params['startDate'] = start_ms
            if end_ms:
                params['endDate'] = end_ms
            response = self.session_auth.get_deal_record(params)
            if self.is_success(response):
                self.redis_cache.save_data(
                    self.redis_cache.HISTORICAL_POSITION,
                    self._cache_key(),
                    cache_key, response, 9999,
                )
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

HotcoinFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO