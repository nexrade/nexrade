"""GeckoTerminal data provider SDK — DEX and on-chain market data.

This is the SDK layer over :class:`nexrade.api.geckoterminal.v2.market.GeckoTerminalApi`,
which until now had an API client but no SDK class. It carries the client's
own 21 methods under the same names, plus the six shared methods every
nexrade data provider has (``get_price``, ``get_prices``, ``get_market_data``,
``get_markets``, ``get_trending``, ``search``), built the DexScreener way:
pools resolved by search and ranked by volume, then liquidity.

What makes it different, by design:

* **Pools are keyed by ``network`` + pool address.** The shared symbol
  lookups search pools by name, keep the ones whose base or quote token
  matches, and rank survivors by 24h volume then liquidity. Pass ``network``
  (default ``eth``, or config ``network``) to pin the chain: most symbols
  exist on many.
* **Every number on the wire is a STRING**, and ``pool_created_at`` is an
  ISO-8601 time, not a timestamp.
* **Two search routes.** ``search_pools`` is the documented one;
  ``get_search`` is the WEBSITE's endpoint (``app.geckoterminal.com/api/p1``),
  which is not an official API and answers a different shape.
* **The API rate-limits by call count over a short window.** A refused call
  answers HTTP 429 with an error payload and no ``data``; ``is_success``
  rejects it, and the handler skips it.

Normalised output format (get_markets / get_trending / get_market_data / search):

    {
        'symbol':         'USDT',              # base token symbol
        'name':           'USDT / USDS',       # the pool's name
        'price':          1.0037,              # base token, USD
        'market_cap':     170806197797.669,
        'volume_24h':     57370548.868,
        'change_24h':     0.708,               # percent
        'rank':           0,                   # always 0 — no rank on a DEX
        'id':             'eth_0x3b1b…',       # network_pool address
        'network':        'eth',
        'dex':            'uniswap-v4-ethereum',
        'pool_address':   '0x3b1b…',
        'token_address':  '0xdac1…',           # base token contract
        'base_token':     'USDT',
        'quote_token':    'USDS',              # may carry a fee tier, as the name does
        'base_address':   '0xdac1…',
        'quote_address':  '0xdc03…',
        'liquidity_usd':  50560365.5701,
        'fdv':            80580029957.7264,
        'price_native':   0.000651,
        'txns_24h':      {'buys': 938, 'sells': 585},
        'url':            'https://www.geckoterminal.com/eth/pools/0x3b1b…',
        'created_at':     1768358735000,       # ms epoch
    }
"""

EXCHANGE = "geckoterminal"

import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from typing import Any, Dict, List, Optional
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.geckoterminal.v2.market import GeckoTerminalApi
from nexrade.utils.redis_cache import RedisCache, RedisCacheManager, resolve_cache

PROVIDER = os.path.splitext(os.path.basename(__file__))[0].lstrip('_')

# The network the shared methods look on unless a call names one.
DEFAULT_NETWORK = 'eth'


# ── EXCHANGE_INFO ─────────────────────────────────────────────────────────────
EXCHANGE_INFO = {
    'exchange': EXCHANGE,
    'type': 'DEX',
    'market_type': 'DATA',
    'supports_testnet': True,
    'timeframes': {},
    'sentinels': {
        # (none)
    },
    # Generic handler: matched -> skip_message; unmatched -> sleep + error_message.
    # An EMPTY table means Base._default_handle_error skips on every error,
    # which is what this provider wants: the API rate-limits by call count,
    # so a refused call must be skipped, never slept-and-retried.
    'exceptions': {
        # (none extracted — fill in manually)
    },
}

