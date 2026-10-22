import requests
from typing import Any, Dict, List, Optional

import pyureq


class CoinPaprikaApi:
    """
    Thin REST client for the CoinPaprika API (https://api.coinpaprika.com/v1).

    Authentication
    --------------
    Most routes are public and need no key. A key raises the monthly quota and
    unlocks premium features, and is sent as the ENTIRE ``Authorization`` header
    value — there is no ``Bearer`` prefix (the docs call this out explicitly;
    ``Authorization: Bearer <key>`` never reaches the API). Keyed plans live on
    a different host (``api-pro.coinpaprika.com``), so passing ``api_key``
    switches ``base_url`` to the pro host. Override with ``base_url`` if your
    plan is provisioned elsewhere.

    Rate limits are MONTHLY quotas, not per-minute: free 20,000 requests/month,
    Starter 400k, Pro 1M, Business 5M, Ultimate 10M. There is no burst limit and
    no rate-limit header, so the SDK layer caches aggressively — a single
    ``/tickers`` call is ~1.6 MB, and burning quota on it per call is the way to
    run out before month end.

    Live-verified quirks encoded below
    ----------------------------------
    * ``/tickers*`` take ``quotes`` (UPPERCASE, up to 3 comma-separated).
    * ``/ohlcv/*`` take ``quote`` (LOWERCASE). Uppercase there is rejected with
      ``{"error": "invalid parameters"}`` — the two families disagree, so each
      method normalizes the casing itself.
    * ``/search`` is canonical WITH a trailing slash; ``/price-converter`` is
      canonical WITHOUT one. Both are used as-is so no request is spent on a
      301 redirect.
    * ``/tickers`` accepts an undocumented ``limit`` (returns the top N by rank)
      but no offset/page — the SDK pages by fetching a window and slicing.
    * Unknown coin ids return ``{"error": "id not found"}`` with HTTP 200, so
      ``is_success`` has to reject error payloads rather than trust the status.

    Free-tier data ceilings (per the docs; the plan gates ranges, not routes):
    ``/tickers`` 2000 assets, daily history last 1 year, hourly last 1 day,
    OHLCV last 24 hours at ``24h`` granularity only. A request outside the
    window returns an error payload naming the plan, not an HTTP error.
    """

    MAINNET_URL = 'https://api.coinpaprika.com/v1'
    TESTNET_URL = MAINNET_URL          # no testnet; flag is a no-op (repo convention)
    PRO_URL = 'https://api-pro.coinpaprika.com/v1'

    def __init__(self, api_key: Optional[str] = None, timeout: int = 20,
                 scraping=requests, proxies: Optional[Dict] = None,
                 testnet: bool = False, base_url: Optional[str] = None):
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()
        self.base_url = base_url or (self.PRO_URL if api_key else self.MAINNET_URL)

    # ── Internal ──────────────────────────────────────────────────────────────

    def public_request(self, method: str, path: str, params: dict = None) -> Any:
        """
        Make a request through the configured scraping transport.

        Returns parsed JSON on success. A non-JSON body (proxy/HTML error page)
        is returned as ``{'error': <status>, 'html_error': <snippet>}`` rather
        than raising JSONDecodeError; ``is_success`` rejects that shape.
        """
        url = self.base_url + path
        headers = {'Accept': 'application/json'}
        if self.api_key:
            # The key is the whole header value — no scheme word.
            headers['Authorization'] = self.api_key
        kwargs: Dict[str, Any] = {
            'headers': headers,
            'params': params,
            'timeout': self.timeout,
        }
        if self.proxies:
            kwargs['proxies'] = self.proxies
        # Authenticated reads (API key present) ride the pyureq session;
        # public reads stay on the configurable transport.
        transport = self.session if self.api_key else self.scraping
        response = transport.request(method, url, **kwargs)
        try:
            return response.json()
        except Exception:
            text = ''
            try:
                text = response.text[:200]
            except Exception:
                pass
            return {
                'error': getattr(response, 'status_code', 0),
                'html_error': text,
            }

    def is_success(self, response) -> bool:
        """
        CoinPaprika answers 200 with ``{"error": "id not found"}`` for a bad id
        and ``{"error": "invalid parameters"}`` for a rejected param, so the
        status code alone proves nothing — error payloads are rejected here.
        """
        if isinstance(response, dict) and 'error' in response:
            return False
        if isinstance(response, dict) and 'html_error' in response:
            return False
        if isinstance(response, list):
            return len(response) > 0
        return bool(response)

    @staticmethod
    def _clean(params: dict) -> dict:
        """Drop None values so absent optional params never reach the wire."""
        return {k: v for k, v in (params or {}).items() if v is not None}

    # ── Tickers ───────────────────────────────────────────────────────────────

    def get_tickers(self, quotes: str = 'USD', limit: int = None):
        """
        Price data for all active coins, ordered by rank.
        GET /tickers  →  bare array of tick objects
        ``limit`` is undocumented but honoured (top N by rank); there is no
        offset/page. Free plan caps the response at 2000 assets (~1.6 MB).
        """
        return self.public_request('GET', '/tickers', self._clean({
            'quotes': quotes,
            'limit': limit,
        }))

    def get_ticker(self, coin_id: str, quotes: str = 'USD'):
        """GET /tickers/{coin_id}  →  one tick object with a `quotes` map."""
        return self.public_request('GET', f'/tickers/{coin_id}', self._clean({
            'quotes': quotes,
        }))

    def get_ticker_historical(self, coin_id: str, start: str, end: str = None,
                              limit: int = None, quote: str = None,
                              interval: str = None):
        """
        Historical price / volume / market cap points.
        GET /tickers/{coin_id}/historical?start=&interval=&quote=
        ``start`` is required (ISO-8601, yyyy-mm-dd or unix seconds).
        Intervals: 5m…45m, 1h…12h, 24h, 1d, 7d, 14d, 30d, 90d, 365d.
        Free plan: daily back 1 year, hourly back 1 day, no sub-hourly.
        """
        return self.public_request('GET', f'/tickers/{coin_id}/historical', self._clean({
            'start': start,
            'end': end,
            'limit': limit,
            'quote': quote,
            'interval': interval,
        }))

    # ── Global ────────────────────────────────────────────────────────────────

    def get_global(self):
        """GET /global  →  market-wide cap, volume, dominance, ATHs."""
        return self.public_request('GET', '/global')

    # ── Coins ─────────────────────────────────────────────────────────────────

    def get_coins(self):
        """
        GET /coins  →  identity + rank for every coin.
        ~7.5 MB on the free plan — the SDK never calls this; use get_coin()
        for one asset or get_tickers() for priced rows.
        """
        return self.public_request('GET', '/coins')

    def get_coin(self, coin_id: str):
        """
        GET /coins/{coin_id}  →  descriptive info: supply, tags, links, team,
        description, proof type, hashing algorithm. No price data.
        """
        return self.public_request('GET', f'/coins/{coin_id}')

    def get_coin_events(self, coin_id: str):
        """GET /coins/{coin_id}/events  →  conferences, releases, hard forks."""
        return self.public_request('GET', f'/coins/{coin_id}/events')

    def get_coin_exchanges(self, coin_id: str):
        """GET /coins/{coin_id}/exchanges  →  exchanges listing the coin, by volume share."""
        return self.public_request('GET', f'/coins/{coin_id}/exchanges')

    def get_coin_markets(self, coin_id: str):
        """GET /coins/{coin_id}/markets  →  every market (pair) for the coin."""
        return self.public_request('GET', f'/coins/{coin_id}/markets')

    # ── OHLCV ─────────────────────────────────────────────────────────────────

    def get_ohlcv_latest(self, coin_id: str, quote: str = None):
        """
        GET /coins/{coin_id}/ohlcv/latest  →  one row: the last FULL day.
        NOTE: this route rejects any param it does not know, so ``quote`` is
        only appended when explicitly requested (lowercase, as the route wants).
        """
        return self.public_request('GET', f'/coins/{coin_id}/ohlcv/latest', self._clean({
            'quote': quote,
        }))

    def get_ohlcv_today(self, coin_id: str, quote: str = None):
        """
        GET /coins/{coin_id}/ohlcv/today  →  one row: today so far.
        Same param caveat as get_ohlcv_latest.
        """
        return self.public_request('GET', f'/coins/{coin_id}/ohlcv/today', self._clean({
            'quote': quote,
        }))

    def get_ohlcv_historical(self, coin_id: str, start: str = None, end: str = None,
                             limit: int = None, interval: str = None,
                             quote: str = None):
        """
        GET /coins/{coin_id}/ohlcv/historical?start=&end=&interval=&quote=
        Free plan: only the last 24 hours, and only the ``24h`` interval —
        anything older/smaller returns an error payload naming the plan.
        """
        return self.public_request('GET', f'/coins/{coin_id}/ohlcv/historical', self._clean({
            'start': start,
            'end': end,
            'limit': limit,
            'interval': interval,
            'quote': quote,
        }))

    # ── Exchanges ─────────────────────────────────────────────────────────────

    def get_exchanges(self):
        """
        GET /exchanges  →  every exchange (~1141 rows, ~840 KB). No pagination;
        the ``limit`` param is accepted but ignored.
        """
        return self.public_request('GET', '/exchanges')

    def get_exchange(self, exchange_id: str):
        """GET /exchanges/{exchange_id}  →  one exchange with volume breakdown."""
        return self.public_request('GET', f'/exchanges/{exchange_id}')

    def get_exchange_markets(self, exchange_id: str):
        """GET /exchanges/{exchange_id}/markets  →  every market on the exchange."""
        return self.public_request('GET', f'/exchanges/{exchange_id}/markets')

    # ── Tags ──────────────────────────────────────────────────────────────────

    def get_tags(self):
        """GET /tags  →  categories (technical / functional) with coin counts."""
        return self.public_request('GET', '/tags')

    def get_tag(self, tag_id: str, additional_fields: str = None):
        """GET /tags/{tag_id}  →  one tag; pass 'coins,icos' to embed members."""
        return self.public_request('GET', f'/tags/{tag_id}', self._clean({
            'additional_fields': additional_fields,
        }))

    # ── Contracts ─────────────────────────────────────────────────────────────

    def get_contract_platforms(self):
        """
        GET /contracts  →  bare array of platform ids (coin ids), NOT objects.
        Verified live: ``["btc-bitcoin","eos-eos","eth-ethereum", …]``.
        """
        return self.public_request('GET', '/contracts')

    def get_contracts(self, platform_id: str):
        """GET /contracts/{platform_id}  →  every contract address on a platform."""
        return self.public_request('GET', f'/contracts/{platform_id}')

    def get_contract_ticker(self, platform_id: str, contract_address: str):
        """
        GET /contracts/{platform_id}/{contract_address}  →  the tick object for
        that contract (same shape as /tickers/{coin_id}).
        """
        return self.public_request(
            'GET', f'/contracts/{platform_id}/{contract_address}'
        )

    def get_contract_historical(self, platform_id: str, contract_address: str,
                                start: str, end: str = None, limit: int = None,
                                quote: str = None, interval: str = None):
        """GET /contracts/{platform_id}/{contract_address}/historical — as get_ticker_historical."""
        return self.public_request(
            'GET', f'/contracts/{platform_id}/{contract_address}/historical',
            self._clean({
                'start': start,
                'end': end,
                'limit': limit,
                'quote': quote,
                'interval': interval,
            })
        )

    # ── Tools ─────────────────────────────────────────────────────────────────

    def search(self, query: str, limit: int = None, categories: str = None,
               modifier: str = None):
        """
        GET /search/?q=  →  ``{currencies: [...], exchanges: [...], icos: [...],
        people: [...], tags: [...]}``.
        Trailing slash is canonical — omitting it costs a 301 round trip.
        ``modifier='symbol_search'`` matches on symbol only (currencies only),
        which is what symbol→id resolution wants.
        """
        return self.public_request('GET', '/search/', self._clean({
            'q': query,
            'c': categories,
            'modifier': modifier,
            'limit': limit,
        }))

    def convert_price(self, base_currency_id: str, quote_currency_id: str,
                      amount: float = 1):
        """
        GET /price-converter?base_currency_id=&quote_currency_id=&amount=
        →  ``{base_currency_id, quote_currency_id, price, amount, converted}``.
        Both ids must be CoinPaprika ids (``btc-bitcoin``), not symbols.
        """
        return self.public_request('GET', '/price-converter', self._clean({
            'base_currency_id': base_currency_id,
            'quote_currency_id': quote_currency_id,
            'amount': amount,
        }))

    # ── Key ───────────────────────────────────────────────────────────────────

    def get_key_info(self):
        """
        GET /key/info  →  plan name, activation flag, monthly usage.
        Pro host only — 404s on api.coinpaprika.com, and requires a key.
        """
        return self.public_request('GET', '/key/info')


# Quote currencies the API accepts on the `quotes`/`quote` params (docs).
QUOTES: List[str] = [
    'BTC', 'ETH', 'USD', 'EUR', 'PLN', 'KRW', 'GBP', 'CAD', 'JPY', 'RUB',
    'TRY', 'NZD', 'AUD', 'CHF', 'UAH', 'HKD', 'SGD', 'NGN', 'PHP', 'MXN',
    'BRL', 'THB', 'CLP', 'CNY', 'CZK', 'DKK', 'HUF', 'IDR', 'ILS', 'INR',
    'MYR', 'NOK', 'PKR', 'SEK', 'TWD', 'ZAR', 'VND', 'BOB', 'COP', 'PEN',
    'ARS', 'ISK',
]

# Historical-tick intervals the API accepts (availability is plan-gated).
INTERVALS: List[str] = [
    '5m', '10m', '15m', '30m', '45m',
    '1h', '2h', '3h', '6h', '12h',
    '24h', '1d', '7d', '14d', '30d', '90d', '365d',
]
