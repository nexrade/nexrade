"""Extended Exchange perpetual-futures REST client.

Extended (``https://extended.exchange``) is a self-custody perps DEX built by
an ex-Revolut team and settled on-chain on **Starknet** (mainnet) / **Starknet
Sepolia** (testnet). Hosts:

    mainnet  https://api.starknet.extended.exchange
    testnet  https://api.starknet.sepolia.extended.exchange

Every REST route lives under the ``/api/v1`` prefix and every response uses the
same envelope::

    {"status": "OK",    "data": ...}
    {"status": "ERROR", "error": {"code": "NOT_FOUND", "message": "..."}}

Note the asymmetry: the *market* routes carry a ``data`` payload, but
``GET /info/markets/{market}/stats`` and friends return it too, while several
user routes answer ``{"status": "OK"}`` with **no** ``data`` key at all (cancels
are asynchronous and report only acceptance).

Authentication is unusually asymmetric:

* **Reads** need nothing but an API key in the ``X-Api-Key`` header. There is
  NO HMAC signature anywhere in the read path — this client never computes one.
* **Writes** (place order, cancel, mass cancel) additionally require a Starknet
  SNIP-12 signature over a **StarkEx settlement** payload, produced from the
  account's private Stark key and pasted into the JSON body as
  ``settlement.{signature.r, signature.s, starkKey, collateralPosition}``.

``User-Agent`` is a mandatory header on both REST and WebSocket per the docs.

Because the settlement signature is an on-chain scheme, it is built in
:func:`build_order_settlement` and needs the Poseidon backend that
``starknet-py`` depends on (``poseidon-py``). Both are imported lazily inside
the signing helpers, so public-data users never pay for them and never need
them installed.
"""

import decimal
import os
import sys
from decimal import Decimal

import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(current_file)))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq  # noqa: E402


# ---------------------------------------------------------------------------
# Starknet / StarkEx settlement signing
# ---------------------------------------------------------------------------

# The Starknet domain for the settlement envelope. These values are FIXED by
# the exchange (they come from their own SDK config), not derived per-request:
#   mainnet  name="Perpetuals" version="v0" chainId="SN_MAIN" revision="1"
#   testnet  name="Perpetuals" version="v0" chainId="SN_SEPOLIA" revision="1"
STARK_DOMAIN_MAINNET = {
    'name': 'Perpetuals', 'version': 'v0', 'chainId': 'SN_MAIN', 'revision': '1',
}
STARK_DOMAIN_TESTNET = {
    'name': 'Perpetuals', 'version': 'v0', 'chainId': 'SN_SEPOLIA', 'revision': '1',
}

# SNIP-12 rev-2 envelope, hashing with **Poseidon** (not Pedersen — the old
# SNIP-12 v1 primitive). Three nested hashes:
#
#   struct  = Poseidon(ORDER_SELECTOR, positionId, baseAssetId, baseAmount,
#                      quoteAssetId, quoteAmount, feeAssetId, feeAmount,
#                      expiration, salt)
#   domain = Poseidon(DOMAIN_SELECTOR, name, version, chainId, revision)
#   digest = Poseidon("StarkNet Message", domain, publicKey, struct)
#
# The selectors are `selector!("...")` over the SNIP-12 type strings — i.e.
# starknet_keccak of the encoded type, NOT of the bare type name:
#
#   ORDER_SELECTOR  <- "Order"("position_id":"felt","base_asset_id":"AssetId",
#                  "base_amount":"i64","quote_asset_id":"AssetId",
#                  "quote_amount":"i64","fee_asset_id":"AssetId",
#                  "fee_amount":"u64","expiration":"Timestamp","salt":"felt")
#                  "PositionId"("value":"u32")"AssetId"("value":"felt")
#                  "Timestamp"("seconds":"u64")
#   DOMAIN_SELECTOR <- "StarknetDomain"("name":"shortstring",
#                  "version":"shortstring","chainId":"shortstring",
#                  "revision":"shortstring")
#
# Note the ORDER type is `Order`, not `LimitOrder`: limit orders, market
# orders and RFQ orders all settle through the same `Order` payload.
# (Extended also ships a `LimitOrder` struct carrying an extra
# source/receive position pair, but the order-placement path never uses it.)
#
# Every hashed member is reduced into the field first, so the signed amounts
# — negative on whichever leg is being paid — encode as `value mod p`.
STARK_MESSAGE_PREFIX = 'StarkNet Message'
STARK_DOMAIN_SELECTOR = 0x1ff2f602e42168014d405a94f75e8a93d640751d71d16311266e140d8b0a210
STARK_ORDER_SELECTOR = 0x36da8d51815527cabfaa9c982f564c80fa7429616739306036f1f9b608dd112