class GeckoterminalSDK(Base):
    """GeckoTerminal data provider SDK (see the module docstring)."""

    def __init__(self, config: Dict[str, Any]):
        super().__init__()
        self.api_key = config.get('api_key', None)      # public API; accepted for parity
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
        self.default_network = config.get('network', None) or DEFAULT_NETWORK
        # The API rate-limits by call count, so everything is cached.
        self._delays = {
            'get_networks':          86400,
            'get_network_dexes':     86400,
            'get_trending_pools':    60,
            'get_top_pools':         60,
            'get_markets':           60,
            'get_trending':          60,
            'get_pool':              15,
            'get_pools_multi':       15,
            'get_dex_pools':         60,
            'get_token_pools':       30,
            'get_new_pools':         60,
            'get_all_new_pools':     60,
            'search':                30,
            'get_search':            30,
            'get_ohlcv':             60,
            'get_trades':            30,
            'get_token':             30,
            'get_tokens_multi':      30,
            'get_token_info':        300,
            'get_pool_tokens_info':  300,
            'get_updated_tokens_info': 300,
            'get_token_prices':      30,
            'get_price':             30,
            'get_prices':            30,
            'get_market_data':       30,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'DATA'
        self.exchange = PROVIDER
        self.session = GeckoTerminalApi(
            api_key=self.api_key,
            timeout=self.timeout,
            scraping=self.scraping,
            proxies=self.proxies
        )
        # No network calls above this line: every Spot() init builds all providers.

    # ── Core ──────────────────────────────────────────────────────────────────
    def is_success(self, response) -> bool:
        """A payload with a `data` key is a success; a list `data` must be
        non-empty. The rate-limit body (HTTP 429) carries `status` and no
        `data`, so it is a failure."""
        if isinstance(response, dict) and 'data' in response:
            data = response['data']
            if isinstance(data, list):
                return len(data) > 0
            return True
        return False

    def log(self, message=""):
        if self.logger:
            self.logger.info(message)
        else:
            print(f"{message}")

    # ── Cache helpers ─────────────────────────────────────────────────────────
    def _cache_read(self, namespace, key, delay):
        if delay > 0:
            cache_dict = self.redis_cache.get_data(namespace, self._cache_key(), key)
            if self._is_cache_valid(cache_dict, delay):
                return cache_dict['value']
        return None

    def _cache_write(self, namespace, key, value, delay, fallback_ttl):
        self.redis_cache.save_data(
            namespace, self._cache_key(), key, value,
            delay if delay > 0 else fallback_ttl
        )
        return value

    def _ttl(self, func_name, delay):
        return delay if delay != -1 else self.delays.get(func_name, 0)

    # ── Normalization ─────────────────────────────────────────────────────────
    @staticmethod
    def _num(value) -> float:
        """A wire number (a STRING on this API) as a float; 0 when absent."""
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _iso_to_ms(value) -> Optional[int]:
        """An ISO-8601 time as ms epoch; None when absent or malformed."""
        from datetime import datetime, timezone
        if not value or not isinstance(value, str):
            return None
        text = value.strip()
        try:
            if text.endswith('Z'):
                text = text[:-1] + '+00:00'
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except (ValueError, TypeError):
            return None

    def _normalize_pool(self, row: dict) -> dict:
        """A JSON:API pool row → the unified row (see the module docstring).

        A relationship id is `<network>_<address>` and holds no symbol; the
        pool's NAME carries both symbols ("USDT / USDS"). Pool rows carry no
        `network` relationship: the network is the row id's prefix.
        """
        row = row or {}
        attrs = row.get('attributes') or {}
        rel = row.get('relationships') or {}

        def rel_id(name):
            return ((rel.get(name) or {}).get('data') or {}).get('id') or ''

        def address_of(name):
            return rel_id(name).split('_', 1)[1] if '_' in rel_id(name) else ''

        base_symbol, _, quote_symbol = (attrs.get('name') or '').partition('/')
        network = (row.get('id') or '').split('_', 1)[0]
        txns = (attrs.get('transactions') or {}).get('h24') or {}
        address = attrs.get('address') or ''
        return {
            'symbol':         base_symbol.strip().upper(),
            'name':           attrs.get('name') or '',
            'price':          self._num(attrs.get('base_token_price_usd')),
            'market_cap':     self._num(attrs.get('market_cap_usd')),
            'volume_24h':     self._num((attrs.get('volume_usd') or {}).get('h24')),
            'change_24h':     self._num((attrs.get('price_change_percentage') or {}).get('h24')),
            'rank':           0,
            'id':             row.get('id') or '',
            # GeckoTerminal-native
            'network':        network,
            'dex':            rel_id('dex'),
            'pool_address':   address,
            'token_address':  address_of('base_token'),
            'base_token':     base_symbol.strip().upper(),
            'quote_token':    quote_symbol.strip().upper(),
            'base_address':   address_of('base_token'),
            'quote_address':  address_of('quote_token'),
            'liquidity_usd':  self._num(attrs.get('reserve_in_usd')),
            'fdv':            self._num(attrs.get('fdv_usd')),
            'price_native':   self._num(attrs.get('base_token_price_native_currency')),
            'txns_24h':      {'buys': int(txns.get('buys') or 0),
                              'sells': int(txns.get('sells') or 0)},
            'url':            f"https://www.geckoterminal.com/{network}/pools/{address}",
            'created_at':     self._iso_to_ms(attrs.get('pool_created_at')),
        }

    def _network_of(self, network):
        return network or self.default_network or DEFAULT_NETWORK

    @staticmethod
    def _join(addresses) -> str:
        """A str or list of addresses → comma-joined (whitespace stripped)."""
        if isinstance(addresses, (list, tuple, set)):
            addresses = ','.join(str(a) for a in addresses)
        return ','.join(a.strip() for a in str(addresses or '').split(',') if a.strip())

    # ── The API client's methods ──────────────────────────────────────────────
    # Each returns the RAW JSON:API envelope, as the client does. `page` is
    # the API's own pagination.
    def _fetch(self, func, call, namespace, key, delay, fallback_ttl):
        """One cached call: read the cache, else call and store."""
        current_function = func
        delay = self._ttl(current_function, delay)
        cached = self._cache_read(namespace, key, delay)
        if cached is not None:
            return cached
        try:
            response = call()
            if not self.is_success(response):
                raise Exception(response)
            return self._cache_write(namespace, key, response, delay, fallback_ttl)
        except Exception as e:
            return self.log_error(e)

    def get_networks(self, page=1, delay=-1) -> list:
        """The supported networks (raw JSON:API envelope)."""
        return self._fetch('get_networks', lambda: self.session.get_networks(page),
                           self.redis_cache.STATE_CURRENCIES, f"networks:{page}", delay, 86400)

    def get_network_dexes(self, network, page=1, delay=-1) -> list:
        """The DEXes on one network (raw)."""
        return self._fetch('get_network_dexes',
                           lambda: self.session.get_network_dexes(network, page),
                           self.redis_cache.STATE_CURRENCIES,
                           f"networkdexes:{str(network).lower()}:{page}", delay, 86400)

    def get_trending_pools(self, include=None, page=1, duration='24h', delay=-1) -> list:
        """Trending pools across all networks (raw). `duration`: 5m, 1h, 6h, 24h."""
        return self._fetch('get_trending_pools',
                           lambda: self.session.get_trending_pools(include, page, duration),
                           self.redis_cache.TICKER,
                           f"trending::{page}:{duration}", delay, 60)

    def get_network_trending_pools(self, network, include=None, page=1, duration='24h', delay=-1) -> list:
        """Trending pools on one network (raw)."""
        return self._fetch('get_trending_pools',
                           lambda: self.session.get_network_trending_pools(network, include, page, duration),
                           self.redis_cache.TICKER,
                           f"trending:{str(network).lower()}::{page}:{duration}", delay, 60)

    def get_pool(self, network, pool_address, include=None, delay=-1) -> dict:
        """One pool by network and address (raw)."""
        return self._fetch('get_pool',
                           lambda: self.session.get_pool(network, pool_address, include),
                           self.redis_cache.TICKER,
                           f"pool:{str(network).lower()}:{str(pool_address).lower()}", delay, 15)

    def get_pools_multi(self, network, addresses, include=None, delay=-1) -> list:
        """Several pools in one call, comma-joined on the wire (raw)."""
        joined = self._join(addresses)
        if not joined:
            return {}
        return self._fetch('get_pools_multi',
                           lambda: self.session.get_pools_multi(network, joined, include),
                           self.redis_cache.TICKER,
                           f"pools:{str(network).lower()}:{joined}", delay, 15)

    def get_top_pools(self, network, include=None, page=1, sort='h24_volume_usd_desc', delay=-1) -> list:
        """A network's top pools (raw). The default sort is 24h volume."""
        return self._fetch('get_top_pools',
                           lambda: self.session.get_top_pools(network, include, page, sort),
                           self.redis_cache.TICKER,
                           f"top:{str(network).lower()}:{page}:{sort}", delay, 60)

    def get_dex_pools(self, network, dex, include=None, page=1, sort='h24_volume_usd_desc', delay=-1) -> list:
        """A DEX's top pools on one network (raw)."""
        return self._fetch('get_dex_pools',
                           lambda: self.session.get_dex_pools(network, dex, include, page, sort),
                           self.redis_cache.TICKER,
                           f"dexpools:{str(network).lower()}:{str(dex).lower()}:{page}:{sort}", delay, 60)

    def get_token_pools(self, network, token_address, include=None, page=1, sort='h24_volume_usd_desc', delay=-1) -> list:
        """The top pools a token trades in (raw)."""
        return self._fetch('get_token_pools',
                           lambda: self.session.get_token_pools(network, token_address, include, page, sort),
                           self.redis_cache.TICKER,
                           f"tokenpools:{str(network).lower()}:{str(token_address).lower()}:{page}", delay, 30)

    def get_new_pools(self, network, include=None, page=1, delay=-1) -> list:
        """The newest pools on one network (raw)."""
        return self._fetch('get_new_pools',
                           lambda: self.session.get_new_pools(network, include, page),
                           self.redis_cache.TICKER,
                           f"new:{str(network).lower()}:{page}", delay, 60)

    def get_all_new_pools(self, include=None, page=1, delay=-1) -> list:
        """The newest pools across all networks (raw)."""
        return self._fetch('get_all_new_pools',
                           lambda: self.session.get_all_new_pools(include, page),
                           self.redis_cache.TICKER, f"newall:{page}", delay, 60)

    def get_search(self, query, delay=-1) -> dict:
        """The WEBSITE's search (`app.geckoterminal.com/api/p1/search`), not
        the documented API. It answers `data.attributes.{pools, networks,
        dexes, pairs, tags}`; each pool row carries the network, the DEX and
        the tokens with their symbols."""
        return self._fetch('get_search', lambda: self.session.get_search(query),
                           self.redis_cache.STATE_CURRENCIES,
                           f"search:{str(query).lower()}", delay, 30)

    def search_pools(self, query, network=None, include=None, page=1, delay=-1) -> list:
        """The DOCUMENTED pool search (raw)."""
        return self._fetch('search', lambda: self.session.search_pools(query, network, include, page),
                           self.redis_cache.STATE_CURRENCIES,
                           f"searchpools:{str(query).lower()}:{network or ''}:{page}", delay, 30)

    def get_ohlcv(self, network, pool_address, timeframe, aggregate=1,
                  before_timestamp=None, limit=100, currency='usd', token='base',
                  delay=-1) -> list:
        """OHLCV candles for a pool (raw). Rows are
        `[unix_seconds, open, high, low, close, volume_usd]`, newest first,
        in `data.attributes.ohlcv_list`. `timeframe`: day, hour or minute;
        `aggregate` multiplies it; `token`: base or quote."""
        key = (f"ohlcv:{network}:{pool_address}:{timeframe}:{aggregate}:"
               f"{before_timestamp or 0}:{limit}:{currency}:{token}")
        return self._fetch('get_ohlcv',
                           lambda: self.session.get_ohlcv(network, pool_address, timeframe,
                                                          aggregate, before_timestamp, limit,
                                                          currency, token),
                           self.redis_cache.TICKER, key, delay, 60)

    def get_trades(self, network, pool_address, min_volume=None, delay=-1) -> list:
        """A pool's last trades (raw; the route caps at 300). `min_volume`
        filters to trades above a USD value."""
        return self._fetch('get_trades',
                           lambda: self.session.get_trades(network, pool_address, min_volume),
                           self.redis_cache.TICKER,
                           f"trades:{network}:{pool_address}:{min_volume or 0}", delay, 30)

    def get_token(self, network, token_address, include=None, delay=-1) -> dict:
        """One token's details (raw)."""
        return self._fetch('get_token',
                           lambda: self.session.get_token(network, token_address, include),
                           self.redis_cache.TICKER,
                           f"token:{network}:{str(token_address).lower()}", delay, 30)

    def get_tokens_multi(self, network, addresses, include=None, delay=-1) -> list:
        """Several tokens in one call (raw)."""
        joined = self._join(addresses)
        if not joined:
            return {}
        return self._fetch('get_tokens_multi',
                           lambda: self.session.get_tokens_multi(network, joined, include),
                           self.redis_cache.TICKER,
                           f"tokens:{network}:{joined}", delay, 30)

    def get_token_info(self, network, token_address, delay=-1) -> dict:
        """One token's extended info (raw)."""
        return self._fetch('get_token_info',
                           lambda: self.session.get_token_info(network, token_address),
                           self.redis_cache.STATE_CURRENCIES,
                           f"tokeninfo:{network}:{str(token_address).lower()}", delay, 300)

    def get_pool_tokens_info(self, network, pool_address, delay=-1) -> list:
        """A pool's tokens' extended info (raw)."""
        return self._fetch('get_pool_tokens_info',
                           lambda: self.session.get_pool_tokens_info(network, pool_address),
                           self.redis_cache.STATE_CURRENCIES,
                           f"pooltokensinfo:{network}:{str(pool_address).lower()}", delay, 300)

    def get_updated_tokens_info(self, include=None, network=None, delay=-1) -> list:
        """Tokens whose info changed recently (raw)."""
        return self._fetch('get_updated_tokens_info',
                           lambda: self.session.get_updated_tokens_info(include, network),
                           self.redis_cache.STATE_CURRENCIES,
                           f"tokensrecent:{network or ''}", delay, 300)

    def get_token_prices(self, network, addresses, delay=-1) -> dict:
        """The current USD prices of several tokens (raw). The prices are in
        `data.attributes.token_prices`, a map from lower-cased address to price."""
        joined = self._join(addresses)
        if not joined:
            return {}
        return self._fetch('get_token_prices',
                           lambda: self.session.get_token_prices(network, joined),
                           self.redis_cache.TICKER,
                           f"prices:{network}:{joined}", delay, 30)

    # ── The shared provider surface ───────────────────────────────────────────
    # Signature order keeps the CoinGecko / CoinMarketCap positional slots
    # (symbol / limit / page, then delay) so providers stay swappable;
    # `network` is appended last.
    def _resolve_pool(self, symbol, delay=-1, network=None) -> dict:
        """Resolve a symbol to ONE normalised pool row: search pools, keep the
        rows whose base or quote token matches, rank by 24h volume then
        liquidity. A REFUSED search (the rate limit) raises, so it is reported
        rather than read as a 0 price."""
        sym = str(symbol or '').strip().upper()
        if not sym:
            return {}
        network = self._network_of(network)
        rows = self.search_pools(sym, network=network, page=1, delay=delay)
        if not isinstance(rows, dict) or not self.is_success(rows):
            raise Exception(rows)
        pool = [self._normalize_pool(r) for r in rows.get('data') or []]
        matched = [r for r in pool
                   if r['base_token'] == sym or r['quote_token'] == sym]
        candidates = matched or pool
        if not candidates:
            return {}
        return max(candidates, key=lambda r: (r['volume_24h'], r['liquidity_usd']))

    def get_price(self, symbol, delay=-1, network=None) -> float:
        """The USD price of a token, resolved to its best pool. 0 when
        nothing resolves."""
        try:
            return float(self._resolve_pool(symbol, delay, network).get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_prices(self, symbols: list, delay=-1, network=None) -> dict:
        """{SYMBOL: price}. One (cached) search per symbol."""
        try:
            return {str(s or '').strip().upper(): float(
                        self._resolve_pool(s, delay, network).get('price') or 0)
                    for s in (symbols or [])}
        except Exception as e:
            return self.log_error(e)

    def get_market_data(self, symbol, delay=-1, network=None) -> dict:
        """The full normalised row for a token's best pool; {} when nothing
        resolves."""
        try:
            return self._resolve_pool(symbol, delay, network)
        except Exception as e:
            return self.log_error(e)

    def get_markets(self, limit=50, page=1, delay=-1, network=None) -> list:
        """A network's top pools by 24h volume, normalised. The API does the
        ranking itself (`h24_volume_usd_desc`)."""
        try:
            page = max(1, int(page or 1))
            rows = self.get_top_pools(self._network_of(network), page=page, delay=delay)
            if not isinstance(rows, dict) or not self.is_success(rows):
                raise Exception(rows)
            out = [self._normalize_pool(r) for r in rows.get('data') or []]
            return out[:max(1, int(limit or 50))]
        except Exception as e:
            return self.log_error(e)

    def get_trending(self, limit=20, delay=-1, network=None) -> list:
        """A network's trending pools, normalised: the API's own trending
        feed, not a synthesized ranking."""
        try:
            rows = self.get_network_trending_pools(self._network_of(network), page=1, delay=delay)
            if not isinstance(rows, dict) or not self.is_success(rows):
                raise Exception(rows)
            return [self._normalize_pool(r) for r in rows.get('data') or []][:max(1, int(limit or 20))]
        except Exception as e:
            return self.log_error(e)

    def search(self, query, delay=-1, network=None) -> list:
        """Pools matching a query, normalised, through the DOCUMENTED search.
        For the website's own search endpoint use ``get_search``."""
        try:
            rows = self.search_pools(query, network=self._network_of(network), page=1, delay=delay)
            if not isinstance(rows, dict) or not self.is_success(rows):
                raise Exception(rows)
            return [self._normalize_pool(r) for r in rows.get('data') or []]
        except Exception as e:
            return self.log_error(e)


if __name__ == "__main__":
    sdk = GeckoterminalSDK({'enable_cache': False, 'is_show_error': True})
    print(sdk.get_networks()['data'][0]['attributes']['name'])
    print(sdk.get_price('WETH'))
    print(sdk.get_markets(limit=3))
    print(sdk.get_market_data('WETH'))

GeckoterminalSDK.EXCHANGE_INFO = EXCHANGE_INFO
