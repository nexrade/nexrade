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
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        """
        Aster uses Ethereum wallet for authentication.
        api_key: User wallet address (0x...)
        secret: Signer wallet address (0x...)
        passphrase: Private key for signing (0x...)
        """
        self.api_key = api_key      # User wallet address
        self.secret = secret        # Signer wallet address
        self.passphrase = passphrase  # Private key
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

    def sign_request(self, method: str, path: str, params: dict):
        """Authenticated API request — routes through pyureq.Session."""
        url = self.base_url + path
        try:
            # Add nonce and signer
            my_params = params.copy()
            my_params['nonce'] = str(self._get_nonce())
            my_params['signer'] = self.secret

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

    def get_instruments_info(self, params):
        """Get exchange information (symbols, trading rules)"""
        return self.public_request("GET", "/fapi/v3/exchangeInfo", params)

    def get_kline(self, params):
        """Get klines/candlestick data"""
        return self.public_request("GET", "/fapi/v3/klines", params)

    def get_trades(self, params):
        """Get recent trades"""
        return self.public_request("GET", "/fapi/v3/trades", params)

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
