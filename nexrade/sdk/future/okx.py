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
from nexrade.utils.parallel import run_parallel
from nexrade.sdk.errors import *

import re
import random
from nexrade.api.okx import OkxFutureApi
from nexrade.utils import common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1H', '2h': '2H', '4h': '4H', '6h': '6H', '12h': '12H',
    '1d': '1D', '1w': '1W', '1M': '1M',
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
    'contract_size_field': 'ctVal',  # base-asset units per contract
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
        '51008': (OPERATION_FAILED, TRADE_ERROR),
        '51020': (OPERATION_FAILED, TRADE_ERROR),
        '51400': (OPERATION_FAILED, TRADE_ERROR),
        '51401': (AUTHENTICATION, TRADE_ERROR),
        '51402': (OPERATION_FAILED, TRADE_ERROR),
        'insufficient': (INSUFFICIENT_FUNDS, TRADE_ERROR),
        'less than the minimum': (INVALID_COST, TRADE_ERROR),
        'no position to close': (POSITION_NOT_FOUND, TRADE_ERROR),
        'order not found': (ORDER_NOT_FOUND, CANCEL_ERROR),
        'position size is zero': (POSITION_NOT_FOUND, TRADE_ERROR),
    },
}

class OkxFutureSdk(Base):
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
        self.market_type = 'FUTURE'
        self.exchange = EXCHANGE
        self.redis_cache = resolve_cache(config)
        self.qtyPrecisions = {}
        self.session_unauth = OkxFutureApi("", "", "", self.timeout, scraping=self.scraping, save_header=self.save_header, testnet=self.testnet)
        self.session_auth = OkxFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies, save_header=self.save_header, testnet=self.testnet)
        if self.create_symbol_details:
            self.load_symbols()
        self.is_hedge_mode = config.get('is_hedge_mode', False)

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
#             if "insufficient" in err:
#                 return self.skip_message
#             if "51008" in str(error):
#                 return self.skip_message
#             if "51020" in str(error):
#                 return self.skip_message
#             if "51400" in str(error):
#                 return self.skip_message
#             if "no position to close" in err:
#                 return self.skip_message
#             if "position size is zero" in err:
#                 return self.skip_message
#             if "less than the minimum" in err:
#                 return self.skip_message
#         elif func in ('cancel_order', 'cancel_orders'):
#             err = str(error).lower()
#             if "order not found" in err:
#                 return self.skip_message
#             if "51400" in str(error):
#                 return self.skip_message
#             if "51401" in str(error):
#                 return self.skip_message
#             if "51402" in str(error):
#                 return self.skip_message
#         if self.debug == False:
#             sleep(random.randint(self.error_waiting, self.error_waiting * 2))
#         return self.error_message
    def reformat_symbol(self, symbol):
        """Map between canonical (``BTCUSDT``) and OKX native (``BTC-USDT-SWAP``).

        Recognizing the native form too — i.e. stripping the dash suffix so
        downstream normalizers land on ``BTCUSDT`` instead of the bogus
        ``BTCUSDTSWAP`` that ``clean_symbol`` would otherwise produce.
        """
        if not symbol:
            return symbol
        s = str(symbol).upper()
        if s.endswith('-SWAP'):
            # Native -> canonical (reverse mapping).
            return self.clean_symbol(s[:-len('-SWAP')])
        if '-' in s:
            return s
        return re.sub(r"(USDT|USDC|USD)$", r"-\1-SWAP", s)

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'instType': 'SWAP'}
            response = self.session_auth.get_positions(params)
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
                    # OKX: instId is ``BTC-USDT-SWAP``; ``pos`` is signed;
                    # ``posSide`` is net/long/short; ``mgnMode`` is the string
                    # 'cross' or 'isolated'.
                    # Pre-convert instId to canonical form so clean_symbol
                    # doesn't produce bogus "BTCUSDTSWAP".
                    raw_inst = r.get('instId', '')
                    if raw_inst:
                        r = {**r, 'instId': self.reformat_symbol(raw_inst)}
                    rec = self.normalize_position_record(
                        r,
                        symbol_keys=('instId',),
                        leverage_keys=('lever', 'leverage'),
                        liq_keys=('liqPx', 'liquidationPrice'),
                        notional_keys=('notionalUsd', 'notional', 'positionValue'),
                        ts_keys=('uTime', 'updateTime', 'timestamp'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': str(limit)}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'sz': str(limit)}
            response = self.session_unauth.get_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', [{}])[0]
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades(self, symbol, limit=100, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol, 'limit': str(limit)}
            response = self.session_unauth.get_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        OKX Futures wraps trades in `{'code': '0', 'data': [...]}`.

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
                    price = float(trade.get('price', trade.get('p', trade.get('px', 0))))
                    quantity = float(trade.get('qty', trade.get('quantity',
                                  trade.get('size', trade.get('amount', trade.get('sz', 0))))))
                    timestamp = int(trade.get('time', trade.get('timestamp',
                                  trade.get('ts', trade.get('T', 0)))))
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
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data', [{}])[0]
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
        except Exception as e:
            return self.log_error(e)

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
            params = {'instId': re_symbol}
            response = self.session_unauth.get_orderbook(params)
            if self.is_success(response):
                data = response.get('data', [{}])[0]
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

    def create_client_oid(self, symbol, is_custom=False, name_strategy="LOCKTR"):
        random_suffix = str(common.random_digits(10))
        if is_custom:
            return f"{name_strategy}{random_suffix}"
        cleaned = re.sub(r'[^0-9a-zA-Z]', '', symbol)
        return f"{cleaned}{random_suffix}"

    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit',
                    marginMode='cross', clientOid=None, is_hedge=None):
        try:
            hedged = self.is_hedge_mode if is_hedge is None else is_hedge
            re_symbol = self.reformat_symbol(symbol)
            ord_type = orderType.lower()
            if ord_type == 'limit' and force in ('post_only', 'fok', 'ioc'):
                ord_type = force

            if clientOid is None:
                clientOid = self.create_client_oid(symbol)

            params = {
                "instId": re_symbol,
                "tdMode": marginMode,
                "side": side.lower(),
                "ordType": ord_type,
                "sz": common.float_to_str(size),
                "clOrdId": clientOid,
            }
            if ord_type != 'market':
                params['px'] = common.float_to_str(price)

            if hedged:
                if reduce:
                    params['posSide'] = 'short' if side.lower() == 'buy' else 'long'
                else:
                    params['posSide'] = 'long' if side.lower() == 'buy' else 'short'
            # OKX has no native reduceOnly parameter; in net mode a SELL
            # reduces the long on its own, so the close intent rides on side.

            response = self.session_auth.place_order(params)
            if self.is_success(response):
                data = response.get('data', [])
                if data and data[0].get('sCode', '0') != '0':
                    raise Exception(response)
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
            params = {"instId": re_symbol}
            if orderId is not None:
                params['ordId'] = str(orderId)
            elif clientOid is not None:
                params['clOrdId'] = str(clientOid)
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
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP"}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            response = self.session_auth.get_open_orders(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), self._user_key(symbol), response, 30)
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
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=None, clientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            if orderId:
                params = [{"instId": re_symbol, "ordId": str(oid)} for oid in orderId]
            elif clientOid:
                params = [{"instId": re_symbol, "clOrdId": str(coid)} for coid in clientOid]
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.batch_cancel_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage, marginMode='cross', posSide=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "lever": str(leverage),
                "mgnMode": marginMode,
            }
            if posSide:
                params['posSide'] = posSide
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
            params = {"instType": "SWAP"}
            response = self.session_unauth.get_instruments(params)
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
            params = {"instType": "SWAP"}
            response = self.session_unauth.get_tickers(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_tickers_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        OKX swap tickers use ``instId`` like ``BTC-USDT-SWAP`` and short field
        names (``last``, ``bidPx``, ``askPx``, ``open24h``, ``high24h``,
        ``low24h``, ``vol24h``, ``volCcy24h``). The shared helper strips ``-``
        from symbols via ``clean_symbol`` and accepts the short keys via
        default candidate lists. Match the bulk funding feed by native instId
        before symbol cleanup; fundingTime is the upcoming settlement.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            def _funding():
                try:
                    response = self.session_unauth.get_funding_rate({'instId': 'ANY'})
                    if not self.is_success(response):
                        return {}
                    return {row['instId']: row for row in response.get('data') or []
                            if isinstance(row, dict) and isinstance(row.get('instId'), str)
                            and row['instId']}
                except Exception:
                    # A missing funding board must not suppress valid tickers.
                    return {}

            raw, funding = run_parallel(lambda: self.get_tickers(delay), _funding)
            records = self.unwrap_tickers_response(raw)
            normalized = []
            for r in records:
                if not isinstance(r, dict):
                    continue
                # Map native OKX form (BTC-USDT-SWAP) to canonical (BTCUSDT)
                # before the helper applies clean_symbol, which would otherwise
                # strip the dashes and produce "BTCUSDTSWAP".
                native = r.get('instId') or r.get('symbol')
                if native:
                    r = {**r, 'symbol': self.reformat_symbol(native)}
                rec = self.normalize_ticker_record(
                    r,
                    symbol_keys=('symbol',),
                    high_keys=('highPrice', 'high24h', 'high'),
                    low_keys=('lowPrice', 'low24h', 'low'),
                    # OKX SWAP tickers: vol24h is CONTRACTS, volCcy24h is
                    # the same volume in base-currency units (contracts x
                    # ctVal). Base volume is therefore volCcy24h; the quote
                    # turnover (USDT) is computed below as base units x
                    # price -- using vol24h understates it by the whole
                    # notional (e.g. OURAUSDT: 1031 contracts -> 50.1K
                    # USDT, not 1.0K).
                    vol_keys=('volume', 'volCcy24h', 'vol24h', 'v'),
                    quote_vol_keys=('quoteVolume', 'volCcy24h', 'vol24h', 'qv'),
                    ts_keys=('ts', 'timestamp', 't'),
                )
                if rec:
                    # volCcy24h is base-currency volume for derivatives, so
                    # turnover in quote terms = base units x last price.
                    try:
                        base_vol = float(r.get('volCcy24h') or 0)
                        last_px = float(rec.get('lastPrice') or 0)
                    except (TypeError, ValueError):
                        base_vol = last_px = 0.0
                    if base_vol > 0 and last_px > 0:
                        rec['quoteVolume'] = base_vol * last_px
                    quote = funding.get(native)
                    if quote:
                        self._attach_ticker_funding(
                            rec, quote.get('fundingRate'), quote.get('fundingTime'),
                            quote.get('markPx'))
                    normalized.append(rec)
            return normalized
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "bar": timeframe,
                "before": str(start_time),
                "after": str(end_time),
                "limit": str(limit),
            }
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
                "limit": str(limit),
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
                # OKX candle fields: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm].
                # vol (index 5) is raw contract count; volCcy (index 6) is the
                # base-currency amount. parse_ohlcv uses volCcy (index 6) as
                # "volume" for non-spot markets, matching the base-volume convention
                # every other exchange SDK in this repo uses for unified index 5.
                normalized.append([
                    ts,
                    float(c[1]),
                    float(c[2]),
                    float(c[3]),
                    float(c[4]),
                    float(c[6]) if len(c) > 6 else 0.0,
                    float(c[7]) if len(c) > 7 else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        """Fetch current funding rate for a USDT-margined swap.

        Returns raw API response::

            {"code": "0", "data": [{"fundingRate": "0.0001",
             "fundingTime": "...", "instId": "BTC-USDT-SWAP",
             "nextFundingRate": "...", "nextFundingTime": "..."}]}

        or ``error_message`` on failure.
        """
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'instId': re_symbol}
            response = self.session_unauth.get_funding_rate(params)
            if self.is_success(response):
                return response
            raise Exception(response)
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate_normalize(self, symbol):
        """Return normalized funding rate dict.

        Returns::

            {"funding_rate": 0.0001, "next_funding_time": 1700000000000,
             "mark_price": 0.0}

        or ``self.error_message`` on failure.
        """
        try:
            raw = self.get_funding_rate(symbol)
            if not self.is_success(raw):
                return self.error_message
            items = raw.get('data', [])
            if not items:
                return self.error_message
            item = items[0]
            if not isinstance(item, dict) or item.get('fundingRate') in (None, ''):
                return self.error_message
            return {
                'funding_rate': float(item['fundingRate']),
                # nextFundingTime is the following cycle, not this rate's settlement.
                'next_funding_time': self._next_funding_ms(item.get('fundingTime')),
                'mark_price': 0.0,
            }
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol=None, delay=999):
        """Live swaps keyed by the unified symbol (BTCUSDT — the native
        BTC-USDT-SWAP loses its suffix). ``instId`` inside the entry carries
        the native form to send back.

        Keys are the UNIFIED symbol form with no separators (BTCUSDT).
        Mirrors ``nexrade.sdk.future.mexc.get_precision``: ``symbol=None``
        returns every contract; a single symbol (BTCUSDT, btc_usdt or the
        native form) returns just that entry, falling back to the cached
        PRECISIONS record when the contract list has no match. Unknown
        symbols return ``{}``. ``delay`` is the freshness window for the
        contract list.
        """
        def _precision_key(native):
            return str(native or '').upper().replace('-SWAP', '').replace('-', '').replace('_', '')

        def _process_symbol_info(info, inst_id):
            tick_sz = info.get('tickSz') or '0'
            lot_sz = info.get('lotSz') or '0'
            min_sz = info.get('minSz') or '0'
            ct_val = info.get('ctVal') or '0'
            max_mkt_sz = info.get('maxMktSz') or '0'
            try:
                price_precision = common.get_precision_float(float(tick_sz)) if float(tick_sz) > 0 else 0
            except Exception:
                price_precision = 0
            try:
                qty_precision = common.get_precision_float(float(lot_sz)) if float(lot_sz) > 0 else 0
            except Exception:
                qty_precision = 0
            return {
                "instId": inst_id,
                "pricePrecision": price_precision,
                "qtyPrecision": qty_precision,
                "minStepPrice": float(tick_sz) if tick_sz else 0,
                "minStepQty": float(lot_sz) if lot_sz else 0,
                "sizeMultiplier": float(ct_val) * float(lot_sz) if ct_val and lot_sz and float(ct_val) > 0 and float(lot_sz) > 0 else 0,
                "mintradeUSDT": 5.0,
                "minLever": 1,
                "maxLever": int(float(info.get('lever') or 1)),
                "maxtradingQty": float(max_mkt_sz) if max_mkt_sz and max_mkt_sz != '0' else None,
                "ctVal": float(ct_val) if ct_val else 0,
                "minSz": float(min_sz) if min_sz else 0,
            }

        def _entries():
            for info in items:
                if not isinstance(info, dict):
                    continue
                if info.get('state') and info['state'] != 'live':
                    continue
                if info.get('instType') and info['instType'] != 'SWAP':
                    continue
                inst_id = info.get('instId') or ''
                key = _precision_key(inst_id)
                if not key:
                    continue
                try:
                    yield key, inst_id, _process_symbol_info(info, inst_id)
                except (TypeError, ValueError):
                    continue

        config = {}
        symbol_details = self.get_symbol_details(delay)
        if not isinstance(symbol_details, dict) or not self.is_success(symbol_details) \
                or not isinstance(symbol_details.get('data'), list):
            return config
        items = symbol_details['data']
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


    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            response = self.session_auth.get_account_balance()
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
                data = order.get('data', [{}])
                if data:
                    state = data[0].get('state')
                    if state in ('canceled', 'filled', 'mmp_canceled'):
                        break
            cancel_status = self.cancel_order(symbol, orderid)
            if self.is_success(cancel_status):
                break
            sleep(1)

    def cancel_all_orders(self):
        try:
            pending = self.get_pending_orders()
            if not self.is_success(pending):
                raise Exception(pending)
            orders = pending.get('data', [])
            batch_params = [
                {"instId": o['instId'], "ordId": o['ordId']}
                for o in orders if o.get('instId') and o.get('ordId')
            ]
            if not batch_params:
                return {"code": "0", "data": [], "msg": ""}
            results = []
            # OKX cancel-batch-orders accepts a JSON array of order objects,
            # max 20 per request (see docs-v5 Cancel multiple orders).
            for i in range(0, len(batch_params), 20):
                chunk = batch_params[i:i + 20]
                result_cancel = self.session_auth.batch_cancel_order(chunk)
                if self.is_success(result_cancel):
                    results.extend(result_cancel.get('data', []))
            return {"code": "0", "data": results, "msg": ""}
        except Exception as e:
            return self.log_error(e)

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', orders_id=[], skip_price=0, all_order={}):
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        re_symbol = self.reformat_symbol(symbol)
        if orders_id == [] or orders_id is None:
            orders_id = []
            for single_order in all_order.get('data', []):
                if single_order.get('instId') not in (symbol, re_symbol):
                    continue
                if single_order.get('side', '').upper() != side.upper():
                    continue
                pos_side = single_order.get('posSide', 'net')
                if pos_side in ('long', 'short'):
                    # Hedge mode: reduce intent is encoded in the leg.
                    is_buy = single_order.get('side', '').lower() == 'buy'
                    order_reduce = (pos_side == 'short' and is_buy) or (pos_side == 'long' and not is_buy)
                else:
                    # Net mode: OKX has no native reduceOnly flag, so the
                    # only signal is the side itself. A BUY opens / adds,
                    # a SELL closes / subtracts; the SDK cannot filter on
                    # `reduce` here. Leaving the order in place is the
                    # correct behavior - a SELL will close either way.
                    order_reduce = (single_order.get('side', '').upper() == 'SELL')
                if order_reduce != reduce:
                    continue
                px = single_order.get('px') or '0'
                if float(px) == skip_price:
                    continue
                orders_id.append(single_order['ordId'])
        if orders_id != []:
            self.cancel_orders(symbol, orders_id)
            sleep(0.5)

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

    def _extract_field(self, response, key, default=None):
        try:
            return response['data'][0].get(key, default)
        except Exception:
            return default

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            ord_id = self._extract_field(placeOrder, 'ordId')
            if ord_id is None:
                placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
                continue
            orderStatus = self.get_order(symbol, ord_id)
            if self.is_success(orderStatus):
                state = self._extract_field(orderStatus, 'state')
                if state in ('live', 'partially_filled', 'filled'):
                    break
                elif state in ('canceled', 'mmp_canceled'):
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
            ord_id = self._extract_field(placeOrder, 'ordId')
            if ord_id is None:
                placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
                continue
            orderStatus = self.get_order(symbol, ord_id)
            if self.is_success(orderStatus):
                state = self._extract_field(orderStatus, 'state')
                if state in ('live', 'partially_filled', 'filled'):
                    break
                elif state in ('canceled', 'mmp_canceled'):
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "instId": re_symbol,
                "newPx": str(newPrice),
                "newSz": str(newSize),
            }
            if orderId:
                params['ordId'] = str(orderId)
            elif clientOid:
                params['clOrdId'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            if newClientOid:
                params['reqId'] = str(newClientOid)
            response = self.session_auth.amend_order(params)
            if self.is_success(response):
                return response
            raise Exception(response)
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
        """Normalize OKX order response to unified dict.

        Input:  raw result from get_order / open_position_fill / close_position_limit
                e.g. {code, msg, data: [{ordId, avgPx, state, ...}]}
        Output: {orderId, avgPrice, status} or None if not a valid order dict.
        """
        if not isinstance(raw, dict):
            return None
        try:
            item = raw.get("data", [{}])[0]
        except (IndexError, TypeError, AttributeError):
            return None
        if not isinstance(item, dict) or "ordId" not in item:
            return None
        return {
            "orderId": item.get("ordId"),
            "avgPrice": item.get("avgPx"),
            "status": item.get("state"),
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
            if placeOrder == self.error_message:
                return self.error_message
            ord_id = placeOrder['data'][0]['ordId']
            orderStatus = self.get_order(symbol, ord_id)
            if self.is_success(orderStatus):
                state = orderStatus['data'][0]['state']
                if state == 'filled':
                    return orderStatus
                elif state in ('canceled', 'mmp_canceled'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                cur_px = orderStatus['data'][0].get('px') or ''
                if cur_px and float(tempPrice) != float(cur_px):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), ord_id, None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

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
            if placeOrder == self.error_message:
                return self.error_message
            ord_id = placeOrder['data'][0]['ordId']
            orderStatus = self.get_order(symbol, ord_id)
            if self.is_success(orderStatus):
                state = orderStatus['data'][0]['state']
                if state == 'filled':
                    break
                elif state in ('canceled', 'mmp_canceled'):
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                cur_px = orderStatus['data'][0].get('px') or ''
                if cur_px and float(tempPrice) != float(cur_px):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), ord_id, None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, startTime=None, endTime=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"instType": "SWAP", "limit": str(limit)}
            if symbol:
                params['instId'] = self.reformat_symbol(symbol)
            if startTime:
                params['before'] = str(startTime)
            if endTime:
                params['after'] = str(endTime)
            response = self.session_auth.get_positions_history(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env

OkxFutureSdk.EXCHANGE_INFO = EXCHANGE_INFO