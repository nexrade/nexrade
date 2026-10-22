EXCHANGE = "coinmarketcap"

import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
import random
from time import sleep
from typing import Any, Dict
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.coinmarketcap.v1.market import CoinMarketCapApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

PROVIDER = os.path.splitext(os.path.basename(__file__))[0].lstrip('_')


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
# Metadata + error policy. `exceptions` maps an error key to
# (PRECISE_CLASS, COARSE_TYPE); the handler returns self.skip_message on a
# match and self.error_message (after `error_waiting`) otherwise. Numeric
# keys match token-anchored, text keys case-insensitively (see Base._classify_error).
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'CEX',
    'market_type': 'DATA',
    'supports_testnet': True,
    'timeframes': {},
    'sentinels': {
        # (none)
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # Key order = match order; specific keys must precede broad text keys.
    'exceptions': {
        # (none extracted — fill in manually)
    },
}

class CoinmarketCapSDK(Base):
    """
    CoinMarketCap data provider SDK.
    Same interface as CoingeckoSDK — swap one for the other without changing strategy code.

    Requires api_key for most endpoints (free tier available at coinmarketcap.com).

    Normalized output format (get_markets / get_market_data):
        {
            'symbol':     'BTC',
            'name':       'Bitcoin',
            'price':      95000.0,
            'market_cap': 1_800_000_000_000,
            'volume_24h': 50_000_000_000,
            'change_24h': 2.5,          # percent
            'rank':       1,
            'id':         1,            # CMC numeric ID
        }
    """

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key', None)
        self.debug = config.get('debug', False)
        self.timeout = config.get('timeout', 20)
        self.logger = config.get('logger')
        self.proxies = config.get('proxies', {})
        self.scraping = config.get('scraping', requests)
        self.is_show_error = config.get('is_show_error', True)
        self.redis_index = config.get('redis_index', 0)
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
        self._delays = {
            'get_markets':       60,
            'get_trending':      300,
            'get_global_market': 60,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'DATA'
        self.exchange = PROVIDER
        self.session = CoinMarketCapApi(
            api_key=self.api_key,
            timeout=self.timeout,
            scraping=self.scraping,
            proxies=self.proxies
        )

    # ── Core ──────────────────────────────────────────────────────────────────
    def is_success(self, response) -> bool:
        if isinstance(response, dict) and 'data' in response:
            data = response['data']
            if isinstance(data, list):
                return len(data) > 0
            return bool(data)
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
#         return self.error_message
    def _normalize_coin(self, coin: dict) -> dict:
        quote = coin.get('quote', {}).get('USD', {})
        return {
            'symbol':     coin.get('symbol', '').upper(),
            'name':       coin.get('name', ''),
            'price':      float(quote.get('price', 0) or 0),
            'market_cap': float(quote.get('market_cap', 0) or 0),
            'volume_24h': float(quote.get('volume_24h', 0) or 0),
            'change_24h': float(quote.get('percent_change_24h', 0) or 0),
            'rank':       int(coin.get('cmc_rank', 0) or 0),
            'id':         coin.get('id', 0),
        }

    # ── Methods ───────────────────────────────────────────────────────────────
    def get_markets(self, limit=250, page=1, delay=-1) -> list:
        """Top coins by market cap. Cached. Used internally by get_price / get_prices."""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                f"p{page}"
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session.get_cryptocurrency_listings_latest({
                'limit': limit,
                'start': (page - 1) * limit + 1,
                'convert': 'USD'
            })
            if not self.is_success(response):
                raise Exception(response)
            result = [self._normalize_coin(c) for c in response['data']]
            self.redis_cache.save_data(
                self.redis_cache.TICKER,
                self._cache_key(),
                f"p{page}",
                result,
                delay if delay > 0 else 60
            )
            return result
        except Exception as e:
            return self.log_error(e)

    def get_price(self, symbol: str, delay=-1) -> float:
        """Price in USD. Looks up from get_markets() cache first, then direct quote."""
        current_function = inspect.currentframe().f_code.co_name
        try:
            lookup = {c['symbol']: c['price'] for c in self.get_markets(delay=delay)}
            if symbol.upper() in lookup:
                return lookup[symbol.upper()]
            # Not in top 250 — direct quote
            response = self.session.get_cryptocurrency_quotes_latest({'symbol': symbol.upper(), 'convert': 'USD'})
            if self.is_success(response):
                data = response['data']
                coin = next(iter(data.values())) if isinstance(data, dict) else data[0]
                if isinstance(coin, list):
                    coin = coin[0]
                return float(coin.get('quote', {}).get('USD', {}).get('price', 0))
            return 0
        except Exception as e:
            return self.log_error(e)

    def get_prices(self, symbols: list, delay=-1) -> dict:
        """{symbol: price} for a list of symbols."""
        current_function = inspect.currentframe().f_code.co_name
        try:
            lookup = {c['symbol']: c['price'] for c in self.get_markets(delay=delay)}
            missing = [s for s in symbols if s.upper() not in lookup]
            if missing:
                response = self.session.get_cryptocurrency_quotes_latest({
                    'symbol': ','.join(s.upper() for s in missing),
                    'convert': 'USD'
                })
                if self.is_success(response):
                    for sym, coin_list in response['data'].items():
                        coin = coin_list[0] if isinstance(coin_list, list) else coin_list
                        lookup[sym.upper()] = float(coin.get('quote', {}).get('USD', {}).get('price', 0))
            return {s.upper(): lookup.get(s.upper(), 0) for s in symbols}
        except Exception as e:
            return self.log_error(e)

    def get_market_data(self, symbol: str, delay=-1) -> dict:
        """Full normalized market data for one coin."""
        current_function = inspect.currentframe().f_code.co_name
        try:
            for coin in self.get_markets(delay=delay):
                if coin['symbol'] == symbol.upper():
                    return coin
            # Not in top 250 — direct quote
            response = self.session.get_cryptocurrency_quotes_latest({'symbol': symbol.upper(), 'convert': 'USD'})
            if self.is_success(response):
                data = response['data']
                coin_list = data.get(symbol.upper(), [])
                coin = coin_list[0] if isinstance(coin_list, list) else coin_list
                return self._normalize_coin(coin)
            return {}
        except Exception as e:
            return self.log_error(e)

    def get_trending(self, delay=-1) -> list:
        """Trending coins (requires paid API key)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "trending"
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session.get_community_trending_latest({'limit': 20, 'convert': 'USD'})
            if not self.is_success(response):
                raise Exception(response)
            result = [{
                'symbol': c.get('symbol', '').upper(),
                'name':   c.get('name', ''),
                'rank':   c.get('cmc_rank', 0),
                'id':     c.get('id', 0),
            } for c in response['data']]
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "trending",
                result,
                delay if delay > 0 else 300
            )
            return result
        except Exception as e:
            return self.log_error(e)

    def get_global_market(self, delay=-1) -> dict:
        """
        Global market stats. Normalized output:
            total_market_cap, total_volume_24h, btc_dominance,
            eth_dominance, active_coins, markets, change_24h
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = delay if delay != -1 else self.delays.get(current_function, 0)

        if delay > 0:
            cache_dict = self.redis_cache.get_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "global"
            )
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        try:
            response = self.session.get_global_metrics_latest({'convert': 'USD'})
            if not self.is_success(response):
                raise Exception(response)
            data = response['data']
            quote = data.get('quote', {}).get('USD', {})
            result = {
                'total_market_cap': float(quote.get('total_market_cap', 0) or 0),
                'total_volume_24h': float(quote.get('total_volume_24h', 0) or 0),
                'btc_dominance':    float(data.get('btc_dominance', 0) or 0),
                'eth_dominance':    float(data.get('eth_dominance', 0) or 0),
                'active_coins':     int(data.get('active_cryptocurrencies', 0) or 0),
                'markets':          int(data.get('active_exchanges', 0) or 0),
                'change_24h':       float(quote.get('total_market_cap_yesterday_percentage_change', 0) or 0),
            }
            self.redis_cache.save_data(
                self.redis_cache.STATE_CURRENCIES,
                self._cache_key(),
                "global",
                result,
                delay if delay > 0 else 60
            )
            return result
        except Exception as e:
            return self.log_error(e)

    def search(self, query: str) -> list:
        """Search coins by name or symbol. Returns list of {symbol, name, rank, id}."""
        current_function = inspect.currentframe().f_code.co_name
        try:
            response = self.session.get_cryptocurrency_map({'symbol': query.upper(), 'limit': 20})
            if not self.is_success(response):
                raise Exception(response)
            return [{
                'symbol': c.get('symbol', '').upper(),
                'name':   c.get('name', ''),
                'rank':   c.get('rank', 0),
                'id':     c.get('id', 0),
            } for c in response['data']]
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    import env
    import json
    import orjson
    api_key = orjson.loads(os.environ['BOT_ACCOUNT']).get('CMC_MAIN', {}).get('API_KEY', '')
    sdk = CoinmarketCapSDK({'api_key': api_key})
    print(sdk.get_price('BTC'))
    print(sdk.get_prices(['BTC', 'ETH', 'SOL']))
    print(sdk.get_market_data('ETH'))
    print(sdk.get_global_market())
    print(sdk.search('pepe'))

CoinmarketCapSDK.EXCHANGE_INFO = EXCHANGE_INFO
