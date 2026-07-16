"""
Hyperliquid Futures API Client
Base URL: https://api.hyperliquid.xyz (Mainnet)
         https://api.hyperliquid-testnet.xyz (Testnet)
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
import pyureq


class HyperliquidFutureApi:
    MAINNET_URL = "https://api.hyperliquid.xyz"
    TESTNET_URL = "https://api.hyperliquid-testnet.xyz"

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        """
        Hyperliquid uses Ethereum wallet for authentication.
        api_key: Ethereum address (0x...)
        secret: Private key for signing (0x...)

        ``scraping`` is the requests-compatible library used for public
        endpoints. Authenticated endpoints route through ``pyureq.Session``
        (same TLS-fingerprint session the Gate client uses) so that the
        SDK keeps a consistent network stack across exchanges.
        """
        self.api_key = api_key  # Ethereum address
        self.secret = secret    # Private key
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL

        # pyureq.Session is used for authenticated endpoints — keeps TLS
        # fingerprint / connection-pool behaviour consistent with the rest
        # of the SDK (see nexrade/api/gate/v4/future.py).
        self.session = pyureq.Session()

        # Create wallet from private key (only needed for authenticated
        # endpoints). ``eth_account`` is imported lazily so public-only
        # users don't pay the import cost.
        self.wallet = None
        if self.secret and self.secret != "":
            try:
                from eth_account import Account
                self.wallet = Account.from_key(self.secret)
            except Exception:
                self.wallet = None

    def _sign_message(self, message_dict):
        """
        Sign a message using eth_account.
        For now, using simple signing until we implement full EIP-712.
        """
        if not self.wallet:
            return None

        from eth_account.messages import encode_defunct
        message_str = json.dumps(message_dict, sort_keys=True)
        message = encode_defunct(text=message_str)
        signed = self.wallet.sign_message(message)

        return {
            "r": "0x" + signed.r.to_bytes(32, byteorder='big').hex(),
            "s": "0x" + signed.s.to_bytes(32, byteorder='big').hex(),
            "v": signed.v
        }

    def public_request(self, path: str, params: dict):
        """Public API request (no authentication) — uses self.scraping."""
        url = self.base_url + path
        try:
            resp = self.scraping.post(url, json=params, timeout=self.timeout,
                                     proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, path: str, params: dict):
        """Authenticated API request — routes through pyureq.Session."""
        url = self.base_url + path
        try:
            # Add nonce (current timestamp in milliseconds)
            nonce = int(time.time() * 1000)

            # Get action from params
            action = params.get("action", params)

            # Sign the action
            signature = self._sign_message(action)

            if not signature:
                return {"error": "Failed to sign request - wallet not initialized"}

            # Build signed payload
            payload = {
                "action": action,
                "nonce": nonce,
                "signature": signature
            }

            # Add optional fields
            if params.get("vaultAddress"):
                payload["vaultAddress"] = params["vaultAddress"]

            resp = self.session.post(url, json=payload, timeout=self.timeout,
                                     proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) ──

    def get_meta(self, params):
        """Get perpetual metadata (symbols, tick sizes, etc.)"""
        return self.public_request("/info", {"type": "meta", **params})

    def get_orderbook(self, params):
        """Get L2 orderbook snapshot"""
        return self.public_request("/info", {"type": "l2Book", "coin": params.get("symbol")})

    def get_tickers(self, params):
        """Get all tickers (24h stats)"""
        return self.public_request("/info", {"type": "allMids"})

    def get_kline(self, params):
        """Get candlestick data"""
        start_time = params.get("startTime")
        end_time = params.get("endTime")
        return self.public_request("/info", {
            "type": "candleSnapshot",
            "req": {
                "coin": params.get("symbol"),
                "interval": params.get("interval", "1m"),
                "startTime": int(start_time) if start_time is not None else 0,
                "endTime": int(end_time) if end_time is not None else 0
            }
        })

    def get_trades(self, params):
        """Get recent trades for a coin.

        Uses the ``recentTrades`` /info request type. Each entry contains:
        coin, side, px, sz, time, hash, tid, users.
        """
        return self.public_request("/info", {
            "type": "recentTrades",
            "coin": params.get("symbol")
        })

    def get_funding_rate(self, params):
        """Get funding rate"""
        return self.public_request("/info", {
            "type": "fundingHistory",
            "coin": params.get("symbol"),
            "startTime": params.get("startTime", 0)
        })

    # ── Trading (authenticated) ──

    def place_order(self, params):
        """Place a new order"""
        action = {
            "type": "order",
            "orders": [{
                "a": params.get("asset_id"),  # Asset ID (from meta)
                "b": params.get("is_buy", True),
                "p": str(params.get("price")),
                "s": str(params.get("size")),
                "r": params.get("reduce_only", False),
                "t": params.get("order_type", {"limit": {"tif": "Gtc"}}),
                "c": params.get("cloid")  # Client order ID
            }],
            "grouping": "na"
        }
        return self.sign_request("/exchange", {"action": action})

    def cancel_order(self, params):
        """Cancel a single order"""
        action = {
            "type": "cancel",
            "cancels": [{
                "a": params.get("asset_id"),
                "o": params.get("order_id")
            }]
        }
        return self.sign_request("/exchange", {"action": action})

    def cancel_all_orders(self, params):
        """Cancel all orders (by symbol or all)"""
        action = {
            "type": "batchModify",
            "modifies": []
        }
        # Hyperliquid doesn't have native cancel-all
        # Need to fetch open orders first, then cancel them
        return self.sign_request("/exchange", {"action": action})

    def modify_order(self, params):
        """Modify an existing order"""
        action = {
            "type": "batchModify",
            "modifies": [{
                "oid": params.get("order_id"),
                "order": {
                    "a": params.get("asset_id"),
                    "b": params.get("is_buy"),
                    "p": str(params.get("price")),
                    "s": str(params.get("size")),
                    "r": params.get("reduce_only", False),
                    "t": params.get("order_type", {"limit": {"tif": "Gtc"}})
                }
            }]
        }
        return self.sign_request("/exchange", {"action": action})

    # ── Position & Account ──

    def get_positions(self, params):
        """Get open positions.

        ``clearinghouseState`` is the current request type for a perp
        account summary (``userState`` is the deprecated alias). Returns
        ``assetPositions`` + margin summary.
        """
        return self.public_request("/info", {
            "type": "clearinghouseState",
            "user": params.get("user", self.api_key)
        })

    def get_open_orders(self, params):
        """Get open orders.

        Uses ``frontendOpenOrders`` (not plain ``openOrders``) because only
        the frontend variant carries ``reduceOnly`` and ``cloid`` — fields
        the SDK relies on in get_order / cancel_side_orders.
        """
        return self.public_request("/info", {
            "type": "frontendOpenOrders",
            "user": params.get("user", self.api_key)
        })

    def set_leverage(self, params):
        """Set leverage for a symbol"""
        action = {
            "type": "updateLeverage",
            "asset": params.get("asset_id"),
            "isCross": params.get("is_cross", True),
            "leverage": params.get("leverage")
        }
        return self.sign_request("/exchange", {"action": action})

    def get_wallet_balance(self, params):
        """Get wallet balance.

        ``clearinghouseState`` (current type; ``userState`` is deprecated)
        carries the margin summary / withdrawable balance.
        """
        return self.public_request("/info", {
            "type": "clearinghouseState",
            "user": params.get("user", self.api_key)
        })

    def get_close_pnl(self, params):
        """Get closed PnL history"""
        return self.public_request("/info", {
            "type": "userFills",
            "user": params.get("user", self.api_key)
        })
