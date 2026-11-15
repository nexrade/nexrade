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


def _packb(obj):
    """
    Minimal msgpack encoder, byte-compatible with ``msgpack.packb`` defaults
    (strings as str format, compact ints). Covers exactly the value shapes
    Hyperliquid L1-action hashing produces: dict / str / int / float /
    bool / None / list.
    ponytail: swap to the real ``msgpack`` package if actions ever carry
    exotic types (uint64 overflow, ext types).
    """
    if obj is None:
        return b"\xc0"
    if obj is True:
        return b"\xc3"
    if obj is False:
        return b"\xc2"
    if isinstance(obj, int) and not isinstance(obj, bool):
        if obj >= 0:
            if obj < 128:
                return obj.to_bytes(1, "big")
            if obj <= 0xFF:
                return b"\xcc" + obj.to_bytes(1, "big")
            if obj <= 0xFFFF:
                return b"\xcd" + obj.to_bytes(2, "big")
            if obj <= 0xFFFFFFFF:
                return b"\xce" + obj.to_bytes(4, "big")
            if obj <= 0xFFFFFFFFFFFFFFFF:
                return b"\xcf" + obj.to_bytes(8, "big")
        else:
            if -32 <= obj:
                return obj.to_bytes(1, "big", signed=True)
            if -128 <= obj:
                return b"\xd0" + obj.to_bytes(1, "big", signed=True)
            if -32768 <= obj:
                return b"\xd1" + obj.to_bytes(2, "big", signed=True)
            if -2147483648 <= obj:
                return b"\xd2" + obj.to_bytes(4, "big", signed=True)
            if -9223372036854775808 <= obj:
                return b"\xd3" + obj.to_bytes(8, "big", signed=True)
        raise OverflowError(f"int out of msgpack range: {obj}")
    if isinstance(obj, float):
        import struct
        return b"\xcb" + struct.pack(">d", obj)
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        n = len(raw)
        if n < 32:
            return bytes([0xA0 | n]) + raw
        if n < 256:
            return b"\xd9" + bytes([n]) + raw
        if n < 65536:
            return b"\xda" + n.to_bytes(2, "big") + raw
        return b"\xdb" + n.to_bytes(4, "big") + raw
    if isinstance(obj, (list, tuple)):
        n = len(obj)
        head = bytes([0x90 | n]) if n < 16 else (
            b"\xdc" + n.to_bytes(2, "big") if n < 65536 else b"\xdd" + n.to_bytes(4, "big"))
        return head + b"".join(_packb(v) for v in obj)
    if isinstance(obj, dict):
        n = len(obj)
        head = bytes([0x80 | n]) if n < 16 else (
            b"\xde" + n.to_bytes(2, "big") if n < 65536 else b"\xdf" + n.to_bytes(4, "big"))
        return head + b"".join(_packb(k) + _packb(v) for k, v in obj.items())
    raise TypeError(f"type not serializable for L1 action hash: {type(obj)}")


class HyperliquidFutureApi:
    MAINNET_URL = "https://api.hyperliquid.xyz"
    TESTNET_URL = "https://api.hyperliquid-testnet.xyz"

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False,
                 dex="", session=None):
        """
        Hyperliquid uses Ethereum wallet for authentication.
        api_key: Ethereum address (0x...)
        secret: Private key for signing (0x...)

        ``scraping`` is the requests-compatible library used for public
        endpoints. Authenticated endpoints route through ``pyureq.Session``
        (same TLS-fingerprint session the Gate client uses) so that the
        SDK keeps a consistent network stack across exchanges.

        ``dex`` selects a HIP-3 builder-deployed perp dex (``"xyz"`` for
        trade.xyz). Empty string = the main dex. The dex is carried on the
        read-only ``/info`` requests; write actions encode it in the asset
        id instead (see ``_dex_offset`` in the SDK wrapper).

        ``session`` lets a subclass supply its own authenticated session
        instead of paying for a second one.
        """
        self.api_key = api_key  # Ethereum address
        self.secret = secret    # Private key
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        self.dex = dex or ""

        # pyureq.Session is used for authenticated endpoints — keeps TLS
        # fingerprint / connection-pool behaviour consistent with the rest
        # of the SDK (see nexrade/api/gate/v4/future.py).
        self.session = pyureq.Session()
        if session is not None:
            self.session = session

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
        self._pending_vault = None

    def _l1_payload(self, action, nonce):
        """
        Build the EIP-712 ``Agent`` message for an L1 action.

        Hyperliquid verifies: connectionId = keccak256(msgpack(action + nonce +
        vaultAddress)), signed under domain {name: Exchange, version: 1,
        chainId: 1337} with primaryType Agent{source, connectionId}.
        Returns (signable_message, payload_extra) where payload_extra holds
        the fields that must accompany the signature in the request body.
        """
        from eth_account import Account  # noqa: F401  (ensures installed)
        from eth_utils import keccak

        vault = self._pending_vault
        to_hash = {"action": action, "nonce": nonce}
        # Official SDK omits the vaultAddress key entirely when absent.
        if vault:
            to_hash["vaultAddress"] = vault
        action_hash = keccak(_packb(to_hash))
        source = "b" if self.base_url == self.TESTNET_URL else "a"

        from eth_account.messages import encode_typed_data
        full_message = {
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                ],
                "Agent": [
                    {"name": "source", "type": "string"},
                    {"name": "connectionId", "type": "bytes32"},
                ],
            },
            "primaryType": "Agent",
            "domain": {"name": "Exchange", "version": "1", "chainId": 1337},
            "message": {
                "source": source,
                "connectionId": "0x" + action_hash.hex(),
            },
        }
        return encode_typed_data(full_message=full_message)

    def _sign_l1(self, action, nonce):
        """Sign an L1 action; returns HL wire signature {r,s,v} or None."""
        if not self.wallet:
            return None
        sm = self._l1_payload(action, nonce)
        signed = self.wallet.sign_message(sm)
        return {
            "r": "0x" + signed.r.to_bytes(32, "big").hex(),
            "s": "0x" + signed.s.to_bytes(32, "big").hex(),
            "v": signed.v,
        }

    def _with_dex(self, params):
        """Attach this client's ``dex`` to an /info request body.

        A caller-supplied ``dex`` wins, so an SDK scoped to one dex can
        still issue an explicit main-dex call.
        """
        body = dict(params or {})
        if self.dex and not body.get('dex'):
            body['dex'] = self.dex
        return body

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
            nonce = int(time.time() * 1000)

            # Get action from params
            action = params.get("action", params)

            # vaultAddress participates in the action hash; stash it for the
            # signer then include it in the wire payload.
            self._pending_vault = params.get("vaultAddress")
            signature = self._sign_l1(action, nonce)
            if not signature:
                return {"error": "Failed to sign request - wallet not initialized"}

            payload = {
                "action": action,
                "nonce": nonce,
                "signature": signature,
            }

            # Add optional fields
            if self._pending_vault:
                payload["vaultAddress"] = self._pending_vault

            resp = self.session.post(url, json=payload, timeout=self.timeout,
                                     proxies=self.proxies)
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Market data (public) ──

    def get_meta(self, params):
        """Get perpetual metadata (symbols, tick sizes, etc.)

        For a builder-deployed dex this returns that dex's universe, whose
        coin names carry the dex prefix (``xyz:NVDA``).
        """
        return self.public_request("/info", {"type": "meta", **self._with_dex(params)})

    def get_perp_dexs(self, params=None):
        """List every perp dex (``perpDexs``) — ``[null, {name: 'xyz', ...}, ...]``.

        Index 0 is the main dex (a ``null`` entry); builder-deployed dexes
        follow, and their order fixes the asset-id offset.
        """
        return self.public_request("/info", {"type": "perpDexs"})

    def get_orderbook(self, params):
        """Get L2 orderbook snapshot"""
        return self.public_request("/info", {"type": "l2Book", "coin": params.get("symbol")})

    def get_tickers(self, params):
        """Get all mid prices (``allMids``) — flat ``{coin: mid}`` dict.

        Keys are mixed: main-dex perp names (``BTC``), spot ids (``@1``),
        and binary-option ids (``#12090``). Prefer ``get_meta_and_asset_ctxs``
        for a clean, name-keyed perp view with real 24h stats.
        """
        return self.public_request("/info", {"type": "allMids", **self._with_dex(params)})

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

    def get_meta_and_asset_ctxs(self, params=None):
        """Get perp metadata paired with live asset context in one call.

        Returns ``[meta, ctxs]`` — two parallel arrays where
        ``meta['universe'][i]['name']`` is the coin name and ``ctxs[i]``
        carries ``midPx``/``markPx``/``oraclePx``/``funding``/
        ``openInterest``/``dayNtlVlm``/``dayBaseVlm``/``prevDayPx``.
        Covers the main-dex perps only (no spot ``@N`` or binary ``#N``).
        """
        return self.public_request("/info", {"type": "metaAndAssetCtxs", **self._with_dex(params)})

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
            **self._with_dex({"user": params.get("user", self.api_key)}),
        })

    def get_open_orders(self, params):
        """Get open orders.

        Uses ``frontendOpenOrders`` (not plain ``openOrders``) because only
        the frontend variant carries ``reduceOnly`` and ``cloid`` — fields
        the SDK relies on in get_order / cancel_side_orders.
        """
        return self.public_request("/info", {
            "type": "frontendOpenOrders",
            **self._with_dex({"user": params.get("user", self.api_key)}),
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
            **self._with_dex({"user": params.get("user", self.api_key)}),
        })

    def get_close_pnl(self, params):
        """Get closed PnL history"""
        return self.public_request("/info", {
            "type": "userFills",
            "user": params.get("user", self.api_key)
        })
