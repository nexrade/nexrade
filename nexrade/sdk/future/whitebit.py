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
from nexrade.api.whitebit.v4.future import WhiteBitFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_OPEN_STATUSES = ('NEW', 'OPEN', 'PARTIALLY_FILLED', 'FILLED', 'PARTIALLY FILLED')
_DEAD_STATUSES = ('CANCELLED', 'CANCELED', 'REJECTED', 'EXPIRED')

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '8h': '8h', '12h': '12h',
    '1d': '1d', '1w': '1w', '1M': '1M',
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
    'quantity_type': 'unit',  # order size is base-asset units
    'contract_size_field': None,  # sizes are already base units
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
        'incorrect amount': (INVALID_SIZE, TRADE_ERROR),
        'is less than': (OPERATION_FAILED, TRADE_ERROR),
        'less than min amount': (INVALID_SIZE, TRADE_ERROR),
        'Market is disabled': (NOT_SUPPORTED, TRADE_ERROR),
        'Market is not available': (OPERATION_FAILED, TRADE_ERROR),
        'Not enough balance': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'not found': (OPERATION_FAILED, TRADE_ERROR),
        'Null Id and Oid': (OPERATION_FAILED, TRADE_ERROR),
        'Total': (OPERATION_FAILED, TRADE_ERROR),
    },
}

