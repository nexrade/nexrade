import base64
import hashlib
import hmac
import json
import os
import sys
import time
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


class HotcoinSpotApi:
    """Low-level REST client for the Hotcoin spot API (v1/v2/v3).

    Host is ``https://api.hotcoinfin.com`` — the documented official REST
    host (the site frontends talk to a separate internal gateway). There
    is no public testnet; ``TESTNET_URL`` mirrors mainnet so the flag is a
    harmless no-op, matching the repo-wide convention.

    Auth (Huobi-style, but with one Hotcoin quirk):
      - Auth params: ``AccessKeyId``, ``SignatureMethod=HmacSHA256``,
        ``SignatureVersion=2``, ``Timestamp`` (UTC, e.g.
        ``2017-05-11T16:22:06.123Z`` — milliseconds + ``Z`` per the
        Hotcoin doc examples).
      - Signature payload is the canonical request
        ``GET\\napi.hotcoinfin.com\\n{path}\\n{sorted urlencoded query}``
        HMAC-SHA256'd with the SecretKey, Base64-encoded, URI-encoded into
        the ``Signature`` param.
      - QUIRK: the doc's own ``POST /v1/order/place`` worked example signs
        the payload with ``GET\\n`` and carries **all** params (business +
        auth + Signature) in the query string, not a JSON body. So every
        signed request here is query-signed/query-sent; POST endpoints
        still use the POST verb on the wire (empty body).

    Withdraw endpoints additionally require the fund password in the
    ``XH-PASSPHRASE`` header (passed through ``self.passphrase``).

    Every endpoint method takes ``(self, params)``. No exceptions.
    """

    MAINNET_URL = "https://api.hotcoinfin.com"
    TESTNET_URL = "https://api.hotcoinfin.com"  # Hotcoin has no public testnet

    def __init__(self, api_key, secret, passphrase="", timeout=15,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        self.api_key = api_key or ""
        self.secret = secret or ""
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

    def sign_request(self, method: str, path: str, params: dict, headers: dict = None):
        """Authenticated request — uses self.session (pyureq.Session).

        All params (business + auth + Signature) ride in the query string
        for every method; the signature payload always starts with GET
        (see class docstring — that is the doc's own worked example for the
        POST order endpoints).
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
            host = self.base_url.split('://', 1)[-1].split('/', 1)[0]
            payload = f"GET\n{host}\n{path}\n{query}"
            signature = base64.b64encode(hmac.new(
                self.secret.encode('utf-8'),
                payload.encode('utf-8'),
                hashlib.sha256,
            ).digest()).decode('utf-8')
            params['Signature'] = signature

            req_headers = {'Accept': 'application/json'}
            if self.passphrase:
                # Required by the withdrawal endpoints; harmless elsewhere.
                req_headers['XH-PASSPHRASE'] = self.passphrase
            if headers:
                req_headers.update(headers)

            url = self.base_url + path
            if method == "GET":
                resp = self.session.get(url, params=params, headers=req_headers,
                                        timeout=self.timeout, proxies=self.proxies)
            elif method == "DELETE":
                resp = self.session.delete(url, params=params, headers=req_headers,
                                           timeout=self.timeout, proxies=self.proxies)
            else:
                # POST with everything in the query string, empty body —
                # exactly the doc's final "request sent to the server" form.
                resp = self.session.post(url, params=params, headers=req_headers,
                                         timeout=self.timeout, proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (unauthenticated) — all (self, params) ────────────

    def get_currency_pairs(self, params):
        # params: {} — GET /v1/common/symbols
        return self.public_request("GET", "/v1/common/symbols", params)

    def get_currencies(self, params):
        # params: {} — GET /v1/common/currencies
        return self.public_request("GET", "/v1/common/currencies", params)

    def get_tickers(self, params):
        # params: {} for all, or {'symbol': 'btc_usdt'} for one.
        # All → {"ticker": [flat rows]}; single → double-nested
        # {"ticker": [{"ticker": [row]}]} — both shapes are live-verified.
        return self.public_request("GET", "/v1/market/ticker", params)

    def get_candlesticks(self, params):
        # params: {'symbol','interval' (1m/3m/5m/15m/30m/1h/2h/4h/6h/12h/1d/1w/1mo),
        #          'to'? (end time — server currently ignores it), 'limit'?}
        # data: [["ts_ms","o","h","l","c","vol","amount"], ...] ascending.
        return self.public_request("GET", "/v1/market/candles", params)

    def get_orderbook(self, params):
        # params: {'symbol','step'?} — data.depth.{asks,bids}: [[price, amount] strings]
        return self.public_request("GET", "/v1/depth", params)

    def get_trades(self, params):
        # params: {'symbol','count' [1,100]} — data.trades: newest first,
        # {'amount','price','id','time','en_type' ('bid'=buy/'ask'=sell),'ts' ms}
        return self.public_request("GET", "/v1/trade", params)

    # ── Account (authenticated) — all (self, params) ──────────────────

    def get_account_info(self, params):
        # params: {'currency'?} — GET /v3/balance
        # data: {'assets': [{'total','frozen','currency','free'}], 'estBtc','estUsdt'}
        return self.sign_request("GET", "/v3/balance", params)

    # ── Trading (authenticated) — all (self, params) ──────────────────

    def create_order(self, params):
        # POST /v1/order/place — {'symbol','type' buy|sell,'tradeAmount',
        # 'tradePrice' (limit only),'matchType' 0 limit/1 market/7 maker/8 FOK/9 IOC,
        # 'marketUnit'? amount|funds (market only),'clientOrderId'? <=64}
        # data: {'ID': order_id}
        return self.sign_request("POST", "/v1/order/place", params)

    def batch_order(self, params):
        # POST /v2/order/batchOrders — {'orders': [ {...}, ... ]} <=100,
        # each order requires clientOrderId. data: [{'fid','errcode',
        # 'clientOrderId','errmsg'}] — errcode 200 = placed.
        return self.sign_request("POST", "/v2/order/batchOrders", params)

    def cancel_order(self, params):
        # POST /v1/order/cancel — {'id': order_id}
        return self.sign_request("POST", "/v1/order/cancel", params)

    def cancel_orders(self, params):
        # POST /v1/order/batchCancelOrders — {'orderIds': 'id1,id2,...'} <=100
        return self.sign_request("POST", "/v1/order/batchCancelOrders", params)

    def cancel_open_orders(self, params):
        # POST /v1/order/batchCancelOpenOrders — {'symbol': csv <=10, 'side'? buy|sell}
        # data: {'successCount','failCount'}
        return self.sign_request("POST", "/v1/order/batchCancelOpenOrders", params)

    def get_order(self, params):
        # GET /v1/order/detailById — {'id': order_id}
        # data: {'id','type' 0 buy/1 sell,'types' text,'price','count','leftcount',
        #  'successamount','last','fees','statusCode' 1 unfilled/2 partial/3 filled/
        #  4 cancelling/5 cancelled/8 partial-cancelled,'status' text,
        #  'time' 'YYYY-MM-DD HH:MM:SS' string,'buysymbol','sellsymbol',
        #  'clientOrderId','source'}
        return self.sign_request("GET", "/v1/order/detailById", params)

    def get_order_trades(self, params):
        # GET /v1/order/counterpartiesById — {'id': order_id}
        # data.entrusts: per-fill records for one order.
        return self.sign_request("GET", "/v1/order/counterpartiesById", params)

    def get_open_orders(self, params):
        # GET /v1/order/entrust — {'symbol' REQUIRED,'type' 0 all/1 current/2 history,
        # 'page'?,'count' REQUIRED [1-100]}
        # data: {'entrutsCur': [open rows],'entrutsHis': [history rows]}
        # (the 'entruts*' misspelling is the exchange's own — live-verified)
        return self.sign_request("GET", "/v1/order/entrust", params)

    def get_order_history(self, params):
        # Same endpoint as get_open_orders with type=2.
        return self.sign_request("GET", "/v1/order/entrust", params)

    def get_trade_history(self, params):
        # GET /v1/order/matchresults — {'symbol' REQUIRED,'types'? buy|sell|both,
        # 'startTimestamp'?,'endTimestamp'? (window <=2 days, <=61 days back),
        # 'from'?,'direct'? next|prev,'size'? <=100}
        # data.entrustdetail: [{'createdAt' ms,'filledAmount','filledFees','id',
        #  'matchId','orderId','price','type' '0' buy/'1' sell,'role' taker|maker}]
        return self.sign_request("GET", "/v1/order/matchresults", params)

    # ── Wallet (authenticated) — all (self, params) ───────────────────

    def get_deposit_address(self, params):
        # GET /v1/asset/deposit/address — {'currency'}
        return self.sign_request("GET", "/v1/asset/deposit/address", params)

    def get_deposits(self, params):
        # GET /v1/asset/deposit/history
        return self.sign_request("GET", "/v1/asset/deposit/history", params)

    def get_withdraw_address(self, params):
        # GET /v1/asset/withdrawal/address
        return self.sign_request("GET", "/v1/asset/withdrawal/address", params)

    def withdraw(self, params):
        # POST /v1/asset/withdrawal/apply — requires XH-PASSPHRASE header
        # (fund password), sent automatically by sign_request.
        return self.sign_request("POST", "/v1/asset/withdrawal/apply", params)

    def cancel_withdraw(self, params):
        # POST /v1/asset/withdrawal/cancel
        return self.sign_request("POST", "/v1/asset/withdrawal/cancel", params)

    def get_withdrawals(self, params):
        # GET /v1/asset/withdrawal/history
        return self.sign_request("GET", "/v1/asset/withdrawal/history", params)