FIELD_PRIME = 2 ** 251 + 17 * 2 ** 192 + 1

# Collateral (USDC) resolution is 10^6 on both networks; the per-market
# `l2Config` overrides it when present.
COLLATERAL_RESOLUTION = 10 ** 6

# Settlement expiry buffer: the signed expiration is the order's own expiry
# plus 14 days. A short order lifetime therefore does NOT shorten the window
# in which the settlement stays valid.
SETTLEMENT_EXPIRY_BUFFER_MS = 14 * 24 * 60 * 60 * 1000

# `salt` is a 32-bit random value (StarkEx requires uniqueness, not sequence).
NONCE_MAX = 2 ** 32 - 1


def _to_felt(value):
    """Coerce ``0x``-hex / int / decimal str into a field element (Python int)."""
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lower().startswith('0x'):
        return int(text, 16)
    return int(text)


def _short_str(text):
    """Cairo short-string encoding: ASCII bytes, big-endian, as one felt.

    Domain members are short strings, so this is the raw byte value — NOT the
    keccak digest, and NOT an integer parse of the text.
    """
    text = str(text)
    if len(text) > 31:
        raise ValueError(f"short string cannot exceed 31 characters: {text!r}")
    return int.from_bytes(text.encode('ascii'), 'big')


def _poseidon(elements):
    """``poseidon_hash_many`` — the hashing primitive the envelope uses.

    ``poseidon-py`` is starknet-py's own backend, so prefer it directly; fall
    back to starknet-py's ``HashMethod`` facade and then to the module layout
    used before it was vendored.
    """
    elements = [int(e) % FIELD_PRIME for e in elements]
    try:
        from poseidon_py.poseidon_hash import poseidon_hash_many
        return poseidon_hash_many(elements)
    except ImportError:
        pass
    try:
        from starknet_py.hash.hash_method import HashMethod
        return HashMethod.POSEIDON.hash_many(elements)
    except ImportError:
        pass
    from starknet_py.hash.poseidon_hash import poseidon_hash_many  # pragma: no cover
    return poseidon_hash_many(elements)


def _stark_sign(msg_hash, private_key, public_key):
    """Sign a felt message hash with a Stark private key -> ``(r, s)``.

    This is the RAW ECDSA primitive. Do **not** reach for
    ``StarkCurveSigner.sign_message``: that helper prepends the SNIP-12
    message prefix, but our digest already commits to ``"StarkNet Message"``
    as its first Poseidon element, so prefixing again would sign a different
    value than the exchange expects. ``public_key`` is accepted for symmetry
    with the hash step — ECDSA recovers it from the signature anyway.
    """
    try:
        from starknet_py.hash.utils import message_signature
    except ImportError:  # pragma: no cover - older starknet-py layout
        pass
    else:
        # starknet-py >= 0.26 dropped the ``Signature`` class for this.
        r, s = message_signature(msg_hash=int(msg_hash), priv_key=int(private_key))
        return r, s

    from starknet_py.signature.signature import Signature  # pragma: no cover
    try:  # pragma: no cover - older starknet-py parameter spelling
        sig = Signature.signature(msg_hash=msg_hash, priv_key=private_key,
                                  pub_key=public_key)
    except TypeError:  # pragma: no cover
        sig = Signature.signature(msg_hash, private_key, public_key)
    return sig.r, sig.s


def domain_hash(domain):
    """Poseidon hash of the SNIP-12 domain.

    ``revision`` is declared as a short string in the type string but is
    hashed as its **integer** value — a quirk of the exchange's contracts, so
    the config carries it as ``'1'`` and it lands in the hash as ``1``.
    """
    return _poseidon([
        STARK_DOMAIN_SELECTOR,
        _short_str(domain['name']),
        _short_str(domain['version']),
        _short_str(domain['chainId']),
        int(_to_felt(domain['revision'])),
    ])