class WhiteBitFutureSdk(Base):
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
        self.session_unauth = WhiteBitFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = WhiteBitFutureApi(self.api_key, self.secret, "", self.timeout, proxies=self.proxies, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

    def reformat_symbol(self, symbol):
        if not symbol:
            return symbol
        if '_' in symbol:
            return symbol
        m = re.match(r'^(.+?)(USDT|USDC)$', symbol)
        if m:
            return f"{m.group(1)}_PERP"
        return symbol

    def unformat_symbol(self, symbol):
        """``BTC_PERP`` -> ``BTCUSDT`` — inverse of :meth:`reformat_symbol`.

        Strips the ``_PERP``/``-PERP`` tail and separators, then lands on the
        canonical caller form: a plain ``USD`` tail gains a ``T``, and a bare
        base (WhiteBit perps are USDT-margined) gains ``USDT``. Idempotent on
        already-canonical input (BTCUSDT passes through). Kept equal to
        ``get_precision``'s key derivation so position symbols and precision
        keys cannot drift apart.
        """
        s = str(symbol or '').upper()
        for suffix in ('_PERP', '-PERP'):
            if s.endswith(suffix):
                s = s[:-len(suffix)]
                break
        s = s.replace('_', '').replace('-', '')
        if s.endswith('USD'):
            s += 'T'
        elif not s.endswith(('USDT', 'USDC')):
            s += 'USDT'
        return s

    def is_success(self, json):
        if not isinstance(json, (dict, list)):
            return False
        if isinstance(json, list):
            return True
        if 'success' in json:
            return bool(json['success'])
        if json.get('error'):
            return False
        if 'code' in json and 'message' in json:
            return False
        if 'errors' in json:
            return False
        if 'errorCode' in json:
            return False
        if 'status' in json and isinstance(json['status'], int) and json['status'] != 200:
            return False
        return True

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
#             err_str = str(error)
#             if "Not enough balance" in err_str:
#                 return self.skip_message
#             if "less than min amount" in err_str:
#                 return self.skip_message
#             if "is less than" in err_str and "Total" in err_str:
#                 return self.skip_message
#             if "Market is not available" in err_str:
#                 return self.skip_message
#             if "Market is disabled" in err_str:
#                 return self.skip_message
#             if "incorrect amount" in err_str.lower():
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "not found" in err:
#                 return self.skip_message
#             if "Null Id and Oid" in str(error):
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
            params = {}
            response = self.session_auth.get_open_positions(params)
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

        WhiteBit's ``positions/open`` rows look like::

            {"positionId": 479975679, "market": "BTC_PERP",
             "openDate": 1741941025.31, "modifyDate": 1741941025.31,
             "amount": "0.001", "basePrice": "82498.7",
             "liquidationPrice": "70177.2", "pnl": "0", "pnlPercent": "0.00",
             "margin": "4.2", "freeMargin": "9.9", "funding": "0"}

        Two field choices are deliberate:

        * ``margin`` is the COLLATERAL posted, not the position's notional
          value — using it as notional understates a levered position by the
          leverage factor (4.2 vs a real 82.50 on the sample above). WhiteBit
          publishes no notional field at all, so it is derived as
          ``|amount| * basePrice``.
        * ``openDate``/``modifyDate`` are float SECONDS, not the millisecond
          keys the shared helper looks for by default, so they are named
          explicitly (the helper handles the seconds→ms scaling).

        ``amount`` is signed, so the side is inferred from its sign; there is
        no explicit side field. There is no mark price on this endpoint.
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
                        symbol_keys=('market',),
                        symbol_fn=self.unformat_symbol,
                        size_keys=('amount',),
                        entry_keys=('basePrice',),
                        mark_keys=(),  # not present on WhiteBit positions
                        liq_keys=('liquidationPrice', 'liquidation_price'),
                        pnl_keys=('pnl', 'unrealizedPnl'),
                        notional_keys=(),  # derived below — `margin` is collateral
                        ts_keys=('modifyDate', 'openDate'),
                    )
                    if not rec:
                        continue
                    # WhiteBit reports no notional; derive it from size x entry
                    # so cross-exchange position sizing stays comparable.
                    if not rec.get('notional'):
                        try:
                            rec['notional'] = abs(float(rec.get('contracts') or 0)) * \
                                float(rec.get('entryPrice') or 0)
                        except (TypeError, ValueError):
                            pass
                    out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'limit': limit}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            raw_bids = response.get('bids', [])
            raw_asks = response.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol, is_ask=True, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                asks = response.get('asks') or []
                bids = response.get('bids') or []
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
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0, 0
                if float(cacheDict['value']['bid']) >= float(cacheDict['value']['ask']):
                    return 0, 0
                return float(cacheDict['value']['bid']), float(cacheDict['value']['ask'])
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'limit': 1}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                asks = response.get('asks') or []
                bids = response.get('bids') or []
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

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol}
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
        Whitebit Futures returns a list of trades with fields
        {id, price, base_volume, trade_timestamp, type}. `type`='buy'/'sell'.

        Returns:
            List of dicts: [{'price': float, 'quantity': float,
                           'timestamp': int, 'is_buyer_maker': bool}, ...]
        """
        try:
            response = self.get_market_trades(symbol, limit)
            if not self.is_success(response):
                return []
            trades = self.unwrap_trades_response(response)
            if not isinstance(trades, list):
                return []

            normalized = []
            for trade in trades:
                try:
                    is_buyer_maker = None
                    type_ = trade.get('type')
                    if isinstance(type_, str):
                        is_buyer_maker = (type_.lower() == 'sell')

                    timestamp = float(trade.get('trade_timestamp', trade.get('time', trade.get('timestamp', 0))))
                    if timestamp > 0 and timestamp < 10000000000:
                        timestamp = timestamp * 1000

                    normalized.append({
                        'price': float(trade.get('price', trade.get('p', 0))),
                        'quantity': float(trade.get('base_volume', trade.get('qty',
                                      trade.get('quantity', trade.get('size', trade.get('amount', 0)))))),
                        'timestamp': int(timestamp),
                        'is_buyer_maker': is_buyer_maker if is_buyer_maker is not None else False
                    })
                except (KeyError, ValueError, TypeError):
                    continue

            return normalized

        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol, 'limit': 1}
            response = self.session_unauth.get_funding_history(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Read the current funding quote from the futures market board."""
        try:
            native = self.reformat_symbol(symbol)
            raw = self.get_tickers()
            if not isinstance(raw, dict) or not self.is_success(raw):
                return self.error_message
            for item in raw.get('result') or []:
                if not isinstance(item, dict) or item.get('ticker_id') != native:
                    continue
                if item.get('funding_rate') in (None, ''):
                    return self.error_message
                return {
                    'funding_rate': float(item['funding_rate']),
                    'next_funding_time': self._next_funding_ms(item.get('next_funding_rate_timestamp')),
                    'mark_price': self._as_float(item.get('mark_price')),
                }
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='cross', clientOid=None, is_hedge=None):
        """Place a collateral (futures) order.

        ``positionSide`` is documented as "Yes, when hedge mode enabled" and
        takes LONG / SHORT / BOTH, so it is sent only when hedging; sending a
        LONG/SHORT leg on a one-way account is rejected with error 114
        ("Order's position side does not match user's setting").

        There is deliberately no ``reduceOnly`` flag. It appears nowhere in
        WhiteBit's API docs (0 hits across the whole docs repo). One-way mode
        is the documented default, where a SELL simply reduces an existing
        long — the closing intent is carried by the side, not a flag. An
        unsupported field risks a validation rejection on every close, so
        ``reduce`` only influences the hedge-mode leg.
        """
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            side = side.lower()
            if clientOid is None:
                prefix = 'MARKET' if orderType.lower() == 'market' else 'LIMIT'
                clientOid = prefix + re.sub(r'[^0-9a-zA-Z_-]', '', symbol) + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market': re_symbol,
                'side': side,
                'amount': common.float_to_str(size),
                'clientOrderId': clientOid,
            }
            if hedged:
                # Closing keeps the leg it closes: a SELL that reduces a long
                # still belongs to the LONG leg.
                is_long_leg = (side == 'buy') != reduce
                params['positionSide'] = 'LONG' if is_long_leg else 'SHORT'
            if orderType.lower() == 'market':
                response = self.session_auth.place_market_order(params)
            else:
                params['price'] = common.float_to_str(price)
                if force == 'post_only':
                    params['postOnly'] = True
                elif force == 'ioc':
                    params['ioc'] = True
                response = self.session_auth.place_limit_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_order(self, symbol, orderId=None, clientOid=None, delay=-1):
        if delay > 0:
            if orderId is not None or clientOid is not None:
                cacheDict = self.redis_cache.get_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid))
                if self._is_cache_valid(cacheDict, delay):
                    return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            target_id = str(orderId) if orderId is not None else None
            target_oid = str(clientOid) if clientOid is not None else None
            if target_id is None and target_oid is None:
                raise Exception("Null Id and Oid")

            def _match(o):
                if not isinstance(o, dict):
                    return False
                if target_id is not None and str(o.get('orderId', o.get('id', ''))) == target_id:
                    return True
                if target_oid is not None and str(o.get('clientOrderId', '')) == target_oid:
                    return True
                return False

            # Active orders first: /api/v4/orders returns a flat list of open orders.
            active = self.session_auth.get_open_orders({'market': re_symbol})
            if isinstance(active, list):
                for o in active:
                    if _match(o):
                        self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), o, 300)
                        return o

            # Fall back to executed history: object keyed by market -> list of orders.
            history = self.session_auth.get_order_history({'market': re_symbol})
            if isinstance(history, dict):
                for _market, orders in history.items():
                    if not isinstance(orders, list):
                        continue
                    for o in orders:
                        if _match(o):
                            self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), o, 300)
                            return o
            raise Exception(active if not self.is_success(active) else history)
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
                params['market'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol, response, 30)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_order(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'market': re_symbol}
            if orderId is not None:
                params['orderId'] = int(orderId) if str(orderId).isdigit() else orderId
            elif clientOid is not None:
                params['clientOrderId'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            ids = orderId if orderId else clientOid
            if not ids:
                pending = self.get_pending_orders(symbol=symbol)
                if not self.is_success(pending):
                    raise Exception("Null Id and Oid")
                order_list = pending if isinstance(pending, list) else []
                ids = [o.get('orderId') for o in order_list if isinstance(o, dict) and o.get('orderId')]
            for oid in ids:
                self.cancel_order(symbol, orderId=oid)
            return {"success": True}
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {'leverage': int(leverage)}
            response = self.session_auth.set_leverage(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_markets()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.TICKER, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_unauth.get_futures_markets()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        WhiteBit "/api/v4/public/futures" returns a plain list of market
        dicts (no envelope). Symbols are like BTC_PERP; the shared helper
        strips _ via clean_symbol so the unified symbol is BTCPERP
        (WhiteBit futures use this naming natively). change_percent is the
        24h percent change (already in percent units), change is the
        absolute change, and volume_quote is the quote-volume.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                nexrade.utils.normalize._UNIFIED_TICKER_KEYS.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol', 'name', 'ticker_id'),
                    last_keys=('lastPrice', 'last_price', 'last', 'price'),
                    bid_keys=('bidPrice', 'bid', 'bestBidPrice'),
                    ask_keys=('askPrice', 'ask', 'bestAskPrice'),
                    open_keys=('openPrice', 'open_price', 'open'),
                    high_keys=('highPrice', 'high_price', 'high'),
                    low_keys=('lowPrice', 'low_price', 'low'),
                    vol_keys=('volume', 'vol', 'stock_volume', 'base_volume'),
                    quote_vol_keys=('quoteVolume', 'volume_quote', 'money_volume',
                                    'quote_volume', 'amount', 'qv'),
                    change_keys=('priceChange', 'change'),
                    change_pct_keys=('priceChangePercent', 'change_percent',
                                     'changePct'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                if rec:
                    self._attach_ticker_funding(
                        rec, r.get('funding_rate'),
                        r.get('next_funding_rate_timestamp'), r.get('mark_price'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)
            params = {
                'market': re_symbol,
                'interval': timeframe,
                'limit': int(limit),
            }
            if start_ms:
                params['start'] = int(start_ms / 1000)
            if end_ms:
                params['end'] = int(end_ms / 1000)
            response = self.session_unauth.get_kline(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_kline_normalize(self, symbol, timeframe='1m', start_time=None, end_time=None, limit=200):
        try:
            if timeframe not in _TIMEFRAME_MAP:
                return self.error_message
            start_ms = self._to_ms(start_time)
            end_ms = self._to_ms(end_time)

            re_symbol = self.reformat_symbol(symbol)
            params = {
                'market': re_symbol,
                'interval': timeframe,
                'limit': int(limit),
            }
            if start_ms:
                params['start'] = int(start_ms / 1000)
            if end_ms:
                params['end'] = int(end_ms / 1000)
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            if isinstance(response, list):
                candles = response
            elif isinstance(response, dict):
                candles = response.get('result', []) or []
            else:
                candles = []
            normalized = []
            for c in candles:
                if not c or len(c) < 6:
                    continue
                ts = int(c[0])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[3]),
                    float(c[4]),
                    float(c[2]),
                    float(c[5]),
                    float(c[6]) if len(c) > 6 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Tradeable futures markets keyed by the canonical symbol.

        Keys are derived from the native market name: strip the ``_PERP``
        tail and separators; a plain ``USD`` tail becomes ``USDT`` so the
        key lands on the canonical caller form (BTCUSDT), which
        ``reformat_symbol`` maps back to the native name.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return self.unformat_symbol(native)

        def _process_symbol_info(info):
            stock_prec = info.get('stockPrec', 0)
            money_prec = info.get('moneyPrec', 0)
            try:
                qty_precision = int(stock_prec)
            except Exception:
                qty_precision = 0
            try:
                price_precision = int(money_prec)
            except Exception:
                price_precision = 0
            min_amount = float(info.get('minAmount', 0) or 0)
            min_total = float(info.get('minTotal', 0) or 0)
            max_amount = info.get('maxTotal') or info.get('maxAmount')
            try:
                max_amount = float(max_amount) if max_amount else None
            except Exception:
                max_amount = None
            min_step_qty = 10 ** -qty_precision
            min_step_price = 10 ** -price_precision
            return {
                'pricePrecision': price_precision,
                'qtyPrecision': qty_precision,
                'minStepPrice': min_step_price,
                'minStepQty': min_step_qty,
                'sizeMultiplier': min_step_qty,
                'mintradeUSDT': min_total if min_total > 0 else 5.05,
                'minLever': 1,
                'maxLever': 100,
                'maxtradingQty': max_amount,
                'minQty': min_amount,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if not info.get('tradesEnabled', True):
                    continue
                native = info.get('name') or info.get('ticker_id')
                if not native:
                    continue
                if info.get('type') != 'futures':
                    continue
                key = _precision_key(native)
                if not key:
                    continue
                try:
                    yield key, native, _process_symbol_info(info)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not self.is_success(symbol_details):
            return config
        items = symbol_details if isinstance(symbol_details, list) else symbol_details.get('result', [])
        if symbol is None:
            for key, _native, entry in _entries():
                config[key] = entry
            return config
        wanted = _precision_key(symbol)
        for key, _native, entry in _entries():
            if key == wanted or str(symbol).upper() == key:
                config[wanted] = entry
                return config
        # The canonical caller form can differ from the derived key (e.g.
        # BTCUSDT vs the exchange-native BTC_PERP) — fall back to native
        # equality via the SDK's own symbol reformatting.
        reformat = self.reformat_symbol
        wanted_native = reformat(wanted)
        for key, native, entry in _entries():
            if reformat(str(native).upper()) == wanted_native:
                config[wanted] = entry
                return config
        cache_dict = self.redis_cache.get_data(
            self.redis_cache.PRECISIONS, self._cache_key(), wanted)
        if cache_dict:
            config[wanted] = cache_dict['value']
        return config  # Return empty dict if symbol not found


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_collateral_balance_summary()
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''), response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def loop_cancel(self, symbol, orderid):
        cancel_status = self.error_message
        while cancel_status == self.error_message:
            order = self.get_order(symbol, orderid)
            if self.is_success(order):
                status = (order.get('status') if isinstance(order, dict) else '') or ''
                if status.upper() in ['CANCELLED', 'CANCELED', 'FILLED', 'EXPIRED']:
                    break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self):
        try:
            result_cancel = self.session_auth.cancel_all_orders({'type': ['futures']})
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        """Cancel open orders on one side.

        ``side`` is matched literally (the flip convention): closing a long
        means passing ``'SELL'``.

        Reduce intent can only be inferred in HEDGE mode, where an order whose
        ``positionSide`` opposes its ``side`` is a close. In one-way mode
        WhiteBit reports ``positionSide`` as ``BOTH`` on every order, so there
        is nothing to distinguish an opening order from a closing one — the
        reduce filter is skipped rather than applied, because applying it
        would match nothing and silently cancel none of the caller's orders.
        """
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if orders_id == [] or orders_id is None:
            orders_id = []
            order_list = all_order if isinstance(all_order, list) else []
            for single_order in order_list:
                if single_order.get('market') != re_symbol:
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                position_side = str(single_order.get('positionSide') or 'BOTH').upper()
                if position_side in ('LONG', 'SHORT'):
                    # Hedge mode: an order reduces when its side opposes its leg.
                    order_reduce = (position_side == 'SHORT' if side.upper() == 'BUY'
                                    else position_side == 'LONG')
                    if order_reduce != reduce:
                        continue
                # else one-way ('BOTH'): not distinguishable, so don't filter.
                if float(single_order.get('price') or 0) == skip_price:
                    continue
                orders_id.append(single_order.get('orderId'))
        if orders_id:
            for oid in orders_id:
                self.cancel_order(symbol, oid)
            sleep(1)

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
            sleep(1)
        return placeOrder

    def open_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = (orderStatus.get('status') or '').upper()
                if status in _OPEN_STATUSES:
                    break
                elif status in _DEAD_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "sell" if is_long else "buy"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = (orderStatus.get('status') or '').upper()
                if status in _OPEN_STATUSES:
                    break
                elif status in _DEAD_STATUSES:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None, reduce=False, force='gtc'):
        try:
            current = self.get_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(current):
                return self.error_message
            side = (current.get('side') or 'buy').lower()
            cancel_resp = self.cancel_order(symbol, orderId=orderId, clientOid=clientOid)
            if not self.is_success(cancel_resp) and cancel_resp != self.skip_message:
                return self.error_message
            response = self.place_order(symbol, newSize, newPrice, side, reduce, force, orderType='limit', clientOid=newClientOid)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def loop_order_fill(self, symbol: str, qty: float, side: str, reduce: bool, price_precision: int, is_long: bool, is_market=True):
        placeOrder = self.error_message
        currentPrice = 0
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
        """Normalize WhiteBit order response to unified dict.

        Input:  flat dict {orderId, price, status} (no wrapper)
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        if "orderId" not in raw:
            return None
        return {
            "orderId": raw.get("orderId"),
            "avgPrice": raw.get("price"),
            "status": raw.get("status"),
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
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = (orderStatus.get('status') or '').upper()
                if status == 'FILLED':
                    return orderStatus
                elif status in _DEAD_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus.get('price') or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder.get('orderId'), None, reduce=reduce, force=time_in_force)
                    if replaceOrder == self.skip_message:
                        return orderStatus
                    if self.is_success(replaceOrder):
                        placeOrder = replaceOrder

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
            orderStatus = self.get_order(symbol, placeOrder.get('orderId'))
            if self.is_success(orderStatus):
                status = (orderStatus.get('status') or '').upper()
                if status == 'FILLED':
                    break
                elif status in _DEAD_STATUSES:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus.get('price') or 0):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder.get('orderId'), None, reduce=reduce, force=time_in_force)
                    if replaceOrder == self.skip_message:
                        return orderStatus
                    if self.is_success(replaceOrder):
                        placeOrder = replaceOrder
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'limit': int(limit)}
            if symbol:
                params['market'] = self.reformat_symbol(symbol)
            if startTime:
                params['startDate'] = int(startTime)
            if endTime:
                params['endDate'] = int(endTime)
            response = self.session_auth.get_positions_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

WhiteBitFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO