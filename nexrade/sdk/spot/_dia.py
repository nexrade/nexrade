EXCHANGE = "dia"

import inspect
import os
import sys
import requests
from pathlib import Path
root_dir = Path(__file__).resolve().parents[3]  # Project root
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from nexrade.sdk.base import Base
from nexrade.sdk.errors import *

from nexrade.api.dia.v1.market import DiaApi
from nexrade.utils.redis_cache import RedisCache, resolve_cache

PROVIDER = os.path.splitext(os.path.basename(__file__))[0].lstrip('_')

# get_markets() has no bulk endpoint to lean on (see _universe), so the number
# of symbols it prices per refresh is bounded. DIA's free tier has no published
# request budget and returns no rate-limit headers; 12 back-to-back quotations
# were served without complaint, but the ceiling is unknown, so the default
# stays modest and the whole result is cached.
DEFAULT_UNIVERSE_SIZE = 50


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

class DiaSDK(Base):
    """
    DIA data provider SDK — oracle-grade prices sourced directly from exchange
    trade data (https://api.diadata.org, free tier, no API key).

    Same core interface as CoingeckoSDK / CoinmarketCapSDK / DexscreenerSDK
    (get_price, get_prices, get_market_data, get_markets, get_trending, search)
    plus DIA-native lookups (get_price_by_address, get_quotation, get_supply,
    get_supplies, get_market_cap, get_change_24h, get_exchanges, symbols,
    blockchains).

    What makes DIA different — by design, not oversight:

    * **Symbols are CASE-SENSITIVE and not unique.** ``/v1/quotation/btc``
      resolves to an unrelated Ethereum token priced at $0.025 with a stale
      August timestamp; ``/v1/quotation/BTC`` is Bitcoin. Every lookup here
      uppercases first. DIA's own guidance is that a symbol returns the
      highest-volume match and *which asset that is can change as markets move*
      — use ``get_price_by_address()`` when the contract matters.
    * **There is no bulk quotation endpoint.** ``get_markets()``/``get_trending()``
      are SYNTHESIZED from a bounded leading slice of ``/v1/symbols`` (one
      request per symbol, all cached together — see ``_universe``). That list is
      DIA's own listing order, NOT a market-cap ranking (USDC precedes SOL,
      NEAR precedes ADA), so rows are re-ranked here by volume and ``rank`` is
      always 0 — DIA publishes no rank.
    * **``volume_24h`` and ``change_24h`` are DIA's *yesterday* figures.** The
      quotation payload offers only ``PriceYesterday`` and ``VolumeYesterdayUSD``;
      there is no trailing-24h field. They are mapped onto the parity keys
      because they are the closest analogue the free API has, and the raw values
      are ALSO exposed as ``price_yesterday`` / ``volume_yesterday_usd`` so a
      caller aggregating across providers can tell the difference. Do not sum
      ``volume_24h`` across providers without reading this.
    * **``market_cap`` is 0.0 in list rows.** DIA's REST quotation carries no
      supply, and market cap needs a GraphQL ``GetSupply`` call per symbol —
      too expensive to fan out across a universe. ``get_market_data()`` and
      ``get_market_cap()`` do fetch it (``Price × CirculatingSupply``).
    * **No OHLCV and no history.** ``GetChart``/``GetChartMeta`` are the only
      historical routes and both currently panic server-side on the free tier
      (``nil pointer dereference``) for every filter and time format. There is
      also no ``get_global_market()`` (no such endpoint) and no pair/liquidity
      data — DIA prices assets, not pools.
    * No authentication. Every method caches; ``delay`` keeps the repo-wide
      tri-state meaning (``-1`` → TTL from ``self.delays``, ``0`` → always
      live, ``>0`` → use cache if that fresh).

    Normalized output format (get_markets / get_trending / get_market_data / search):
        {
            'symbol':              'BTC',
            'name':                'Bitcoin',
            'price':               81203.62,        # USD
            'market_cap':          0.0,             # 0.0 in list rows — see above
            'volume_24h':          11541212397.18,  # DIA's VolumeYesterdayUSD
            'change_24h':          3.86,            # percent vs PriceYesterday
            'rank':                0,               # always 0 — DIA publishes none
            'id':                  'Bitcoin:0x000…',# blockchain:address
            # DIA-native
            'blockchain':          'Bitcoin',
            'address':             '0x000…',
            'price_yesterday':     78186.13,
            'volume_yesterday_usd': 11541212397.18,
            'timestamp':           1789814399000,   # ms epoch from DIA's Time
            'source':              'diadata.org',
        }
    """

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
        self.redis_cache: RedisCache = resolve_cache(config)
        self.error_waiting = config.get('error_waiting', self.error_waiting)
        self.EXCHANGE_INFO = EXCHANGE_INFO
        _extra = config.get('exceptions')
        if isinstance(_extra, dict):
            merged = dict(self.EXCHANGE_INFO.get('exceptions', {}))
            merged.update(_extra)
            self.EXCHANGE_INFO = dict(self.EXCHANGE_INFO)
            self.EXCHANGE_INFO['exceptions'] = merged
        self.handle_error = config.get('handle_error', None) or self._default_handle_error
        self.testnet = config.get('testnet', False)
        # How many leading /v1/symbols entries get_markets/get_trending price.
        # Each costs one request on a cache miss.
        self.universe_size = int(config.get('universe_size', DEFAULT_UNIVERSE_SIZE)
                                 or DEFAULT_UNIVERSE_SIZE)
        self._delays = {
            '_universe':       300,
            'get_quotation':    30,
            'get_market_data':  30,
            'get_markets':     300,
            'get_trending':    300,
            'search':          600,
            'get_supply':      3600,
            'get_exchanges':   600,
            'symbols':        3600,
            'blockchains':    3600,
        }
        self.delays = config.get('delays', None) or self._delays
        self.market_type = 'DATA'
        self.exchange = PROVIDER
        self.session = DiaApi(
            api_key=self.api_key,
            timeout=self.timeout,
            scraping=self.scraping,
            proxies=self.proxies,
            testnet=self.testnet,
        )
        # No network calls above this line: every Spot() init builds all providers.

    # ── Core ──────────────────────────────────────────────────────────────────
    def is_success(self, response) -> bool:
        """Quotation routes return a bare object; list routes a bare array.

        Rejects all three live failure shapes: the REST error envelope
        (``errorcode``/``errormessage``), a non-JSON body captured as
        ``error``/``html_error``, and a GraphQL HTTP-200 ``errors`` envelope.
        """
        if isinstance(response, list):
            return len(response) > 0
        if isinstance(response, dict):
            if ('errorcode' in response or 'errormessage' in response
                    or 'error' in response or 'html_error' in response
                    or 'errors' in response):
                return False
            return len(response) > 0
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
    def _iso_to_ms(value) -> int:
        """DIA timestamp → ms epoch.

        Two live formats: REST quotes seconds (``2026-09-19T10:39:59Z``) while
        GraphQL ``Supply.Time`` carries NINE fractional digits
        (``…T07:05:22.838626141Z``), which ``%f`` cannot parse — so the fraction
        is truncated to microseconds rather than fed to strptime.
        """
        if not value or not isinstance(value, str):
            return 0
        text = value.strip()
        try:
            if text.endswith('Z'):
                text = text[:-1] + '+00:00'
            if '.' in text:
                head, _, tail = text.partition('.')
                # tail may end with the offset; split it back off
                offset = ''
                for sign in ('+', '-'):
                    if sign in tail:
                        tail, _, offset = tail.partition(sign)
                        offset = sign + offset
                        break
                text = f"{head}.{tail[:6]}{offset}"
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except (ValueError, TypeError):
            return 0

    def _normalize_quotation(self, raw: dict) -> dict:
        """Wire quotation → unified row.

        ``change_24h`` is derived from ``PriceYesterday`` (the only prior-price
        DIA serves); both raw figures are kept so callers can see the basis.
        """
        if not isinstance(raw, dict) or not self.is_success(raw):
            return {}
        try:
            price = float(raw.get('Price') or 0)
        except (TypeError, ValueError):
            price = 0.0
        try:
            yesterday = float(raw.get('PriceYesterday') or 0)
        except (TypeError, ValueError):
            yesterday = 0.0
        try:
            volume = float(raw.get('VolumeYesterdayUSD') or 0)
        except (TypeError, ValueError):
            volume = 0.0
        change = 0.0
        if yesterday > 0 and price > 0:
            change = (price - yesterday) / yesterday * 100.0
        symbol = str(raw.get('Symbol') or '').upper()
        blockchain = str(raw.get('Blockchain') or '')
        address = str(raw.get('Address') or '')
        return {
            'symbol':               symbol,
            'name':                 raw.get('Name') or '',
            'price':                price,
            # Needs a GraphQL GetSupply per symbol — see get_market_data.
            'market_cap':           0.0,
            'volume_24h':           volume,   # DIA's yesterday figure, see class doc
            'change_24h':           change,   # vs PriceYesterday, see class doc
            'rank':                 0,
            'id':                   f"{blockchain}:{address}" if address else symbol,
            'blockchain':           blockchain,
            'address':              address,
            'price_yesterday':      yesterday,
            'volume_yesterday_usd': volume,
            'timestamp':            self._iso_to_ms(raw.get('Time')),
            'source':               raw.get('Source') or '',
        }

    @staticmethod
    def _normalize_supply(raw: dict) -> dict:
        """GraphQL Supply → flat dict ({} when absent)."""
        if not isinstance(raw, dict):
            return {}
        try:
            supply = float(raw.get('Supply') or 0)
        except (TypeError, ValueError):
            supply = 0.0
        try:
            circulating = float(raw.get('CirculatingSupply') or 0)
        except (TypeError, ValueError):
            circulating = 0.0
        return {
            'symbol':            str(raw.get('Symbol') or '').upper(),
            'name':              raw.get('Name') or '',
            'supply':            supply,
            'circulating_supply': circulating,
            'source':            raw.get('Source') or '',
            'timestamp':         raw.get('Time') or '',
        }

    @staticmethod
    def _normalize_exchange(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return {}
        try:
            volume = float(raw.get('Volume24h') or 0)
        except (TypeError, ValueError):
            volume = 0.0
        return {
            'name':           raw.get('Name') or '',
            'volume_24h':     volume,
            'trades':         int(raw.get('Trades') or 0),
            'pairs':          int(raw.get('Pairs') or 0),
            'type':           raw.get('Type') or '',       # CEX | DEX
            'blockchain':     raw.get('Blockchain') or '',
            'scraper_active': bool(raw.get('ScraperActive')),
        }

    @staticmethod
    def _clean_symbol(symbol) -> str:
        """Uppercase + trim. DIA's symbol lookup is case-SENSITIVE: lowercase
        ``btc`` resolves to a different asset than ``BTC`` (see class doc)."""
        return str(symbol or '').upper().strip()

    # ── Internal: raw quotation with caching ─────────────────────────────────
    def get_quotation(self, symbol: str, delay=-1, blockchain: str = None) -> dict:
        """One normalized quotation row, or {} when DIA has no data for it."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        sym = self._clean_symbol(symbol)
        if not sym:
            return {}
        cache_key = sym
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_quotation({'symbol': sym})
            if not self.is_success(response):
                return {}
            row = self._normalize_quotation(response)
            if not row:
                return {}
            return self._cache_write(self.redis_cache.TICKER, cache_key, row,
                                     delay, 30)
        except Exception as e:
            return self.log_error(e)

    def get_quotation_by_address(self, blockchain: str, address: str,
                                 delay=-1) -> dict:
        """Normalized row for a contract address — the unambiguous lookup."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        if not blockchain or not address:
            return {}
        cache_key = f"addr:{blockchain}:{address}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_asset_quotation(
                {'blockchain': blockchain, 'address': address})
            if not self.is_success(response):
                return {}
            row = self._normalize_quotation(response)
            if not row:
                return {}
            return self._cache_write(self.redis_cache.TICKER, cache_key, row,
                                     delay, 30)
        except Exception as e:
            return self.log_error(e)

    # ── Internal: bounded market universe ────────────────────────────────────
    def _universe(self, delay=-1) -> list:
        """
        Cached pool of normalized rows for the leading ``universe_size`` symbols.

        DIA has no bulk quotation route (probed: ``/v1/quotations``,
        ``?symbols=``, ``/v1/allQuotations``, ``/v1/marketData`` and a POST body
        all 404), and no GraphQL query lists assets with prices — ``GetFeed``
        and ``GetFeedAggregation`` both demand per-asset addresses. So a market
        list costs ONE REQUEST PER SYMBOL. That is why the slice is bounded and
        cached as a unit, and why ``get_markets``/``get_trending`` share it.

        Rows are returned in DIA's listing order; ranking happens in the callers.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = f"universe:{self.universe_size}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            symbols = self.symbols(delay=0 if delay == 0 else -1)
            if not isinstance(symbols, list) or not symbols:
                return []
            wanted = symbols[:self.universe_size]
            live = 0 if delay == 0 else -1
            # Strictly sequential — no thread pool. DIA publishes no request
            # budget for the free tier, so this stays polite by construction;
            # the whole universe is cached as one unit (see _delays) so the
            # per-symbol cost is paid once per TTL, not per call.
            rows = []
            for sym in wanted:
                row = self.get_quotation(sym, delay=live)
                if row:
                    rows.append(row)
            return self._cache_write(self.redis_cache.STATE_CURRENCIES, cache_key,
                                     rows, delay, 300)
        except Exception as e:
            return self.log_error(e)

    # ── Provider-parity methods ───────────────────────────────────────────────
    # Signature order keeps the CoinGecko/CoinMarketCap positional slots intact
    # (symbol/limit/page, then delay) so `spot.coingecko` → `spot.dia` swaps
    # without breaking positional calls; `blockchain` is appended last.
    def get_price(self, symbol: str, delay=-1, blockchain: str = None) -> float:
        """USD price of an asset. 0 when DIA has no quotation for it."""
        try:
            return float(self.get_quotation(symbol, delay, blockchain).get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_prices(self, symbols: list, delay=-1, blockchain: str = None) -> dict:
        """{SYMBOL: usd_price}. One quotation per symbol (each cached)."""
        try:
            return {
                self._clean_symbol(s): float(
                    self.get_quotation(s, delay, blockchain).get('price') or 0
                )
                for s in (symbols or [])
            }
        except Exception as e:
            return self.log_error(e)

    def get_market_data(self, symbol: str, delay=-1, blockchain: str = None) -> dict:
        """Full row for one asset, WITH market cap (one extra GraphQL call).

        ``{}`` when DIA has no quotation for the symbol.
        """
        try:
            row = self.get_quotation(symbol, delay, blockchain)
            if not row:
                return {}
            supply = self.get_supply(row['symbol'] or symbol, delay=delay)
            circulating = float(supply.get('circulating_supply') or 0) if supply else 0.0
            if circulating > 0 and row.get('price'):
                row = {**row, 'market_cap': circulating * float(row['price'])}
            return row
        except Exception as e:
            return self.log_error(e)

    def get_markets(self, limit: int = 50, page: int = 1, delay=-1,
                    blockchain: str = None) -> list:
        """
        Top assets by volume — SYNTHESIZED from the bounded universe (see
        ``_universe``). Ordered by ``volume_24h``, which on DIA is yesterday's
        volume; ``rank`` stays 0 and ``market_cap`` stays 0.0 because neither is
        available without a per-symbol GraphQL call.
        """
        try:
            rows = self._universe(delay=delay)
            if not isinstance(rows, list):
                return []
            if blockchain:
                rows = [r for r in rows if r['blockchain'] == blockchain]
            rows = sorted(rows, key=lambda r: r['volume_24h'], reverse=True)
            start = max(0, (page - 1) * limit)
            return rows[start:start + limit]
        except Exception as e:
            return self.log_error(e)

    def get_trending(self, limit: int = 20, delay=-1, blockchain: str = None) -> list:
        """Same cached fetch as get_markets, ranked by 24h percent change.

        DIA publishes no trending/boost signal, so "trending" here means the
        largest movers in the bounded universe — NOT a curated list.
        """
        try:
            rows = self._universe(delay=delay)
            if not isinstance(rows, list):
                return []
            if blockchain:
                rows = [r for r in rows if r['blockchain'] == blockchain]
            rows = sorted(rows, key=lambda r: (r['change_24h'], r['volume_24h']),
                          reverse=True)
            return rows[:limit]
        except Exception as e:
            return self.log_error(e)

    def search(self, query: str, delay=-1) -> list:
        """Substring match over DIA's symbol list (symbols only).

        DIA has no search endpoint and does not index asset *names*, so this
        matches the ticker and returns bare symbol rows — ``price`` and the rest
        are absent until a quotation is fetched. Use it to discover the exact
        uppercase symbol, then call ``get_market_data``.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        needle = str(query or '').upper().strip()
        if not needle:
            return []
        cache_key = f"search:{needle}"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            syms = self.symbols(delay=0 if delay == 0 else -1)
            if not isinstance(syms, list):
                return []
            rows = [{'symbol': s, 'name': '', 'price': 0.0, 'market_cap': 0.0,
                     'volume_24h': 0.0, 'change_24h': 0.0, 'rank': 0, 'id': s,
                     'blockchain': '', 'address': '', 'price_yesterday': 0.0,
                     'volume_yesterday_usd': 0.0, 'timestamp': 0, 'source': ''}
                    for s in syms if needle in str(s).upper()]
            return self._cache_write(self.redis_cache.STATE_CURRENCIES, cache_key,
                                     rows, delay, 600)
        except Exception as e:
            return self.log_error(e)

    # ── DIA-native ────────────────────────────────────────────────────────────
    def get_price_by_address(self, blockchain: str, token_address: str,
                             delay=-1) -> float:
        """USD price for a known contract address — no symbol ambiguity.

        The zero address resolves to the chain's native coin
        (``('Ethereum', '0x000…0')`` → ETH).
        """
        try:
            row = self.get_quotation_by_address(blockchain, token_address, delay)
            return float(row.get('price') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_supply(self, symbol: str, delay=-1) -> dict:
        """``{symbol, name, supply, circulating_supply, source, timestamp}``.

        ``source`` is DIA's upstream for supply (live: "Coingecko") — DIA scrapes
        prices itself but does not compute supply. ``{}`` when unavailable.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        sym = self._clean_symbol(symbol)
        if not sym:
            return {}
        cache_key = f"supply:{sym}"
        cached = self._cache_read(self.redis_cache.TICKER, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_supply({'symbol': sym})
            if not self.is_success(response):
                return {}
            data = (response.get('data') or {}).get('GetSupply')
            row = self._normalize_supply(data)
            if not row:
                return {}
            return self._cache_write(self.redis_cache.TICKER, cache_key, row,
                                     delay, 3600)
        except Exception as e:
            return self.log_error(e)

    def get_supplies(self, symbol: str, delay=-1) -> list:
        """Every supply record DIA tracks for a symbol (one per source)."""
        try:
            sym = self._clean_symbol(symbol)
            if not sym:
                return []
            response = self.session.get_supplies({'symbol': sym})
            if not self.is_success(response):
                return []
            data = (response.get('data') or {}).get('GetSupplies') or []
            return [r for r in (self._normalize_supply(x) for x in data) if r]
        except Exception as e:
            return self.log_error(e) or []

    def get_market_cap(self, symbol: str, delay=-1) -> float:
        """``Price × CirculatingSupply``. 0 when either side is missing."""
        try:
            row = self.get_quotation(symbol, delay)
            price = float(row.get('price') or 0) if row else 0.0
            supply = self.get_supply(self._clean_symbol(symbol), delay=delay)
            circulating = float(supply.get('circulating_supply') or 0) if supply else 0.0
            return price * circulating if price > 0 and circulating > 0 else 0.0
        except Exception as e:
            return self.log_error(e)

    def get_change_24h(self, symbol: str, delay=-1) -> float:
        """Percent change vs DIA's ``PriceYesterday`` — see the class docstring
        for why this is not a true trailing-24h figure."""
        try:
            return float(self.get_quotation(symbol, delay).get('change_24h') or 0)
        except Exception as e:
            return self.log_error(e)

    def get_exchanges(self, delay=-1) -> list:
        """DIA's scrape coverage: ``[{name, volume_24h, trades, pairs, type,
        blockchain, scraper_active}]`` sorted by 24h volume. ``type`` is CEX/DEX.

        This is DIA's own sourcing list (live: 100+ venues), not a market
        ranking of assets.
        """
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "exchanges"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_exchanges({})
            if not self.is_success(response) or not isinstance(response, list):
                return []
            rows = [r for r in (self._normalize_exchange(x) for x in response) if r]
            rows.sort(key=lambda r: r['volume_24h'], reverse=True)
            return self._cache_write(self.redis_cache.STATE_CURRENCIES, cache_key,
                                     rows, delay, 600)
        except Exception as e:
            return self.log_error(e) or []

    def symbols(self, delay=-1) -> List[str]:
        """Every uppercase symbol DIA can quote, in DIA's listing order."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "symbols"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_symbols({})
            if not self.is_success(response) or not isinstance(response, list):
                return []
            rows = [str(s) for s in response if s]
            return self._cache_write(self.redis_cache.STATE_CURRENCIES, cache_key,
                                     rows, delay, 3600)
        except Exception as e:
            return self.log_error(e) or []

    def blockchains(self, delay=-1) -> List[str]:
        """Every blockchain DIA supports (live: 121)."""
        current_function = inspect.currentframe().f_code.co_name
        delay = self._ttl(current_function, delay)
        cache_key = "blockchains"
        cached = self._cache_read(self.redis_cache.STATE_CURRENCIES, cache_key, delay)
        if cached is not None:
            return cached
        try:
            response = self.session.get_blockchains({})
            if not self.is_success(response) or not isinstance(response, list):
                return []
            rows = [str(b) for b in response if b]
            return self._cache_write(self.redis_cache.STATE_CURRENCIES, cache_key,
                                     rows, delay, 3600)
        except Exception as e:
            return self.log_error(e) or []


if __name__ == "__main__":
    sdk = DiaSDK({'enable_cache': False, 'is_show_error': True})
    print(sdk.get_price('BTC'))
    print(sdk.get_prices(['BTC', 'ETH', 'SOL']))
    print(sdk.get_market_cap('ETH'))
    print(sdk.get_market_data('BTC'))
    print(len(sdk.get_markets(limit=10)))
    print(len(sdk.get_trending(limit=5)))
    print(sdk.get_quotation('BTC'))
    print(sdk.get_supply('ETH'))
    print(len(sdk.get_exchanges()), len(sdk.symbols()), len(sdk.blockchains()))

DiaSDK.EXCHANGE_INFO = EXCHANGE_INFO
