import os
import sys

import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from time import sleep
from typing import Any, Dict
from datetime import datetime, timedelta
from nexrade.sdk.base import Base
import re
import random
from nexrade.api.mexc import MexcFutureApi
from nexrade.utils import req, common
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

EXCHANGE = os.path.splitext(os.path.basename(__file__))[0]

_TIMEFRAME_MAP = {
    '1m': 'Min1', '5m': 'Min5', '15m': 'Min15', '30m': 'Min30',
    '1h': 'Min60', '4h': 'Hour4', '8h': 'Hour8',
    '1d': 'Day1', '1w': 'Week1', '1M': 'Month1',
}

class MexcFutureSdk(Base):
    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key')
        self.secret = config.get('secret')
        self.passphrase = config.get('passphrase')
        self.debug = config.get('debug', False)
        self.delay = config.get('delay', 5)
        self.timeout = config.get('timeout', 10)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error= config.get('is_show_error',True)
        self.redis_index=  config.get('redis_index', 0)
        self.save_header = config.get('save_header',False)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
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
        self.session_unauth = MexcFutureApi("", "", "", self.timeout, scraping=self.scraping,
            testnet=self.testnet)
        self.session_auth = MexcFutureApi(self.api_key, self.secret, self.passphrase, self.timeout, proxies=self.proxies,
            testnet=self.testnet)
        self.symbol_details = self.get_precision() if self.create_symbol_details else {}

    def is_success(self, json):
        if 'success' in json:
            if json['success'] == True:
                return True
        if 'code' in json:
            if json['code'] == '0':
                return True
        if 'msg' in json:
            if json['msg'] == 'success':
                return True
        return False

    def reformat_symbol(self, symbol):
        return re.sub("(USDT|USDC|BTC|ETH|USD|TRY)$", r"_\1", symbol)

    def log(self, message=""):
        """Short function for logging or printing messages."""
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
        elif func == 'place_order':
            err = str(error).lower()
            if "order amount exceeds the balance" in err:
                return self.skip_message
            if "not enough position is available" in err:
                return self.skip_message
            if "no position to close" in err:
                return self.skip_message
            if "less than the minimum amount" in err:
                return self.skip_message
        if self.debug == False:
            sleep(random.randint(self.error_waiting, self.error_waiting * 2))
        return self.error_message

    def my_position(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.MY_POSITION, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'productType': 'USDT-FUTURES', 'marginCoin': 'USDT'}
            response = self.session_auth.mix_all_position(params)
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
                    # MEXC: size is unsigned; positionType numeric (1=long, 2=short);
                    # openType numeric (1=isolated, 2=cross).
                    rec = self.normalize_position_record(
                        r,
                        size_keys=('holdVol', 'total', 'size'),
                        side_from_sign=False,
                        side_keys=('positionType', 'holdSide'),
                        side_map={'1': 'long', '2': 'short', 1: 'long', 2: 'short',
                                  'long': 'long', 'short': 'short'},
                        entry_keys=('openAvgPrice', 'holdAvgPrice'),
                        mark_keys=(),  # mexc futures have no mark_price in position payload
                        notional_keys=(),  # and no notional either
                        margin_mode_keys=('openType',),
                        margin_mode_map={'1': 'isolated', '2': 'cross'},
                        ts_keys=('updateTime', 'updatedAt'),
                    )
                    if rec:
                        out.append(rec)
                except (KeyError, ValueError, TypeError):
                    continue
            return out
        except Exception as e:
            return self.log_error(e) or []

    def get_orderbook(self, symbol, limit=150, precision='step0', delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'limit': limit, 'precision': precision}
            if precision == 'step0':
                del params['precision']
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDERBOOK, self._cache_key(), symbol, response, 30)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_orderbook_normalize(self, symbol, limit=20):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {'symbol': re_symbol, 'productType': 'USDT-FUTURES', 'limit': limit}
            response = self.session_unauth.mix_orderbook(params)

            if not self.is_success(response):
                return self.error_message

            data = response.get('data', {})
            raw_bids = data.get('bids', [])
            raw_asks = data.get('asks', [])

            bids = sorted([[float(e[0]), float(e[1])] for e in raw_bids], key=lambda x: x[0], reverse=True)
            asks = sorted([[float(e[0]), float(e[1])] for e in raw_asks], key=lambda x: x[0])

            return {"bids": bids[:limit], "asks": asks[:limit]}
        except Exception as e:
            return self.log_error(e)

    def get_funding_rate(self, symbol):
        try:
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
            }
            response = self.session_unauth.mix_funding_rate(params)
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
            # Mexc uses underscore-style contracts (e.g. BTC_USDT).
            mexc_symbol = symbol if '_' in symbol else symbol.replace('USDT', '_USDT')
            params = {
                'symbol': mexc_symbol,
                'limit': limit,
            }
            response = self.session_unauth.get_market_trades(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.MARKET_TRADES, self._cache_key(), symbol, response, 60)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_market_trades_normalize(self, symbol, limit=500):
        """
        Normalize market trades data to unified format.
        Mexc Futures public endpoint wraps trades in
        `{'success': True, 'code': 0, 'data': [{p, v, T, O, M, t, i}, ...]}`.
        Trade fields use short keys: p=price, v=qty, T=side (1=buy, 2=sell),
        t=ms timestamp, i=trade id.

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
                    # T=1 buy (taker bought → buyer_maker=False); T=2 sell → buyer_maker=True.
                    side_code = trade.get('T')
                    if side_code == 1:
                        is_buyer_maker = False
                    elif side_code == 2:
                        is_buyer_maker = True
                    else:
                        is_buyer_maker = self.parse_buyer_maker(trade)
                        if is_buyer_maker is None:
                            is_buyer_maker = False

                    normalized.append({
                        'price': float(trade.get('p', trade.get('price', 0))),
                        'quantity': float(trade.get('v', trade.get('qty',
                                      trade.get('quantity', trade.get('size', trade.get('amount', 0)))))),
                        'timestamp': int(trade.get('t', trade.get('time',
                                      trade.get('timestamp', 0)))),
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
                if cacheDict['value']['bid'] == '' or cacheDict['value']['ask'] == '':
                    return 0
                if float(cacheDict['value']['bid']) > float(cacheDict['value']['ask']):
                    return 0
                return float(cacheDict['value']['ask']) if is_ask else float(cacheDict['value']['bid'])
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'marginCoin': 'USDT'}
            response = self.session_unauth.mix_orderbook(params)
            if self.is_success(response):
                if response['data']['asks'] == [] or response['data']['bids'] == []:
                    return 0
                if float(response['data']['bids'][0][0]) > float(response['data']['asks'][0][0]):
                    return 0
                bid = float(response['data']['bids'][0][0])
                ask = float(response['data']['asks'][0][0])
                self.redis_cache.save_data(self.redis_cache.BEST_PRICE, self._cache_key(), symbol, {"bid": bid, "ask": ask}, 30)
                if is_ask:
                    return ask
                else:
                    return bid
        except Exception as e:
            return self.log_error(e)

    '''Support hedge-mode'''
    def place_order(self, symbol, size, price, side, reduce, force='post_only', orderType='limit', marginMode='crossed', clientOid=None):
        try:
            if reduce == False:
                tradeSide = 'open'
            else:
                tradeSide = 'close'
            prefix = 'MARKET'
            if force == 'post_only' and reduce or force == 'gtc' and not reduce:
                prefix = 'LIMIT'
            if clientOid is None:
                clientOid = prefix + symbol + "{:0>2d}".format(datetime.now().hour) + str(common.random_digits(10))
            params = {
                "symbol": symbol,
                "size": str(size),
                "side": side.lower(),
                "price": str(price),
                "tradeSide": tradeSide,
                "clientOid": clientOid,
                "force": force,
                "orderType": orderType,
                "marginCoin": "USDT",
                "marginMode": marginMode,
                "productType": "USDT-FUTURES",
            }
            response = self.session_auth.mix_place_order(params)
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
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
            }
            if orderId is not None:
                params['orderId'] = str(orderId)
            elif clientOid is not None:   # BUG FIX: was `elif orderId!=None`
                params['clientOid'] = str(clientOid)
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.mix_order_detail(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.ORDER_DETAIL, self._cache_key(), self._user_key(orderId or clientOid), response, 300)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_pending_orders(self, symbol, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.PENDING_ORDERS, self._cache_key(), symbol)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
            }
            response = self.session_auth.mix_orders_pending(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def cancel_orders(self, symbol, orderId=[], clientOid=[]):
        try:
            if len(orderId) > 0:
                orderIdList = [{"orderId": str(id)} for id in orderId]
            elif len(clientOid) > 0:
                orderIdList = [{"orderId": str(id)} for id in clientOid]
            else:
                raise Exception("Null Id and Oid")
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'marginCoin': 'USDT', 'orderIdList': orderIdList}
            response = self.session_auth.mix_batch_cancel_orders(params)
            if self.is_success(response):
                return response
            return self.error_message
        except Exception as e:
            return self.log_error(e)

    def set_leverage(self, symbol, leverage):
        try:
            params = {
                "symbol": symbol,
                "marginCoin": "USDT",
                "leverage": str(leverage),
                "productType": "USDT-FUTURES",
            }
            response = self.session_auth.mix_set_leverage(params)
            if self.is_success(response):
                return response
        except Exception as e:
            return self.log_error(e)

    def get_symbol_details(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.SYMBOL_DETAILS, self._cache_key(), "")
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            response = self.session_auth.mix_contracts(params)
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
            params = {}
            response = self.session_unauth.ticker(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.TICKER, self._cache_key(), "", response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)

    def get_ticker_normalize(self, delay=-1):
        """
        Return all 24h tickers in the unified nexrade ticker schema.

        MEXC contract ``/contract/ticker`` wraps records in ``{"data": [...]}``.
        Symbols use ``BTC_USDT`` (underscore); the shared helper strips ``_``
        via ``clean_symbol`` so the unified symbol is ``BTCUSDT``.
        ``riseFallRate`` is the 24h percent change and ``riseFallValue`` is the
        absolute change; ``bid1`` / ``ask1`` are top-of-book; ``volume24h`` and
        ``amount24h`` are base and quote volume.

        Returns:
            list[dict]: one dict per symbol, in the format described by
                ``nexrade.utils.normalize._UNIFIED_TICKER_KEYS``.
                Empty list on error.
        """
        try:
            raw = self.get_tickers(delay)
            records = self.unwrap_tickers_response(raw)
            normalized = [
                self.normalize_ticker_record(
                    r,
                    bid_keys=('bidPrice', 'bid1', 'bestBidPrice', 'bid'),
                    ask_keys=('askPrice', 'ask1', 'bestAskPrice', 'ask'),
                    vol_keys=('volume', 'volume24h', 'holdVol', 'v'),
                    quote_vol_keys=('quoteVolume', 'amount24h', 'amount', 'qv'),
                    change_keys=('priceChange', 'riseFallValue', 'change'),
                    change_pct_keys=('priceChangePercent', 'riseFallRate',
                                     'changePct', 'change_percent'),
                    ts_keys=('timestamp', 'ts', 't'),
                )
                for r in records
            ]
            return [r for r in normalized if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_klines(self, symbol, timeframe, start_time, end_time, limit=200):
        try:
            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": timeframe,
                "start": str(start_time),
                "end": str(end_time),
                'limit': str(limit),
            }
            response = self.session_unauth.get_kline(params)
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
            start_s = int(start_ms / 1000) if start_ms else ''
            end_s = int(end_ms / 1000) if end_ms else ''

            re_symbol = self.reformat_symbol(symbol)
            params = {
                "symbol": re_symbol,
                "interval": native_tf,
                "start": str(start_s),
                "end": str(end_s),
                'limit': str(limit),
            }
            response = self.session_unauth.get_kline(params)
            if not self.is_success(response):
                return self.error_message
            data = response.get('data', {}) or {}
            times = data.get('time', []) or []
            opens = data.get('open', []) or []
            highs = data.get('high', []) or []
            lows = data.get('low', []) or []
            closes = data.get('close', []) or []
            vols = data.get('vol', []) or []
            amounts = data.get('amount', []) or []
            normalized = []
            for i in range(len(times)):
                ts = int(times[i])
                if ts < 10**12:
                    ts *= 1000
                normalized.append([
                    ts,
                    float(opens[i]) if i < len(opens) else 0.0,
                    float(highs[i]) if i < len(highs) else 0.0,
                    float(lows[i]) if i < len(lows) else 0.0,
                    float(closes[i]) if i < len(closes) else 0.0,
                    float(vols[i]) if i < len(vols) else 0.0,
                    float(amounts[i]) if i < len(amounts) else 0.0,
                    0,
                ])
            return sorted(normalized, key=lambda x: x[0])
        except Exception as e:
            return self.log_error(e)

    def get_precision(self, symbol_details=None):
        if symbol_details is None:
            symbol_details = self.get_symbol_details(999)
        config = {}
        for info in symbol_details['data']:
            config[info['symbol']] = {
                'mintradeUSDT': info['minTradeUSDT'],
                "minLever": info['minLever'],
                "maxLever": info['maxLever'],
                "maxtradingQty": None,
                'minStepQty': info['sizeMultiplier'],
                'minStepPrice': common.format_decimal_price(float(info['pricePlace'])),
                'qtyPrecision': int(info['volumePlace']),
                'pricePrecision': int(info['pricePlace']),
                'sizeMultiplier': float(info['sizeMultiplier'])
            }
        return config

    def get_account_wallet(self, delay=-1):
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.WALLET, self._cache_key(),self._user_key(''))
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {"productType": "USDT-FUTURES"}
            response = self.session_auth.mix_accounts(params)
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
                if order['data']['status'] == 'canceled':
                    break
            cancel_status = self.cancel_orders(symbol, orderid)
            if self.is_success(cancel_status):
                if cancel_status['data']['orderId'] == str(orderid):
                    break
            sleep(1)

    def cancel_all_orders(self):
        try:
            result_cancel = self.session_auth.cancel_all_orders({})
            if self.is_success(result_cancel):
                return result_cancel
        except Exception as e:
            return self.log_error(e)

    def get_close_order_side(self, is_long):
        """Order ``side`` a reduce-only order for an ``is_long`` position carries.

        Pass the position's OWN side (``is_long=True`` for a long) — the same
        convention ``close_position_limit`` uses. ``cancel_side_orders``
        calls this itself when ``reduce=True``, so callers just pass the leg.

        MEXC keeps the leg identity on the order and carries the close intent
        in ``tradeSide='close'`` (see ``place_order``), so a long closes with
        ``'BUY'`` — the opposite of the flip-style default.
        """
        return 'BUY' if is_long else 'SELL'

    def cancel_side_orders(self, symbol, reduce=False, side='BUY', ordersID=[], skipPrice=0, all_order={}):
        if reduce == True:
            # This exchange doesn't follow the plain flip convention, so
            # `side` here is the POSITION's own leg ('BUY'=long,
            # 'SELL'=short) and gets translated to the side the exchange
            # actually stores the reduce-only order with.
            #
            # Only bitget/mexc/phemex do this -- the other futures SDKs match
            # `side` literally, so a caller closing a long passes 'SELL'
            # there and 'BUY' here.
            side = self.get_close_order_side(str(side).upper() == 'BUY')
        skipNewOrder = False
        if all_order == {}:
            all_order = self.get_pending_orders(symbol=symbol)
        if not self.is_success(all_order):
            sleep(0.5)
            return skipNewOrder
        if ordersID == [] or ordersID is None:
            ordersID = []
            if all_order['data']['entrustedList'] is not None:
                for single_order in all_order['data']['entrustedList']:
                    order_reduce = single_order['tradeSide'] != 'open'
                    if single_order['symbol'] != symbol:
                        continue
                    if single_order['side'].upper() != side:
                        continue
                    if order_reduce != reduce:
                        continue
                    if float(single_order['price']) == skipPrice:
                        continue
                    ordersID.append(single_order['orderId'])
        if ordersID != []:
            self.cancel_orders(symbol, ordersID)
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

    def open_position_limit(self, symbol, qty, price_precision, price, is_long):
        side = "buy" if is_long else "sell"
        reduce = False
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state'] or orderStatus['data']['status']
                if status in ['live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def close_position_limit(self, symbol, qty, price_precision, ask_price, is_long):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, ask_price)
        orderStatus = self.error_message
        while True:
            if placeOrder == self.skip_message:
                break
            sleep(1)
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state'] or orderStatus['data']['status']
                if status in ['live', 'partially_filled', 'filled']:
                    break
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_limit(symbol, qty, side, reduce, price_precision, is_long, None)
        return orderStatus

    def modify_order(self, symbol, newPrice, newSize, orderId=None, clientOid=None, newClientOid=None):
        try:
            params = {'symbol': symbol, 'productType': 'USDT-FUTURES', 'newPrice': newPrice, 'newClientOid': newClientOid, 'newSize': newSize}
            if orderId:
                params['orderId'] = orderId
            elif clientOid and len(clientOid) > 0:
                params['clientOid'] = clientOid
            else:
                raise Exception("Null Id and Oid")
            response = self.session_auth.mix_modify_order(params)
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
            time_in_force = "gtc"
            orderType = 'market'
        if not reduce:
            time_in_force = 'gtc'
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
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                status = orderStatus['data']['state']
                if status == 'filled':
                    return orderStatus
                elif status in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.05)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, common.float_to_str(tempPrice), common.float_to_str(qty), placeOrder['data']['orderId'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus

    def close_position_fill(self, symbol, qty, price_precision, is_long, is_market=True):
        side = "Buy" if is_long else "Sell"
        reduce = True
        placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
        orderStatus = self.error_message
        is_ask = reduce if is_long else not reduce
        is_ask = not is_ask if is_market else is_ask
        while True:
            sleep(0.05)
            if placeOrder == self.skip_message:
                break
            orderStatus = self.get_order(symbol, placeOrder['data']['orderId'])
            if self.is_success(orderStatus):
                tempStatus = orderStatus['data']['state']
                if tempStatus == 'filled':
                    break
                elif tempStatus in ['canceled', 'pending_cancel', 'rejected']:
                    placeOrder = self.loop_order_fill(symbol, qty, side, reduce, price_precision, is_long, is_market)
                    continue
                tempPrice = self.get_price(symbol, is_ask)
                if tempPrice == 0:
                    sleep(0.4)
                    continue
                if float(tempPrice) != float(orderStatus['data']['price']):
                    replaceOrder = self.modify_order(symbol, tempPrice, qty, placeOrder['data']['orderId'], None, str(common.random_digits(5)))
                    if replaceOrder == self.skip_message:
                        return orderStatus
        return orderStatus

    def get_historical_position(self, symbol=None, limit=100, delay=-1):
        cache_key = self._user_key(symbol)
        if delay > 0:
            cacheDict = self.redis_cache.get_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key)
            if self._is_cache_valid(cacheDict, delay):
                return cacheDict['value']
        try:
            params = {
                "productType": "USDT-FUTURES",
                "limit": limit
            }
            if symbol:
                params['symbol'] = symbol
            response = self.session_auth.mix_historical_position(params)
            if self.is_success(response):
                self.redis_cache.save_data(self.redis_cache.HISTORICAL_POSITION, self._cache_key(), cache_key, response, 9999)
                return response
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env
    import time
    import pandas as pd
    import numpy as np