def order_hash(vault_id, synthetic_asset_id, synthetic_amount,
               collateral_asset_id, collateral_amount,
               fee_asset_id, fee_amount, expiration, nonce,
               public_key, domain):
    """Digest of the StarkEx ``Order`` settlement payload.

    ``msg = Poseidon("StarkNet Message", domainHash, publicKey, orderHash)``
    where ``orderHash`` is the Poseidon chain over the ``Order`` struct.

    Signed amounts may be negative (a BUY pays collateral and receives
    synthetic); each member is reduced mod the field prime before hashing.
    """
    struct_hash = _poseidon([
        STARK_ORDER_SELECTOR,
        _to_felt(vault_id),
        _to_felt(synthetic_asset_id),
        int(synthetic_amount),
        _to_felt(collateral_asset_id),
        int(collateral_amount),
        _to_felt(fee_asset_id),
        int(fee_amount),
        int(expiration),
        int(nonce),
    ])
    return _poseidon([
        _short_str(STARK_MESSAGE_PREFIX),
        domain_hash(domain),
        _to_felt(public_key),
        struct_hash,
    ])


def settlement_expiration(expiry_epoch_millis):
    """Signed expiration = ceil((order expiry + 14 days) / 1000), in SECONDS.

    Ceiling division mirrors the reference SDKs; a sub-second remainder must
    still land in the next second or the signed expiry would precede the order
    expiry.
    """
    total_ms = int(expiry_epoch_millis) + SETTLEMENT_EXPIRY_BUFFER_MS
    return (total_ms + 999) // 1000


def generate_nonce():
    """Fresh 32-bit ``salt`` for one order (StarkEx uniqueness, not sequence)."""
    import random
    return random.randint(0, NONCE_MAX)


def _decimal(value):
    """Exact ``Decimal`` for a JSON scalar — never route these through float."""
    return Decimal(str(value).strip())


def _round_stark(value, resolution, round_up):
    """``value * resolution`` → integer, rounding in the exchange's direction.

    BUY rounds every leg UP and SELL rounds them DOWN, so a fill can never
    settle for less than the client committed to. The fee always rounds UP.
    """
    context = decimal.Context(rounding=decimal.ROUND_UP if round_up
                              else decimal.ROUND_DOWN)
    product = context.multiply(_decimal(value), Decimal(int(resolution)))
    return int(product.to_integral(context=context))


def build_order_settlement(order, market, vault_id, private_key, public_key,
                           domain):
    """Return ``(order_hash_int, settlement_dict)`` for one order request.

    ``order`` needs ``market``/``side``/``qty``/``price``/``fee`` (decimal rate,
    e.g. ``"0.00025"``)/``nonce``/``expiryEpochMillis``. ``market`` is the raw
    ``/info/markets`` record — its ``l2Config`` carries the synthetic asset id
    and the two asset resolutions.

    The amounts hashed are the ones the exchange actually settles::

        syntheticAmount  = +/- qty * 10**syntheticResolution
        collateralAmount = -/+ price * qty * 10**collateralResolution
        feeAmount        = ceil(feeRate * price * qty * 10**collateralResolution)

    with the sign pair (+synthetic / -collateral) for BUY and the mirror for
    SELL. The rounding direction is signed-side dependent, so this uses
    ``Decimal`` throughout — float arithmetic lands on the wrong unit often
    enough to matter (a 0.001 BTC fill at 43445.1168 must settle 43_445_117
    micro-units on a BUY and 43_445_116 on a SELL).

    The order ``id`` is *not* part of the signed payload, so callers may
    substitute their own external id.
    """
    l2 = market.get('l2Config') or {}
    synthetic_asset_id = l2.get('syntheticId')
    synthetic_resolution = int(l2.get('syntheticResolution') or 1)
    collateral_asset_id = l2.get('collateralId') or '0x1'
    collateral_resolution = int(l2.get('collateralResolution')
                                or COLLATERAL_RESOLUTION)
    if not synthetic_asset_id:
        raise ValueError(f"market {order.get('market')!r} has no l2Config.syntheticId")

    qty = _decimal(order['qty'])
    price = _decimal(order['price'])
    fee_rate = _decimal(order.get('fee') or 0)

    is_buy = str(order.get('side', '')).upper() == 'BUY'
    synthetic_amount = _round_stark(qty, synthetic_resolution, is_buy)
    collateral_amount = _round_stark(qty * price, collateral_resolution, is_buy)
    # Fees are charged on the notional and always go UP to the next collateral
    # unit — rounding down would under-sign and get the order rejected.
    fee_amount = _round_stark(fee_rate * qty * price, collateral_resolution, True)

    if is_buy:
        collateral_amount = -collateral_amount
    else:
        synthetic_amount = -synthetic_amount

    expiration = settlement_expiration(order['expiryEpochMillis'])

    digest = order_hash(
        vault_id, synthetic_asset_id, synthetic_amount,
        collateral_asset_id, collateral_amount,
        collateral_asset_id, fee_amount,
        expiration, int(order['nonce']), public_key, domain,
    )

    r, s = _stark_sign(digest, _to_felt(private_key), _to_felt(public_key))
    settlement = {
        'signature': {'r': hex(r), 's': hex(s)},
        'starkKey': hex(_to_felt(public_key)),
        'collateralPosition': int(_to_felt(vault_id)),
    }
    return digest, settlement


