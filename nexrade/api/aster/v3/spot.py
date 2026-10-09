"""
Aster Finance Spot API Client V3
Base URL: https://sapi.asterdex.com  (testnet: https://sapi.asterdex-testnet.com)
Authentication: EIP-712 signature with eth_account wallet

Spot is a separate host from futures (``fapi.asterdex.com``) but shares the
identical signing scheme and typed-data domain, so the nonce/signature
machinery here intentionally mirrors ``nexrade/api/aster/v3/future.py``:

    params -> urlencode -> EIP-712 sign -> append nonce & signer & signature

Both spot and futures recognise the same three-part credential:

    api_key    = user (login) wallet address
    secret     = signer wallet address
    passphrase = signer's private key

Docs: https://github.com/asterdex/api-docs (V3 (Recommended) / EN /
aster-finance-spot-api-v3.md)

``eth_account`` is imported lazily inside the signing method so the module
imports cleanly on systems without it.
"""

import time
import requests
import threading
import pyureq
from urllib.parse import urlencode


class AsterSpotApi:
    MAINNET_URL = "https://sapi.asterdex.com"
    TESTNET_URL = "https://sapi.asterdex-testnet.com"

    # EIP-712 typed data structure — byte-identical to the futures client.
    TYPED_DATA = {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"}
            ],
            "Message": [
                {"name": "msg", "type": "string"}
            ]
        },
        "primaryType": "Message",
        "domain": {
            "name": "AsterSignTransaction",
            "version": "1",
            "chainId": 1666,
            "verifyingContract": "0x0000000000000000000000000000000000000000"
        },
        "message": {
            "msg": "$msg"
        }
    }

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False,
                 send_user=None):
        """
        Aster uses an Ethereum wallet for authentication.
        api_key:    User (login) wallet address (0x...)
        secret:     Signer wallet address (0x...)
        passphrase: Signer private key (0x...)

        send_user: also transmit ``user`` alongside ``signer``. If ``None``, the
            constructor now defaults to ``'derive'`` ( model): the address
            is derived from the private key and sent as BOTH ``user`` and
            ``signer``. This is the most practical default for personal accounts
            because it avoids the "agent not registered"/"not funded" path.
            Set to ``False`` or ``'none'`` to send ``signer`` only (agent mode).
            Set to ``True`` or ``'explicit'`` to send ``api_key`` as master
            ``user``.
        """
        self.api_key = api_key
        self.secret = secret
        self.passphrase = passphrase
        self.send_user = send_user if send_user is not None else 'derive'
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # Nonce tracking — microsecond precision, monotonic within a second.
        # The server rejects a nonce more than 60s away from its own clock, and
        # tracks the last 100 nonces per signer, so a repeated value is a
        # hard duplicate-reject.
        self._last_ms = 0
        self._i = 0
        self._nonce_lock = threading.Lock()

        self.session = pyureq.Session()

        self.wallet = None
        if self.passphrase and self.passphrase != "":
            try:
                from eth_account import Account
                self.wallet = Account.from_key(self.passphrase)
            except Exception:
                self.wallet = None

    def _get_nonce(self):
        """Generate monotonically increasing nonce (microseconds)"""
        with self._nonce_lock:
            now_ms = int(time.time())
            if now_ms == self._last_ms:
                self._i += 1
            else:
                self._last_ms = now_ms
                self._i = 0
            return now_ms * 1_000_000 + self._i

    def _sign_message(self, message_str):
        """Sign a message using EIP-712 structured data"""
        if not self.wallet:
            return None

        from eth_account.messages import encode_typed_data

        typed_data = self.TYPED_DATA.copy()
        typed_data["message"] = dict(self.TYPED_DATA["message"])
        typed_data["message"]["msg"] = message_str

        encoded = encode_typed_data(full_message=typed_data)
        signed = self.wallet.sign_message(encoded)

        return signed.signature.hex()

    def public_request(self, method: str, path: str, params: dict):
        """Public API request (no authentication) — uses self.scraping."""
        url = self.base_url + path
        try:
            if method == "GET":
                resp = self.scraping.get(url, params=params, timeout=self.timeout,
                                        proxies=self.proxies)
            else:
                resp = self.scraping.post(url, params=params, timeout=self.timeout,
                                          headers={'User-Agent': 'NexradeSDK/1.0'},
                                          proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def _resolve_user(self):
        """See the full docstring in nexrade/api/aster/v3/future.py — same
        three modes: False (signer only), True (explicit master ``user``), or
        ``'derive'`` ( model: derive the address from the private key and
        send it as both ``user`` and ``signer``)."""
        if not self.send_user:
            return None
        if self.send_user == 'derive':
            return self.wallet.address if self.wallet else None
        return self.api_key or None

    def _resolve_signer(self):
        """See nexrade/api/aster/v3/future.py — in ``'derive'`` mode the signer
        is ALSO the derived address, never ``self.secret``."""
        if self.send_user == 'derive':
            return self.wallet.address if self.wallet else self.secret
        return self.secret

    def sign_request(self, method: str, path: str, params: dict):
        """Authenticated API request — routes through pyureq.Session.

        Spot accepts the signed parameters in the query string for GET, POST
        and DELETE alike (docs: "parameters can be sent in the query string
        with content type application/x-www-form-urlencoded, or in the
        request body"), which is also what the reference client does.
        """
        url = self.base_url + path
        try:
            # ``user`` = master-account address, ``signer`` = API-wallet address; the
            # docs make both conditional and the reference order sample signs
            # signer+nonce only, so `user` is opt-in (self.send_user). See the
            # full note in nexrade/api/aster/v3/future.py.
            my_params = dict(params or {})
            my_params['nonce'] = str(self._get_nonce())
            user = self._resolve_user()
            if user:
                my_params['user'] = user
            my_params['signer'] = self._resolve_signer()

            param_str = urlencode(my_params)

            signature = self._sign_message(param_str)
            if not signature:
                return {"error": "Failed to sign request - wallet not initialized"}

            url_with_params = f"{url}?{param_str}&signature={signature}"

            headers = {
                'Content-Type': 'application/x-www-form-urlencoded',
                'User-Agent': 'NexradeSDK/1.0'
            }

            if method == "DELETE":
                resp = self.session.delete(url_with_params, headers=headers,
                                           timeout=self.timeout, proxies=self.proxies)
            elif method == "POST":
                resp = self.session.post(url_with_params, headers=headers,
                                         timeout=self.timeout, proxies=self.proxies)
            else:
                resp = self.session.get(url_with_params, headers=headers,
                                        timeout=self.timeout, proxies=self.proxies)

            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── System (public) ─────────────────────────────────────────────────────

    def noop(self, params):
        return self.public_request("POST", "/api/v3/noop", params)

    def ping(self, params):
        return self.public_request("GET", "/api/v3/ping", params)

    def get_server_time(self, params):
        return self.public_request("GET", "/api/v3/time", params)

    # ── Market data (public) ────────────────────────────────────────────────

    def get_exchange_info(self, params):
        """Trading specification information. params: {} or {'symbol': ...}"""
        return self.public_request("GET", "/api/v3/exchangeInfo", params)

    def get_orderbook(self, params):
        """Depth. params: {'symbol': ..., 'limit': ...}"""
        return self.public_request("GET", "/api/v3/depth", params)

    def get_trades(self, params):
        """Recent trades list. params: {'symbol': ..., 'limit': ...}"""
        return self.public_request("GET", "/api/v3/trades", params)

    def get_historical_trades(self, params):
        """params: {'symbol': ..., 'limit': ..., 'fromId': ...}"""
        return self.public_request("GET", "/api/v3/historicalTrades", params)

    def get_agg_trades(self, params):
        """params: {'symbol', 'fromId', 'startTime', 'endTime', 'limit'}"""
        return self.public_request("GET", "/api/v3/aggTrades", params)

    def get_kline(self, params):
        """params: {'symbol', 'interval', 'startTime', 'endTime', 'limit'}"""
        return self.public_request("GET", "/api/v3/klines", params)

    def get_tickers(self, params):
        """24h change. params: {} for all, {'symbol': ...} for one"""
        return self.public_request("GET", "/api/v3/ticker/24hr", params)

    def get_ticker_price(self, params):
        """params: {'symbol': ...} or {} for all"""
        return self.public_request("GET", "/api/v3/ticker/price", params)

    def get_book_ticker(self, params):
        """params: {'symbol': ...} or {} for all"""
        return self.public_request("GET", "/api/v3/ticker/bookTicker", params)

    def get_commission_rate(self, params):
        """params: {'symbol': ...}"""
        return self.public_request("GET", "/api/v3/commissionRate", params)

    # ── Trading (authenticated) ─────────────────────────────────────────────

    def place_order(self, params):
        """Place an order.

        params: {'symbol', 'side', 'type', 'quantity'|'quoteOrderQty',
                 'price', 'timeInForce', 'newClientOrderId', 'stopPrice',
                 'selfTradingProtectionMode', ...}

        NOTE: timeInForce=FOK is rejected with -1115 INVALID_TIF on spot
        (it is listed in the enum but not implemented for order placement).
        """
        return self.sign_request("POST", "/api/v3/order", params)

    def cancel_order(self, params):
        """Cancel an active order. params: {'symbol', 'orderId'|'origClientOrderId'}"""
        return self.sign_request("DELETE", "/api/v3/order", params)

    def get_order(self, params):
        """Query an order. params: {'symbol', 'orderId'|'origClientOrderId'}"""
        return self.sign_request("GET", "/api/v3/order", params)

    def get_open_order(self, params):
        """Query one open order. params: {'symbol', 'orderId'|'origClientOrderId'}"""
        return self.sign_request("GET", "/api/v3/openOrder", params)

    def get_open_orders(self, params):
        """Current open orders. params: {} for all, {'symbol': ...} for one"""
        return self.sign_request("GET", "/api/v3/openOrders", params)

    def cancel_all_orders(self, params):
        """Cancel all open orders. params: {'symbol', 'orderIdList'?, 'origClientOrderIdList'?}

        ``symbol`` is mandatory. The endpoint is documented as
        DELETE /api/v3/allOpenOrders and answers
        {"code": 200, "msg": "The operation of cancel all open order is done."}
        """
        return self.sign_request("DELETE", "/api/v3/allOpenOrders", params)

    def get_all_orders(self, params):
        """All orders. params: {'symbol', 'orderId', 'startTime', 'endTime', 'limit'}"""
        return self.sign_request("GET", "/api/v3/allOrders", params)

    def batch_orders(self, params):
        """Batch order placement.

        NOTE: POST /api/v3/batchOrders is announced in the docs but NOT
        further documented — the body shape is inferred from the
        allOpenOrders sibling (`orderIdList` / `origClientOrderIdList` are
        documented there as array STRINGS). Unverified against live.
        params: {'batchOrders': [ {...order...}, ... ]}
        """
        return self.sign_request("POST", "/api/v3/batchOrders", params)

    def cancel_batch_orders(self, params):
        """Batch cancel. Same caveat as batch_orders — undocumented route."""
        return self.sign_request("DELETE", "/api/v3/batchOrders", params)

    # ── Account (authenticated) ─────────────────────────────────────────────

    def get_account_info(self, params):
        """Account information.

        Returns {feeTier, canTrade, canDeposit, canWithdraw, canBurnAsset,
                 updateTime, balances: [{asset, free, locked}]}.
        """
        return self.sign_request("GET", "/api/v3/account", params)

    def get_user_trades(self, params):
        """Account trade history. params: {'symbol', 'orderId', 'startTime', 'endTime', 'limit'}"""
        return self.sign_request("GET", "/api/v3/userTrades", params)

    def get_transaction_history(self, params):
        """params: {'type', 'startTime', 'endTime', 'limit'}"""
        return self.sign_request("GET", "/api/v3/transactionHistory", params)

    def get_listen_key(self, params):
        """Generate a listen key for the spot user stream."""
        return self.sign_request("POST", "/api/v3/listenKey", params)

    # ── Perp <-> spot (authenticated) ───────────────────────────────────────

    def transfer(self, params):
        """Perp-spot transfer.

        POST /api/v3/asset/wallet/transfer
        params: {'amount', 'asset', 'clientTranId', 'kindType'}

        kindType is FUTURE_SPOT (perp -> spot) or SPOT_FUTURE (spot -> perp).
        Returns {'tranId': int, 'status': 'SUCCESS'}.
        """
        return self.sign_request("POST", "/api/v3/asset/wallet/transfer", params)

    def get_withdraw_fee(self, params):
        """Withdraw fee estimate. params: {'coin'}"""
        return self.public_request("GET", "/api/v3/aster/withdraw/estimateFee", params)

    def withdraw(self, params):
        """On-chain withdrawal. params: {'coin', 'address', 'amount', 'chain'}"""
        return self.sign_request("POST", "/api/v3/aster/user-withdraw", params)
