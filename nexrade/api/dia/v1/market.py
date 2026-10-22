import requests
from typing import Any, Dict, Optional

import pyureq


class DiaApi:
    """
    Thin REST + GraphQL client for DIA's free crypto data API
    (https://api.diadata.org).

    All routes are public and unauthenticated — no API key, no registration.
    ``api_key`` is accepted for config parity with the other providers and sent
    as a bearer token when present, so a future paid tier works without touching
    call sites.

    Two transports, because DIA serves two API styles off one host:

    * REST under ``/v1/…`` — ``public_request``.
    * GraphQL at ``POST /graphql/query`` — ``graphql_request``. Note the path:
      ``/graphql`` 301s to ``/graphql/``, which serves the GraphiQL **HTML**
      playground for every verb and content type. POSTing a query there returns
      an HTML page, not JSON. The real endpoint is ``/graphql/query`` (that is
      what the playground's own ``graphQLFetcher`` posts to).

    Failure shapes this client has to cope with, all seen live:

    * ``{"errorcode": 404, "errormessage": "no quotation available"}`` — the
      REST error envelope (JSON, HTTP 404).
    * ``404 page not found`` as **plain text** for a malformed path — so
      ``response.json()`` raises; ``public_request`` returns
      ``{'error': <status>, 'html_error': <snippet>}`` instead of propagating.
    * ``{"errors": [...]}`` with HTTP **200** from GraphQL — including a
      server-side ``panic occurred: runtime error: invalid memory address or nil
      pointer dereference`` from ``GetChart``/``GetChartMeta``, which are
      currently broken upstream on the free tier.

    There is no testnet; ``TESTNET_URL`` mirrors ``MAINNET_URL`` so the
    ``testnet`` flag is a no-op (repo convention).
    """

    MAINNET_URL = 'https://api.diadata.org'
    TESTNET_URL = MAINNET_URL

    REST_PREFIX = '/v1'
    # NOT '/graphql' and not '/graphql/' — both serve the GraphiQL HTML page.
    GRAPHQL_PATH = '/graphql/query'

    def __init__(self, api_key: Optional[str] = None, timeout: int = 20,
                 scraping=requests, proxies: Optional[Dict] = None,
                 testnet: bool = False):
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.scraping = scraping
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # DIA's free tier is latency-dominated: a fresh TLS handshake per call
        # measures ~1.2s versus ~0.25s on a reused connection, and
        # get_markets()/get_trending() fan out ONE REQUEST PER SYMBOL (there is
        # no bulk quotation route). Reuse a Session when the caller left the
        # default transport; a custom `scraping` is honoured verbatim so the
        # repo-wide "swap the public transport" contract still holds.
        self._session = requests.Session() if scraping is requests else None
        self._transport = self._session if self._session is not None else scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern).
        self.session = pyureq.Session()

    def close(self):
        """Release the pooled connection (no-op when a custom transport is used)."""
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass

    # ── Internal ──────────────────────────────────────────────────────────────

    def _headers(self, json_body: bool = False) -> Dict[str, str]:
        headers = {'Accept': 'application/json'}
        if json_body:
            headers['Content-Type'] = 'application/json'
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        return headers

    @staticmethod
    def _non_json_error(response) -> Dict[str, Any]:
        text = ''
        try:
            text = (response.text or '')[:200]
        except Exception:
            pass
        return {
            'error': getattr(response, 'status_code', 0),
            'html_error': text,
        }

    def public_request(self, method: str, path: str, params: dict = None) -> Any:
        """Public REST request. Never raises on a non-JSON body."""
        url = self.base_url + path
        kwargs: Dict[str, Any] = {
            'headers': self._headers(),
            'params': params,
            'timeout': self.timeout,
        }
        if self.proxies:
            kwargs['proxies'] = self.proxies
        response = self._transport.request(method, url, **kwargs)
        try:
            return response.json()
        except Exception:
            return self._non_json_error(response)

    def graphql_request(self, query: str, variables: dict = None) -> Any:
        """POST a GraphQL document to ``/graphql/query``.

        GraphQL reports failures inside a HTTP 200 body as ``{"errors": [...]}``,
        so this returns the parsed envelope and lets the caller's
        ``is_success`` reject it — raising here would hide upstream panics
        (which ``GetChart`` currently produces) behind a transport error.
        """
        url = self.base_url + self.GRAPHQL_PATH
        payload: Dict[str, Any] = {'query': query}
        if variables:
            payload['variables'] = variables
        kwargs: Dict[str, Any] = {
            'headers': self._headers(json_body=True),
            'json': payload,
            'timeout': self.timeout,
        }
        if self.proxies:
            kwargs['proxies'] = self.proxies
        response = self._transport.request('POST', url, **kwargs)
        try:
            return response.json()
        except Exception:
            return self._non_json_error(response)

    # ── REST (public) — every method takes (self, params) ─────────────────────

    def get_quotation(self, params):
        """Price by SYMBOL. GET /v1/quotation/{symbol}

        Lookup is CASE-SENSITIVE and symbols are not unique: ``btc`` resolves to
        an unrelated Ethereum token worth $0.025, while ``BTC`` is Bitcoin. The
        SDK uppercases before calling; query by address when it matters.
        """
        params = dict(params or {})
        symbol = params.pop('symbol', '')
        return self.public_request('GET', f'{self.REST_PREFIX}/quotation/{symbol}',
                                   params or None)

    def get_asset_quotation(self, params):
        """Price by contract address. GET /v1/assetQuotation/{blockchain}/{address}

        The dependable lookup: an address maps to exactly one asset. The zero
        address resolves to the chain's native coin (Ethereum/0x000… → ETH).
        """
        params = dict(params or {})
        blockchain = params.pop('blockchain', '')
        address = params.pop('address', '')
        return self.public_request(
            'GET',
            f'{self.REST_PREFIX}/assetQuotation/{blockchain}/{address}',
            params or None)

    def get_exchanges(self, params):
        """Exchange list. GET /v1/exchanges

        ``[{Name, Volume24h, Trades, Pairs, Type(CEX|DEX), Blockchain,
        ScraperActive}]`` — DIA's own scrape coverage, not a market ranking.
        """
        return self.public_request('GET', f'{self.REST_PREFIX}/exchanges',
                                   dict(params or {}) or None)

    def get_symbols(self, params):
        """Every symbol DIA can quote. GET /v1/symbols → bare list of strings.

        Live: 796 entries in DIA's own listing order (BTC, ETH, USDC, SOL, XRP,
        USDT, NEAR, UNI, DOGE, …) — NOT market-cap ranked (USDC precedes SOL,
        NEAR precedes ADA), so callers must rank fetched rows themselves.
        """
        return self.public_request('GET', f'{self.REST_PREFIX}/symbols',
                                   dict(params or {}) or None)

    def get_blockchains(self, params):
        """Every supported chain. GET /v1/blockchains → bare list of strings."""
        return self.public_request('GET', f'{self.REST_PREFIX}/blockchains',
                                   dict(params or {}) or None)

    # ── GraphQL (public) ──────────────────────────────────────────────────────

    def get_supply(self, params):
        """Circulating supply for one symbol → a single Supply object.

        ``{Symbol, Name, Supply, CirculatingSupply, Source, Time}``. ``Source``
        is the upstream provider DIA reads supply from (live: "Coingecko").
        DIA's REST quotation carries no supply or market cap, so this is the
        only way to value an asset.
        """
        params = dict(params or {})
        symbol = params.pop('symbol', '')
        query = ('{ GetSupply(symbol: "%s") { Symbol Name Supply '
                 'CirculatingSupply Source Time } }' % symbol)
        return self.graphql_request(query)

    def get_supplies(self, params):
        """All supply records for a symbol → a list (one per tracked source)."""
        params = dict(params or {})
        symbol = params.pop('symbol', '')
        query = ('{ GetSupplies(symbol: "%s") { Symbol Name Supply '
                 'CirculatingSupply Source Time } }' % symbol)
        return self.graphql_request(query)

    def get_chart(self, params):
        """Historical filtered price series. BROKEN UPSTREAM on the free tier.

        Kept so the route is documented in code rather than rediscovered: every
        ``filter`` (VWAP/EMA/TWAP), both time formats (RFC3339 and unix), and
        with or without ``Address``/``BlockChain`` returns HTTP 200 with
        ``{"errors": [{"message": "panic occurred: runtime error: invalid memory
        address or nil pointer dereference"}]}``. ``GetChartMeta`` panics the
        same way. Re-check before relying on it — there is no OHLCV anywhere in
        DIA's free API.
        """
        params = dict(params or {})
        symbol = params.pop('symbol', '')
        filt = params.pop('filter', 'VWAP')
        block = int(params.pop('block_duration_seconds', 300))
        start = params.pop('start_time', '')
        end = params.pop('end_time', '')
        query = ('{ GetChart(filter: "%s", BlockDurationSeconds: %d, Symbol: "%s", '
                 'StartTime: "%s", EndTime: "%s") { Symbol Value Time } }'
                 % (filt, block, symbol, start, end))
        return self.graphql_request(query)