class ExtendedFutureApi:
    MAINNET_URL = "https://api.starknet.extended.exchange"
    TESTNET_URL = "https://api.starknet.sepolia.extended.exchange"

    PREFIX = "/api/v1"

    def __init__(self, api_key="", private_key="", public_key="", vault_id="",
                 timeout=20, scraping=requests, proxies=None, save_header=False,
                 testnet=False):
        """
        Args:
            api_key (str):      Extended API key -> ``X-Api-Key`` header. Read
                               access only; it cannot place or cancel orders.
            private_key (str):  Stark private key (hex) used to sign the
                               StarkEx settlement on writes.
            public_key (str):   Stark public key (hex). Passed through verbatim
                               rather than derived — sub-account keys are
                               registered explicitly and may not equal the
                               value derived from ``private_key``.
            vault_id (str|int): StarkEx vault (position) id for the sub-account,
                               echoed back as ``settlement.collateralPosition``.
            timeout (int):      request timeout in seconds.
            scraping:           session/library used for PUBLIC endpoints.
            proxies (dict):     proxy settings.
            save_header (bool): keep last response headers on ``self.header``.
            testnet (bool):     use the Sepolia host.
        """
        self.api_key = api_key or ""
        self.private_key = private_key or ""
        self.public_key = public_key or ""
        self.vault_id = vault_id or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.testnet = testnet
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # Read auth is just the API key — there is no signature to compute.
        self.session = pyureq.Session()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _query_string(params):
        """``k=v&k2=v2`` in INSERTION order, ``None`` values dropped.

        Several routes take REPEATED keys rather than arrays — e.g.
        ``GET /user/positions?market=BTC-USD&market=ETH-USD`` — and the docs
        spell them as ``?market={market}&market2``. A list value is therefore
        expanded into repeated keys instead of being handed to ``requests``,
        which would serialize it as ``market=A&market=B`` anyway but with its
        own (unpredictable) indexing for dicts.
        """
        if not params:
            return ''
        parts = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    if item is None:
                        continue
                    parts.append(f"{key}={item}")
            else:
                if isinstance(value, bool):
                    value = 'true' if value else 'false'
                parts.append(f"{key}={value}")
        return '&'.join(parts)

    @staticmethod
    def _body_string(params):
        import json
        import orjson
        if params is None or params == {} or params == []:
            return ''
        return orjson.dumps(params).decode('utf-8')

    def _path(self, endpoint):
        if not endpoint.startswith('/'):
            endpoint = '/' + endpoint
        return f"{self.PREFIX}{endpoint}"

    def _base_headers(self):
        # User-Agent is documented as MANDATORY on REST and WebSocket alike.
        headers = {
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'User-Agent': 'nexrade/1.0',
        }
        if self.api_key:
            headers['X-Api-Key'] = self.api_key
        return headers

    def _finish(self, response):
        if self.save_header:
            self.header = dict(response.headers)
        try:
            return response.json()
        except Exception:
            # A rejected API key answers HTTP 401 with an EMPTY body, so there
            # is no envelope to parse — surface the status instead of letting a
            # bare JSONDecodeError reach the caller. Never raises.
            status = getattr(response, 'status_code', '?')
            body = (getattr(response, 'text', '') or '').strip()[:300]
            return {
                'status': 'ERROR',
                'error': f'HTTP {status}' + (f': {body}' if body else ''),
                'statusCode': status,
            }

    def public_request(self, method, path, params=None):
        """Public request — uses ``self.scraping`` (caller-configurable).

        ``_finish`` calls ``.json()``, which raises on a non-JSON error page
        (Cloudflare HTML, a proxy 502). Public SDK methods must never raise, so
        every failure here degrades to ``{"error": <text>}`` and the SDK's
        ``log_error`` handles it like any other error.
        """
        url = self.base_url + path
        query = self._query_string(params)
        if query:
            url = f"{url}?{query}"
        try:
            response = self.scraping.request(method, url,
                                             headers=self._base_headers(),
                                             timeout=self.timeout,
                                             proxies=self.proxies)
        except Exception as e:
            return {"error": str(e)}
        try:
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, method, path, params=None):
        """Authenticated request — uses ``self.session`` (pyureq.Session).

        Extended's auth is header-only (``X-Api-Key``); the method name is kept
        for repo consistency with every other client. Note the API key rides
        on public reads too, so this only matters once you actually want the
        pyureq transport (connection-pool / TLS hygiene) for account calls.
        """
        method_upper = method.upper()
        query = self._query_string(params) if method_upper in ('GET', 'DELETE') else ''
        body = '' if method_upper in ('GET', 'DELETE') else self._body_string(params)

        url = self.base_url + path
        if query:
            url = f"{url}?{query}"

        kwargs = dict(headers=self._base_headers(), timeout=self.timeout,
                      proxies=self.proxies)
        if body:
            kwargs['data'] = body
        try:
            response = self.session.request(method_upper, url, **kwargs)
        except Exception as e:
            return {"error": str(e)}
        try:
            return self._finish(response)
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------

    def get_markets(self, params):
        """All markets w/ live stats + trading config. GET /info/markets"""
        return self.public_request('GET', self._path('/info/markets'), params)

    def get_assets(self, params):
        """Registered assets + StarkEx ids/resolutions. GET /info/assets"""
        return self.public_request('GET', self._path('/info/assets'), params)

    def get_asset_price(self, params):
        """Oracle/index price for one asset. GET /info/assets/{asset}/price"""
        asset = params.get('asset') if params else None
        if not asset:
            return {"error": "asset is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'asset'}
        return self.public_request(
            'GET', self._path(f'/info/assets/{asset}/price'), rest)

    def get_market_stats(self, params):
        """24h stats + mark/index/funding for ONE market. GET /info/markets/{market}/stats"""
        market = params.get('market') if params else None
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'market'}
        return self.public_request(
            'GET', self._path(f'/info/markets/{market}/stats'), rest)

    def get_orderbook(self, params):
        """Order book for one market. GET /info/markets/{market}/orderbook"""
        market = params.get('market') if params else None
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'market'}
        return self.public_request(
            'GET', self._path(f'/info/markets/{market}/orderbook'), rest)

    def get_trades(self, params):
        """Recent public trades. GET /info/markets/{market}/trades"""
        market = params.get('market') if params else None
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'market'}
        return self.public_request(
            'GET', self._path(f'/info/markets/{market}/trades'), rest)

    def get_candles(self, params):
        """OHLCV. GET /info/candles/{market}/{candleType}

        ``candleType`` is ``trades`` (last price), ``mark-prices`` or
        ``index-prices``. ``interval`` AND ``limit`` are both mandatory — the
        route 400s without either, and only string intervals like ``1m``/``1h``
        resolve (``1w``/``1M`` are rejected server-side). DESCENDING.
        """
        market = params.get('market') if params else None
        candle_type = params.get('candleType', 'trades') if params else 'trades'
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items()
                if k not in ('market', 'candleType')}
        return self.public_request(
            'GET', self._path(f'/info/candles/{market}/{candle_type}'), rest)

    def get_funding_history(self, params):
        """Applied hourly funding rates. GET /info/{market}/funding"""
        market = params.get('market') if params else None
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'market'}
        return self.public_request(
            'GET', self._path(f'/info/{market}/funding'), rest)

    def get_open_interest_history(self, params):
        """Open-interest history. GET /info/{market}/open-interests"""
        market = params.get('market') if params else None
        if not market:
            return {"error": "market is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'market'}
        return self.public_request(
            'GET', self._path(f'/info/{market}/open-interests'), rest)

    # ------------------------------------------------------------------
    # Account (private, API key only)
    # ------------------------------------------------------------------

    def get_account_info(self, params):
        """Sub-account detail incl. l2Key/l2Vault. GET /user/account/info"""
        return self.sign_request('GET', self._path('/user/account/info'), params)

    def get_sub_accounts(self, params):
        """Sub-accounts of the wallet. GET /user/accounts"""
        return self.sign_request('GET', self._path('/user/accounts'), params)

    def get_balance(self, params):
        """Collateral balance/equity. GET /user/balance"""
        return self.sign_request('GET', self._path('/user/balance'), params)

    def get_positions(self, params):
        """Open positions. GET /user/positions (?market=a&market=b)"""
        return self.sign_request('GET', self._path('/user/positions'), params)

    def get_positions_history(self, params):
        """Closed positions. GET /user/positions/history"""
        return self.sign_request('GET', self._path('/user/positions/history'), params)

    def get_open_orders(self, params):
        """Working orders. GET /user/orders"""
        return self.sign_request('GET', self._path('/user/orders'), params)

    def get_orders_history(self, params):
        """Terminal orders. GET /user/orders/history"""
        return self.sign_request('GET', self._path('/user/orders/history'), params)

    def get_order(self, params):
        """One order by internal id. GET /user/orders/{id}"""
        order_id = params.get('id') if params else None
        if not order_id:
            return {"error": "id is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'id'}
        return self.sign_request('GET', self._path(f'/user/orders/{order_id}'), rest)

    def get_order_by_external_id(self, params):
        """One order by user-assigned id. GET /user/orders/external/{externalId}"""
        external_id = params.get('externalId') if params else None
        if not external_id:
            return {"error": "externalId is required"}
        rest = {k: v for k, v in (params or {}).items() if k != 'externalId'}
        return self.sign_request(
            'GET', self._path(f'/user/orders/external/{external_id}'), rest)

    def get_user_trades(self, params):
        """Own fills. GET /user/trades"""
        return self.sign_request('GET', self._path('/user/trades'), params)

    def get_leverage(self, params):
        """Current leverage per market. GET /user/leverage"""
        return self.sign_request('GET', self._path('/user/leverage'), params)

    def get_fees(self, params):
        """Maker/taker/builder fee rates. GET /user/fees"""
        return self.sign_request('GET', self._path('/user/fees'), params)

    def set_leverage(self, params):
        """Update leverage. PATCH /user/leverage

        Not an order-management route, so it needs only the API key (spot
        markets accept 1 only).
        """
        return self.sign_request('PATCH', self._path('/user/leverage'), params)

    # ------------------------------------------------------------------
    # Orders (private, Stark-signed)
    # ------------------------------------------------------------------

    def place_order(self, params):
        """Place a signed order. POST /user/order

        The body must already carry ``settlement`` — build it with
        :func:`build_order_settlement`. RFQ markets (``market.isRfq``, the
        large majority of listings) must go to the RFQ route instead; use
        :meth:`place_rfq_order` there. The two paths are mutually exclusive and
        mismatching them is rejected with ``ActionNotAllowed``.
        """
        return self.sign_request('POST', self._path('/user/order'), params)

    def place_rfq_order(self, params):
        """Place a signed order on an RFQ market. POST /user/order/rfq

        Same body/signature as :meth:`place_order`, but rate-limited to
        1 request/second.
        """
        return self.sign_request('POST', self._path('/user/order/rfq'), params)

    def cancel_order(self, params):
        """Cancel one order by internal id. DELETE /user/order/{id}"""
        order_id = params.get('id') if params else None
        if not order_id:
            return {"error": "id is required"}
        return self.sign_request('DELETE', self._path(f'/user/order/{order_id}'), None)

    def cancel_order_by_external_id(self, params):
        """Cancel one order by user-assigned id. DELETE /user/order?externalId="""
        external_id = params.get('externalId') if params else None
        if not external_id:
            return {"error": "externalId is required"}
        return self.sign_request(
            'DELETE', self._path('/user/order'), {'externalId': external_id})

    def mass_cancel(self, params):
        """Cancel many orders by id / market / everything. POST /user/order/massCancel

        All fields optional but at least one required: ``orderIds``,
        ``externalOrderIds``, ``markets``, ``cancelAll``.
        """
        return self.sign_request('POST', self._path('/user/order/massCancel'), params)