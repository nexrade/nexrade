import base64
import hashlib
import hmac
import os
import sys
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

import requests

current_file = os.path.abspath(__file__)
project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(current_file)))
)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import pyureq


class HotcoinFutureApi:
    """Low-level REST client for the Hotcoin USDT-M perpetual contract API.

    Request host is ``https://api-ct.hotcoin.fit``. There is no separate
    testnet host (test contracts, when enabled, ride the same host behind
    the ``env=1`` param), so ``TESTNET_URL`` mirrors mainnet and the flag is
    a harmless no-op — matching the repo-wide convention.

    Auth (Huobi-style query signing, same lineage as the spot client but on
    the contract platform's own gateway — two deliberate divergences):

      - Auth params: ``AccessKeyId``, ``SignatureMethod=HmacSHA256``,
        ``SignatureVersion=2``, ``Timestamp`` (UTC ms+Z, e.g.
        ``2017-05-11T16:22:06.123Z``).
      - **SIGN_HOST quirk**: the doc's canonicalization signs the host
        ``api.hotcoin.top`` — NOT the request host ``api-ct.hotcoin.fit``.
        The platform's own WebSocket login demo signs
        ``api.ws.contract.hotcoin.top`` the same way, so the ``*.hotcoin.top``
        family is the canonical signing host here. Kept as a class constant
        so it is a one-line flip if a live authenticated call ever says
        otherwise.
      - **SIGN_METHOD**: the futures doc enumerates GET/POST/DELETE as the
        signed verb (and the fresh WS demo signs its real verb, ``WSS``),
        so — unlike the spot client, whose doc example signed POSTs with
        ``GET\\n`` — the real HTTP verb is signed by default. Set
        ``SIGN_METHOD = 'GET'`` to force the spot-style always-GET payload.

    Signature payload:
    ``{verb}\\napi.hotcoin.top\\n{path}\\n{sorted urlencoded query}``
    HMAC-SHA256 → Base64 → ``Signature`` query param. Only QUERY params
    participate (ASCII-sorted, URI-encoded, uppercase hex, space→%20 via
    ``quote_via=quote``); POST/DELETE JSON bodies are never signed.

    Business params travel in the JSON body for order endpoints (unlike the
    spot API, which put everything in the query string); a few POST
    endpoints (change-margin, setting) carry business params in the query
    with an empty body — the docs are followed per-endpoint below.

    Every endpoint method takes ``(self, params)``. Path params
    (``contractCode``, ``id``) and the optional ``body`` key are extracted
    from the dict; everything else becomes the (signed) query string.
    """

    MAINNET_URL = "https://api-ct.hotcoin.fit"
    TESTNET_URL = "https://api-ct.hotcoin.fit"  # no separate contract testnet

    # Canonical host inside the signature payload (doc-mandated; differs
    # from the request host — see class docstring).
    SIGN_HOST = "api.hotcoin.top"
    # None → sign with the real HTTP verb; 'GET' → spot-style always-GET.
    SIGN_METHOD = None

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
        # Accepted for credential-shape parity with the other SDKs; the
        # perpetual API has no withdraw endpoints, so no XH-PASSPHRASE
        # header is ever sent.
        self.passphrase = passphrase or ""
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session is the dedicated session for authenticated
        # requests (repo-wide pattern). ``self.scraping`` stays on public
        # reads so callers can swap proxies/retries without touching auth.
        self.session = pyureq.Session()

    # ── Internal helpers ──────────────────────────────────────────────

    @staticmethod
    def _split(params):
        """Pop path params + JSON body out of the caller's params dict."""
        params = dict(params or {})
        code = params.pop('contractCode', None)
        order_id = params.pop('id', None)
        body = params.pop('body', None)
        return code, order_id, body, params

    def public_request(self, method: str, path: str, params: dict):
        """Public request — uses self.scraping (configurable session)."""
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params,
                                         timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.scraping.post(url, json=params,
                                          timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def _timestamp(self) -> str:
        # Doc example format: 2017-05-11T16:22:06.123Z (UTC, ms + Z).
        now = datetime.now(timezone.utc)
        return now.strftime('%Y-%m-%dT%H:%M:%S.') + f'{now.microsecond // 1000:03d}Z'

    def sign_request(self, method: str, path: str, params: dict, body=None):
        """Authenticated request — uses self.session (pyureq.Session).

        ``params`` are the (signed) query params — auth params are added
        here; ``body`` is sent as unsigned JSON for POST/DELETE.
        """
        try:
            params = dict(params or {})
            params.update({
                'AccessKeyId': self.api_key,
                'SignatureMethod': 'HmacSHA256',
                'SignatureVersion': '2',
                'Timestamp': self._timestamp(),
            })
            query = urlencode(sorted(params.items()), quote_via=quote)
            verb = self.SIGN_METHOD or method.upper()
            payload = f"{verb}\n{self.SIGN_HOST}\n{path}\n{query}"
            signature = base64.b64encode(hmac.new(
                self.secret.encode('utf-8'),
                payload.encode('utf-8'),
                hashlib.sha256,
            ).digest()).decode('utf-8')
            params['Signature'] = signature

            req_headers = {'Accept': 'application/json'}
            url = self.base_url + path
            if method == "GET":
                resp = self.session.get(url, params=params, headers=req_headers,
                                        timeout=self.timeout, proxies=self.proxies)
            elif method == "DELETE":
                resp = self.session.delete(url, params=params, headers=req_headers,
                                           json=body, timeout=self.timeout,
                                           proxies=self.proxies)
            else:
                resp = self.session.post(url, params=params, headers=req_headers,
                                         json=body, timeout=self.timeout,
                                         proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (unauthenticated) — all (self, params) ────────────

    def get_contracts(self, params):
        # params: {} — GET /api/v1/perpetual/public
        # data: [per-contract nav rows: code, codeDisplayName, base, quote,
        #        direction 0 linear/1 inverse, unitAmount (contract face),
        #        minQuoteDigit (price decimals), minTradeDigit, maxLever,
        #        minTradeUnit, price, high, low, fluctuation (%), fund,
        #        markPrice, indexPrice, amount24 (contracts), size24 (quote),
        #        totalPosition, env, tradeStatus]
        return self.public_request("GET", "/api/v1/perpetual/public", params)

    def get_contracts_gecko(self, params):
        # params: {} — GET /api/v1/perpetual/public/contracts
        # CoinGecko-style tickers; data: [{tickerId 'BTC_USDT', bid, ask,
        #   lastPrice, high, low, baseVolume, targetVolume, fundingRate,
        #   nextFundingRate, nextFundingRateTimestamp, openInterest,
        #   indexPrice, productType, contractType}]
        return self.public_request("GET", "/api/v1/perpetual/public/contracts", params)

    def get_candles(self, params):
        # params: {'contractCode','kline' (1min,3min,5min,15min,30min,1hour,
        #   2hour,4hour,6hour,12hour,day,week),'since'? ms,'size'?,'klineType'?
        #   1 last/2 mark/3 index}
        # data: [[ts_ms, LOW, HIGH, OPEN, CLOSE, vol(contracts),
        #   quote_amount], ...] ascending — NOTE the non-standard l/h/o/c
        #   order (live-verified).
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/candles", params)

    def get_orderbook(self, params):
        # params: {'contractCode','size'?}
        # NO envelope: {"asks": [[price, size, cumSize]...], "bids": [...]}
        # asks ascending / bids descending; sizes in contracts.
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/products/{code}/orderbook", params)

    def get_fills(self, params):
        # params: {'contractCode'} — recent public trades, newest first.
        # data: [[price, size(contracts), 'long'|'short' (TAKER side),
        #   ts_ms, id(always 0)], ...]
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/fills", params)

    def get_index_info(self, params):
        # params: {'contractCode'} — data: {components[], index, indexPrice, time}
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/indexInfo", params)

    def get_fee_rate(self, params):
        # params: {'contractCode','page'?,'pageSize'?} — funding-fee history.
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/fee-rate", params)

    def get_premium_index(self, params):
        # params: {'contractCode'} — data: {markPrice, indexPrice, lastPrice,
        #   lastFeeRate (current funding), estimateFeeRate (predicted), time,
        #   totalPosition}
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/premiumIndex", params)

    def get_lever_gears(self, params):
        # params: {'contractCode'} — risk-limit gears (live-verified public,
        # despite the doc listing auth params): data: [{gear, lever,
        #   entryRate, maintainRate, minOpenAmount, maxOpenAmount}]
        code, _, _, params = self._split(params)
        return self.public_request(
            "GET", f"/api/v1/perpetual/public/{code}/lever-gears", params)

    def get_server_time(self, params):
        # params: {} — {"epoch","iso","timestamp" ms} (no envelope)
        return self.public_request("GET", "/api/v1/perpetual/public/time", params)

    # ── Account (authenticated) — all (self, params) ──────────────────

    def get_account_assets(self, params):
        # params: {'contractCode'?} — with code: per-contract margin account
        # (bare dict: accountRights, availableMargin, orderMargin,
        #  positionMargin, realizedSurplus, unRealizedSurplus, currencyCode);
        # without: bare LIST of per-currency assets (availableBalance,
        #  frozenBalance, positionAccountRights, orderMargin, ...).
        code, _, _, params = self._split(params)
        path = "/api/v1/perpetual/account/assets"
        if code:
            path += f"/{code}"
        return self.sign_request("GET", path, params)

    def get_deal_record(self, params):
        # params: {'contractCode'?,'startDate'? ms,'endDate'? ms,'page'?,
        #   'pageSize'? (def 20),'startId'?,'endId'?}
        # GET /api/v1/perpetual/bills/deal-record — envelope; data.data rows:
        # {amount, price, size (value), profit, fee, detailSide, makerTaker,
        #  orderId, createDate 'YYYY-MM-DD HH:MM:SS', contractCode}
        return self.sign_request("GET", "/api/v1/perpetual/bills/deal-record", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────

    def place_order(self, params):
        # params: {'contractCode', 'body': {type 10 limit/11 market,
        #   side open_long|open_short|close_long|close_short, price? (limit),
        #   amount int contracts, beMaker? 0/1 (post-only), positionId?}}
        # Returns bare {"id": "<order_id>"} (no envelope).
        code, _, body, params = self._split(params)
        return self.sign_request(
            "POST", f"/api/v1/perpetual/products/{code}/order", params, body=body)

    def batch_order(self, params):
        # params: {'contractCode', 'body': [ {type, side, amount, price?,
        #   beMaker?, ioc?, tag?, positionId?}, ... ]}
        # Returns bare [{"orderId": ..., "tag": ...}, ...].
        code, _, body, params = self._split(params)
        return self.sign_request(
            "POST", f"/api/v1/perpetual/products/{code}/batch-order", params, body=body)

    def cancel_order(self, params):
        # params: {'contractCode','id'} — DELETE .../order/{id}
        # Envelope {"code":200,"msg":"success","data":null}.
        code, order_id, _, params = self._split(params)
        return self.sign_request(
            "DELETE", f"/api/v1/perpetual/products/{code}/order/{order_id}", params)

    def cancel_orders(self, params):
        # params: {'contractCode'} — DELETE .../orders (cancel ALL for symbol)
        code, _, _, params = self._split(params)
        return self.sign_request(
            "DELETE", f"/api/v1/perpetual/products/{code}/orders", params)

    def batch_cancel_orders(self, params):
        # params: {'contractCode','body': [id1, id2, ...]} —
        # DELETE .../batch-delete-order with a JSON list body.
        code, _, body, params = self._split(params)
        return self.sign_request(
            "DELETE", f"/api/v1/perpetual/products/{code}/batch-delete-order",
            params, body=body)

    def cancel_condition_order(self, params):
        # params: {'contractCode','id'} — DELETE .../order/condition/{id}
        code, order_id, _, params = self._split(params)
        return self.sign_request(
            "DELETE",
            f"/api/v1/perpetual/products/{code}/order/condition/{order_id}",
            params)

    def cancel_condition_orders(self, params):
        # params: {'contractCode','ids': [..]} — DELETE .../orders/condition
        code, _, _, params = self._split(params)
        return self.sign_request(
            "DELETE", f"/api/v1/perpetual/products/{code}/orders/condition", params)

    def get_order(self, params):
        # params: {'contractCode','id'} — GET .../{contractCode}/{id}
        # Returns the BARE order dict (no envelope): {id, status 0 unfilled/
        #   1 partial/2 filled/-1 cancelled, amount, dealAmount, avgPrice,
        #   price, detailSide, side, systemType 10 limit/11 market/12 cond,
        #   reason, createdDate ms, triggerPrice, ...}
        code, order_id, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/products/{code}/{order_id}", params)

    def get_order_detail(self, params):
        # params: {'contractCode','orderId'} — GET .../orderDetail (orderId is
        # a QUERY param on this endpoint). Envelope; data adds dealDetails[],
        # contract{}, positionId, dualPosition, historyOrderFlag.
        code, _, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/products/{code}/orderDetail", params)

    def close_position(self, params):
        # params: {'contractCode','side' long|short} — market flash-close:
        # POST .../{contractCode}/{side}/closePosition (no body).
        # Envelope; data: [{orderId, price, ...}].
        code, _, _, params = self._split(params)
        side = params.pop('side', 'long')
        return self.sign_request(
            "POST",
            f"/api/v1/perpetual/products/{code}/{side}/closePosition", params)

    def get_open_orders(self, params):
        # params: {'contractCode'} — GET .../list (current orders, per symbol
        # ONLY — the platform has no all-symbol open-orders endpoint).
        # Returns a BARE list of order dicts (shape as get_order).
        code, _, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/products/{code}/list", params)

    def get_history_orders(self, params):
        # params: {'contractCode','status'?,'detailSide'?,'systemType'?,
        #   'startDate'?, 'endTime'? (sic — the doc's own spelling),
        #   'page'?,'pageSize'? (def 20)}
        # Envelope; data: {total, rows: [order dicts]}.
        code, _, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/products/{code}/history-list", params)

    # ── Position (authenticated) — all (self, params) ─────────────────

    def get_positions(self, params):
        # params: {'contractCode'} — GET /position/{code}/list.
        # BARE list: [{id, contractCode, side long|short, amount (contracts),
        #   price (avg open), markPrice, unRealizedSurplus, realizedSurplus,
        #   lever, type 0 cross/1 isolated, size (position value),
        #   openMargin, maintenanceMargin, liqudatePrice (sic), ...}]
        code, _, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/position/{code}/list", params)

    def get_all_positions(self, params):
        # params: {'env'? 0 live/1 test} — GET /position/list-all. BARE list.
        return self.sign_request(
            "GET", "/api/v1/perpetual/position/list-all", params)

    def get_position_configs(self, params):
        # params: {'contractCode'} — GET /position/{code}/configs. BARE dict:
        # {type 0 cross/1 isolated, selectedMode 0 merged/1 separate,
        #  longPositionConfigDetails{lever,...}, shortPositionConfigDetails,
        #  feeRate, makerFeeRate, takerFeeRate, fundRate, unitAmount, ...}
        code, _, _, params = self._split(params)
        return self.sign_request(
            "GET", f"/api/v1/perpetual/position/{code}/configs", params)

    def set_leverage(self, params):
        # params: {'contractCode','body': {type 0 cross/1 isolated,
        #   lever int 1~max, side 'long'|'short'}} — POST /position/{code}/lever
        # (per-side; call twice to set both). Envelope.
        code, _, body, params = self._split(params)
        return self.sign_request(
            "POST", f"/api/v1/perpetual/position/{code}/lever", params, body=body)

    def change_margin(self, params):
        # params: {'contractCode','margin' str (+add/-reduce),'side'} —
        # business params ride in the QUERY (signed), body empty.
        code, _, _, params = self._split(params)
        return self.sign_request(
            "POST", f"/api/v1/perpetual/position/{code}/change-margin", params,
            body={})

    def set_auto_margin(self, params):
        # params: {'contractCode','value' 1 on/0 off} — QUERY param, empty body.
        code, _, _, params = self._split(params)
        return self.sign_request(
            "POST", f"/api/v1/perpetual/position/{code}/setting", params, body={})
