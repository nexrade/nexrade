"""
Aster Finance Futures API Client V3
Base URL: https://fapi.asterdex.com
Authentication: EIP-712 signature with eth_account wallet

Mirrors the Gate.io client pattern:
- ``self.scraping`` is used for public endpoints (configurable session for
  proxies/retries/TLS).
- ``self.session`` (a ``pyureq.Session``) is used for authenticated
  endpoints where TLS fingerprint / proxy pool hygiene matters most.
- ``eth_account`` is only imported inside the methods that actually need
  it, so the module imports cleanly even on systems that don't need auth.
"""

import hashlib
import hmac
import time
import json
import requests
import threading
import pyureq
from urllib.parse import urlencode


class AsterFutureApi:
    MAINNET_URL = "https://fapi.asterdex.com"
    TESTNET_URL = "https://fapi.asterdex.com"

    # EIP-712 typed data structure for Aster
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
        Aster uses Ethereum wallet for authentication.
        api_key: User wallet address (0x...)
        secret: Signer wallet address (0x...)
        passphrase: Private key for signing (0x...)

        send_user: also transmit ``user`` alongside ``signer``. If ``None``, the
            constructor now defaults to ``'derive'`` ( model): the address
            is derived from the private key and sent as BOTH ``user`` and
            ``signer``. This is the most practical default for personal accounts
            because it avoids the "agent not registered"/"not funded" path.
            Set to ``False`` or ``'none'`` to send ``signer`` only (agent mode).
            Set to ``True`` or ``'explicit'`` to send ``api_key`` as master
            ``user``.
        """
        self.api_key = api_key      # User wallet address
        self.secret = secret        # Signer wallet address
        self.passphrase = passphrase  # Private key
        self.send_user = send_user if send_user is not None else 'derive'
        self.wallet = None
        if self.passphrase and self.passphrase != "":
            try:
                from eth_account import Account
                self.wallet = Account.from_key(self.passphrase)
            except Exception:
                self.wallet = None
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # Nonce tracking
        self._last_ms = 0
        self._i = 0
        self._nonce_lock = threading.Lock()

        # pyureq.Session is used for authenticated endpoints — keeps TLS
        # fingerprint / connection-pool behaviour consistent with the rest
        # of the SDK (see nexrade/api/gate/v4/future.py).
        self.session = pyureq.Session()

        # Create wallet from private key (only needed for authenticated
        # endpoints). ``eth_account`` is imported lazily so public-only
        # users don't pay the import cost.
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

        # Build EIP-712 message
        typed_data = self.TYPED_DATA.copy()
        typed_data["message"]["msg"] = message_str

        # Sign with eth_account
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
                                         proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def _resolve_user(self):
        """The ``user`` param to send, or None to omit it.

        ``send_user`` accepts three modes:

        * ``False`` / ``'none'``     — omit ``user`` entirely. The account is
          identified by ``signer`` alone, which is what Aster's own reference
          client (``send_by_url``) does. Correct for the AGENT model, where the
          signer is a separately-registered agent wallet.
        * ``True`` / ``'explicit'``  — send ``api_key`` (the master-account
          address) as ``user``. Use with the agent model when the account must be
          addressed as master.
        * ``'derive'``               —  model: derive the address from the
          private key and send it as BOTH ``user`` and ``signer``. A personal
          wallet needs no agent registration this way, so a "No agent found"
          (-1000) on a plain account is fixed by using this instead of agent
          mode. Requires ``secret`` to be the matching address.
        """
        if not self.send_user:
            return None
        if self.send_user == 'derive':
            return self.wallet.address if self.wallet else None
        return self.api_key or None

    def _resolve_signer(self):
        """The ``signer`` param to send.

        In ``'derive'`` mode this MUST also be the derived address, not
        ``self.secret``.  sends one address as both ``user`` and ``signer``
        (``signerAddress = options['signerAddress'] or walletAddress``), and a
        derived ``user`` paired with a different registered-agent ``signer`` is
        a different identity than the probe/tested path -- it authenticates as
        the agent and inherits the agent's balance (or its -5050
        DEPOSIT_REQUIRED when the agent was never funded).
        """
        if self.send_user == 'derive':
            return self.wallet.address if self.wallet else self.secret
        return self.secret

    def sign_request(self, method: str, path: str, params: dict):
        """Authenticated API request — routes through pyureq.Session."""
        url = self.base_url + path
        try:
            # ``user`` = MASTER-account wallet address; ``signer`` = API-wallet
            # address. The docs make these CONDITIONAL: "If master account
            # authentication is required, a user should be included in the
            # request body" / "If API_WALLET authentication is required, a
            # signer should be included". Normal account/trade endpoints are
            # API_WALLET-scoped and the reference New Order sample signs ONLY
            # signer+nonce, so ``user`` stays opt-in (self.send_user) rather
            # than always on -- sending it on an agent-scoped call can make the
            # gateway act as the master account instead of the agent.
            #
            # "No agent found" (-1000) is NOT this param: it means the signer
            # address is not a registered AGENT. Agents are provisioned in the
            # Aster UI (API Wallet page -> switch to "Pro API"), never by the
            # SDK, so no amount of signing changes it.
            my_params = params.copy()
            my_params['nonce'] = str(self._get_nonce())
            user = self._resolve_user()
            if user:
                my_params['user'] = user
            my_params['signer'] = self._resolve_signer()

            # Build query string for signing
            param_str = urlencode(my_params)

            # Sign the message
            signature = self._sign_message(param_str)
            if not signature:
                return {"error": "Failed to sign request - wallet not initialized"}

            # Add signature to params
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

    # ── Market data (public) ──

    def get_orderbook(self, params):
        """Get orderbook depth"""
        return self.public_request("GET", "/fapi/v3/depth", params)

    def get_tickers(self, params):
        """Get 24h ticker statistics"""
        symbol = params.get('symbol')
        if symbol:
            return self.public_request("GET", "/fapi/v3/ticker/24hr", params)
        else:
            return self.public_request("GET", "/fapi/v3/ticker/24hr", {})

    def get_book_ticker(self, params):
        """Get best bid/ask (top of book).

        Symbol-less = the whole board (Binance-compatible bulk form); the
        24hr ticker feed carries NO book fields, so this is the only
        top-of-book source for the board.
        """
        symbol = params.get('symbol')
        if symbol:
            return self.public_request("GET", "/fapi/v3/ticker/bookTicker", params)
        return self.public_request("GET", "/fapi/v3/ticker/bookTicker", {})

    def get_instruments_info(self, params):
        """Get exchange information (symbols, trading rules)"""
        return self.public_request("GET", "/fapi/v3/exchangeInfo", params)

    def get_kline(self, params):
        """Get klines/candlestick data"""
        return self.public_request("GET", "/fapi/v3/klines", params)

    def get_trades(self, params):
        """Get recent trades"""
        return self.public_request("GET", "/fapi/v3/trades", params)

    def get_premium_index(self, params):
        """Current funding rate, mark price and next settlement."""
        return self.public_request("GET", "/fapi/v3/premiumIndex", params)

    def get_funding_rate(self, params):
        """Get funding rate history"""
        return self.public_request("GET", "/fapi/v3/fundingRate", params)

    # ── Trading (authenticated) ──

    def place_order(self, params):
        """Place a new order"""
        return self.sign_request("POST", "/fapi/v3/order", params)

    def cancel_order(self, params):
        """Cancel an active order"""
        return self.sign_request("DELETE", "/fapi/v3/order", params)

    def cancel_all_orders(self, params):
        """Cancel all open orders"""
        return self.sign_request("DELETE", "/fapi/v3/allOpenOrders", params)

    def get_open_orders(self, params):
        """Get all open orders"""
        return self.sign_request("GET", "/fapi/v3/openOrders", params)

    def get_order(self, params):
        """Query order"""
        return self.sign_request("GET", "/fapi/v3/order", params)

    # ── Position & Account ──

    def get_positions(self, params):
        """Get position information"""
        return self.sign_request("GET", "/fapi/v3/positionRisk", params)

    def get_wallet_balance(self, params):
        """Get account information with balances"""
        return self.sign_request("GET", "/fapi/v3/account", params)

    def set_leverage(self, params):
        """Change initial leverage"""
        return self.sign_request("POST", "/fapi/v3/leverage", params)

    def get_income(self, params):
        """Get income history (realized PnL)"""
        return self.sign_request("GET", "/fapi/v3/income", params)
