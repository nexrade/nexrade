"""
GRVT Futures API Client
=======================

Hosts (mainnet):
  market-data : https://market-data.grvt.io
  trade-data  : https://trades.grvt.io
  edge (auth) : https://edge.grvt.io

Hosts (testnet): insert ``.testnet.`` before ``.grvt.io``.

All business endpoints are POST ``/full/v1/<op>`` with a JSON body.

Authentication:
  1. POST ``{edge}/auth/api_key/login`` with ``{"api_key": ...}``
  2. Response sets a ``gravity`` session cookie + ``X-Grvt-Account-Id`` header
  3. Subsequent trade-data requests carry both

Order signing:
  Orders are EIP-712 signed with the trading private key (``passphrase``).
  Domain: name="GRVT Exchange", version="0", chainId=325 (mainnet) / 326 (testnet).
  Struct: Order{subAccountID, isMarket, timeInForce, postOnly, reduceOnly,
                legs[], nonce, expiration} with OrderLeg{assetID, contractSize,
                limitPrice, isBuyingContract}.
  ``eth_account`` is imported lazily so public-only users don't need it.

Credential mapping (matches Aster's 3-field convention):
  api_key     → GRVT API key (used only for session login)
  secret      → trading_account_id / sub_account_id
  passphrase  → EVM private key used for EIP-712 order signatures
"""

import os
import time
import json
import requests
import pyureq
from urllib.parse import urlparse
from http.cookies import SimpleCookie


# EIP-712 typed-data schema for GRVT orders. Matches gravity-technologies/grvt-pysdk.
_EIP712_ORDER_TYPES = {
    "Order": [
        {"name": "subAccountID", "type": "uint64"},
        {"name": "isMarket", "type": "bool"},
        {"name": "timeInForce", "type": "uint8"},
        {"name": "postOnly", "type": "bool"},
        {"name": "reduceOnly", "type": "bool"},
        {"name": "legs", "type": "OrderLeg[]"},
        {"name": "nonce", "type": "uint32"},
        {"name": "expiration", "type": "int64"},
    ],
    "OrderLeg": [
        {"name": "assetID", "type": "uint256"},
        {"name": "contractSize", "type": "uint64"},
        {"name": "limitPrice", "type": "uint64"},
        {"name": "isBuyingContract", "type": "bool"},
    ],
}

# Wire-format TimeInForce strings used in the create_order body (and accepted
# by the REST API). Matches gravity-technologies/grvt-pysdk TimeInForce.
_TIF_WIRE = {
    "GTC": "GOOD_TILL_TIME",
    "GTT": "GOOD_TILL_TIME",
    "GOOD_TILL_TIME": "GOOD_TILL_TIME",
    "IOC": "IMMEDIATE_OR_CANCEL",
    "IMMEDIATE_OR_CANCEL": "IMMEDIATE_OR_CANCEL",
    "FOK": "FILL_OR_KILL",
    "FILL_OR_KILL": "FILL_OR_KILL",
    "AON": "ALL_OR_NONE",
    "ALL_OR_NONE": "ALL_OR_NONE",
}

# Numeric values used in the *signed* EIP-712 Order.timeInForce field.
# Matches SignTimeInForce in grvt-pysdk (GTC=1, AON=2, IOC=3, FOK=4).
_TIF_SIGN = {
    "GOOD_TILL_TIME": 1,
    "ALL_OR_NONE": 2,
    "IMMEDIATE_OR_CANCEL": 3,
    "FILL_OR_KILL": 4,
}

# Price scale used in the signed OrderLeg.limitPrice (1e9).
_PRICE_MULTIPLIER = 1_000_000_000


class GrvtFutureApi:
    # Mainnet hosts
    MAINNET_MD_URL = "https://market-data.grvt.io"
    MAINNET_TD_URL = "https://trades.grvt.io"
    MAINNET_EDGE_URL = "https://edge.grvt.io"
    MAINNET_CHAIN_ID = 325

    # Testnet hosts
    TESTNET_MD_URL = "https://market-data.testnet.grvt.io"
    TESTNET_TD_URL = "https://trades.testnet.grvt.io"
    TESTNET_EDGE_URL = "https://edge.testnet.grvt.io"
    TESTNET_CHAIN_ID = 326

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False, testnet=False):
        """
        Parameters
        ----------
        api_key : str
            GRVT API key used only for session login.
        secret : str
            Trading account id (sub_account_id).
        passphrase : str
            EVM private key for EIP-712 order signatures (0x-prefixed hex).
        """
        self.api_key = api_key or ""
        self.secret = secret or ""           # sub_account_id
        self.passphrase = passphrase or ""  # private_key
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = {}
        self.testnet = bool(testnet)

        if self.testnet:
            self.md_url = self.TESTNET_MD_URL
            self.td_url = self.TESTNET_TD_URL
            self.edge_url = self.TESTNET_EDGE_URL
            self.chain_id = self.TESTNET_CHAIN_ID
        else:
            self.md_url = self.MAINNET_MD_URL
            self.td_url = self.MAINNET_TD_URL
            self.edge_url = self.MAINNET_EDGE_URL
            self.chain_id = self.MAINNET_CHAIN_ID

        # Authenticated requests use a sticky pyureq session so the gravity
        # cookie + X-Grvt-Account-Id header persist across calls.
        self.session = pyureq.Session()

        # Cookie state. ``_cookie_expires`` is a unix-seconds timestamp; refresh
        # when now + 5s exceeds it. Matches the grvt-pysdk 5-second safety margin.
        self._cookie = None
        self._cookie_expires = 0
        self._account_id_header = None

        # Lazy wallet (only built when passphrase is set and eth_account is
        # importable). Public-only usage never pays the eth_account import cost.
        self.wallet = None
        if self.passphrase:
            try:
                from eth_account import Account
                key = self.passphrase
                if not key.startswith("0x"):
                    key = "0x" + key
                self.wallet = Account.from_key(key)
            except Exception:
                self.wallet = None

        # Instrument cache used by order signing (instrument_hash, base_decimals).
        # Populated on first sign / on demand via get_instruments_info.
        self._instruments = {}

    # ── Auth helpers ────────────────────────────────────────────────────────

    def _should_refresh_cookie(self):
        if not self.api_key:
            return False
        if self._cookie is None:
            return True
        return time.time() + 5 >= self._cookie_expires

    def _login(self):
        """POST api_key to edge /auth/api_key/login; capture gravity cookie
        and X-Grvt-Account-Id header. Silently no-ops if api_key is empty."""
        if not self.api_key:
            return False
        url = self.edge_url + "/auth/api_key/login"
        try:
            resp = self.session.post(
                url,
                json={"api_key": self.api_key},
                timeout=min(self.timeout, 5),
                proxies=self.proxies,
            )
            # Capture X-Grvt-Account-Id header
            account_id = resp.headers.get("X-Grvt-Account-Id") or resp.headers.get("x-grvt-account-id")
            if account_id:
                self._account_id_header = account_id
                try:
                    self.session.headers.update({"X-Grvt-Account-Id": account_id})
                except Exception:
                    pass

            # Capture gravity cookie from Set-Cookie
            set_cookie = resp.headers.get("Set-Cookie") or resp.headers.get("set-cookie") or ""
            gravity_value = None
            expires_ts = time.time() + 3600  # default 1h if no Max-Age/Expires
            if set_cookie:
                jar = SimpleCookie()
                try:
                    jar.load(set_cookie)
                except Exception:
                    jar = {}
                if "gravity" in jar:
                    gravity_value = jar["gravity"].value
                    # Prefer Max-Age if present
                    max_age = jar["gravity"].get("max-age")
                    if max_age:
                        try:
                            expires_ts = time.time() + int(max_age)
                        except (TypeError, ValueError):
                            pass
            # Fallback: look for gravity in the session cookie jar
            if gravity_value is None:
                try:
                    gravity_value = self.session.cookies.get("gravity")
                except Exception:
                    gravity_value = None
            if gravity_value:
                self._cookie = gravity_value
                self._cookie_expires = expires_ts
                try:
                    self.session.cookies.update({"gravity": gravity_value})
                except Exception:
                    pass
                return True
            return False
        except Exception:
            return False

    def _ensure_cookie(self):
        if self._should_refresh_cookie():
            self._login()

    # ── HTTP helpers ────────────────────────────────────────────────────────

    def public_request(self, path: str, params: dict):
        """Unauthenticated market-data request (POST /full/v1/*). Uses scraping."""
        url = self.md_url + path
        try:
            resp = self.scraping.post(
                url, json=params or {}, timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    def sign_request(self, path: str, params: dict):
        """Authenticated trade-data request. Attaches gravity cookie +
        X-Grvt-Account-Id (refreshed as needed). Uses pyureq.Session."""
        self._ensure_cookie()
        url = self.td_url + path
        try:
            resp = self.session.post(
                url, json=params or {}, timeout=self.timeout, proxies=self.proxies,
            )
            if self.save_header:
                self.header = dict(resp.headers)
            return resp.json()
        except Exception as e:
            return {"error": str(e)}

    # ── Instrument cache (used by order signing) ────────────────────────────

    def _load_instruments(self, force=False):
        """Fetch /full/v1/all_instruments and cache instrument_hash +
        base_decimals keyed by instrument name (e.g. BTC_USDT_Perp)."""
        if self._instruments and not force:
            return self._instruments
        resp = self.get_instruments_info({"is_active": True})
        instruments = {}
        # Response shapes observed: {result: [...]}, {result: {instruments: [...]}},
        # or a bare list. Be defensive.
        data = resp
        if isinstance(resp, dict):
            data = resp.get("result", resp.get("instruments", resp))
        if isinstance(data, dict):
            data = data.get("instruments", data.get("result", []))
        if not isinstance(data, list):
            data = []
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("instrument") or item.get("name") or item.get("symbol")
            if not name:
                continue
            instruments[name] = {
                "instrument": name,
                "instrument_hash": item.get("instrument_hash") or item.get("asset_id") or item.get("assetID"),
                "base_decimals": int(item.get("base_decimals") or item.get("baseDecimals") or 9),
                "quote_decimals": int(item.get("quote_decimals") or item.get("quoteDecimals") or 6),
                "min_size": item.get("min_size") or item.get("minSize"),
                "tick_size": item.get("tick_size") or item.get("tickSize"),
                "raw": item,
            }
        if instruments:
            self._instruments = instruments
        return self._instruments

    def get_instrument_meta(self, instrument: str) -> dict:
        """Return cached meta for one instrument, refreshing if needed."""
        meta = self._instruments.get(instrument)
        if meta is None:
            self._load_instruments(force=True)
            meta = self._instruments.get(instrument)
        return meta or {}

    # ── EIP-712 order signing ───────────────────────────────────────────────

    def _sign_order(self, order: dict) -> dict:
        """
        Build and attach an EIP-712 signature to an order payload.

        Parameters
        ----------
        order : dict
            Must contain (snake_case):
              sub_account_id, is_market, time_in_force ('GTC'|'IOC'|'FOK'|'GTT'),
              post_only, reduce_only, legs=[{instrument, size, limit_price,
              is_buying_asset}], metadata={client_order_id}, and optionally
              expiration (unix ns) / nonce (uint32).

        Returns
        -------
        dict
            The same order with a filled ``signature`` object
            ({r, s, v, expiration, nonce, signer}), ready for
            ``POST /full/v1/create_order``.
        """
        if not self.wallet:
            return {"error": "wallet not initialized - set passphrase (private key)"}

        # Lazy imports so public-only users don't pay eth_account cost.
        from eth_account.messages import encode_typed_data

        instruments = self._load_instruments()
        legs_signed = []
        legs_wire = []
        for leg in order.get("legs") or []:
            instrument = leg.get("instrument")
            meta = instruments.get(instrument) or self.get_instrument_meta(instrument)
            if not meta or not meta.get("instrument_hash"):
                return {"error": f"unknown instrument for signing: {instrument}"}
            size_multiplier = 10 ** int(meta["base_decimals"])
            try:
                contract_size = int(float(leg["size"]) * size_multiplier)
            except (TypeError, ValueError, KeyError):
                return {"error": f"invalid size for leg: {leg}"}
            try:
                limit_price = int(float(leg.get("limit_price") or 0) * _PRICE_MULTIPLIER)
            except (TypeError, ValueError):
                limit_price = 0
            is_buying = bool(leg.get("is_buying_asset", True))
            # assetID may arrive as hex string (0x...) or decimal int/string.
            asset_id = meta["instrument_hash"]
            if isinstance(asset_id, str):
                asset_id = int(asset_id, 16) if asset_id.startswith("0x") else int(asset_id)
            legs_signed.append({
                "assetID": asset_id,
                "contractSize": contract_size,
                "limitPrice": limit_price,
                "isBuyingContract": is_buying,
            })
            legs_wire.append({
                "instrument": instrument,
                "size": str(leg["size"]),
                "limit_price": str(leg.get("limit_price") or 0),
                "is_buying_asset": is_buying,
            })

        # Wire TIF string (REST body) vs numeric sign enum (EIP-712).
        # Accepts both short forms (GTC/IOC/FOK) and full wire names.
        tif_in = str(order.get("time_in_force") or "GTC").upper()
        tif_wire = _TIF_WIRE.get(tif_in, "GOOD_TILL_TIME")
        tif_value = _TIF_SIGN.get(tif_wire, 1)

        # Nonce: uint32. Prefer caller-supplied, else random 32-bit int.
        nonce = order.get("nonce")
        if nonce is None:
            nonce = int.from_bytes(os.urandom(4), "big") & 0xFFFFFFFF
        nonce = int(nonce) & 0xFFFFFFFF

        # Expiration: int64 nanoseconds. Prefer caller-supplied, else now + 24h.
        expiration = order.get("expiration")
        if expiration is None:
            expiration = int((time.time() + 86400) * 1_000_000_000)
        expiration = int(expiration)

        try:
            sub_account_id = int(order.get("sub_account_id") or self.secret or 0)
        except (TypeError, ValueError):
            return {"error": "invalid sub_account_id (must be uint64)"}

        message = {
            "subAccountID": sub_account_id,
            "isMarket": bool(order.get("is_market", False)),
            "timeInForce": tif_value,
            "postOnly": bool(order.get("post_only", False)),
            "reduceOnly": bool(order.get("reduce_only", False)),
            "legs": legs_signed,
            "nonce": nonce,
            "expiration": expiration,
        }
        domain = {
            "name": "GRVT Exchange",
            "version": "0",
            "chainId": self.chain_id,
        }
        try:
            # eth_account >= 0.10 uses encode_typed_data; older used
            # encode_structured_data. Support both.
            try:
                signable = encode_typed_data(
                    domain_data=domain,
                    message_types=_EIP712_ORDER_TYPES,
                    message_data=message,
                )
            except TypeError:
                # Fallback for older eth_account APIs that take a full dict.
                from eth_account.messages import encode_structured_data
                full = {
                    "types": {
                        "EIP712Domain": [
                            {"name": "name", "type": "string"},
                            {"name": "version", "type": "string"},
                            {"name": "chainId", "type": "uint256"},
                        ],
                        **_EIP712_ORDER_TYPES,
                    },
                    "primaryType": "Order",
                    "domain": domain,
                    "message": message,
                }
                signable = encode_structured_data(full)
            signed = self.wallet.sign_message(signable)
        except Exception as e:
            return {"error": f"EIP-712 signing failed: {e}"}

        signature = {
            "r": "0x" + signed.r.to_bytes(32, byteorder="big").hex(),
            "s": "0x" + signed.s.to_bytes(32, byteorder="big").hex(),
            "v": int(signed.v),
            "expiration": str(expiration),
            "nonce": int(nonce),
            "signer": self.wallet.address,
        }
        wire = {
            "sub_account_id": str(sub_account_id),
            "is_market": bool(order.get("is_market", False)),
            "time_in_force": tif_wire,
            "post_only": bool(order.get("post_only", False)),
            "reduce_only": bool(order.get("reduce_only", False)),
            "legs": legs_wire,
            "signature": signature,
            "metadata": {
                "client_order_id": str(order.get("metadata", {}).get("client_order_id") or nonce),
            },
        }
        return {"order": wire}

    # ── Market data (unauthenticated → market-data host) ────────────────────

    def get_instruments_info(self, params):
        """POST /full/v1/all_instruments  body: {is_active?: bool}"""
        return self.public_request("/full/v1/all_instruments", params)

    def get_instrument(self, params):
        """POST /full/v1/instrument  body: {instrument}"""
        return self.public_request("/full/v1/instrument", params)

    def get_tickers(self, params):
        """POST /full/v1/ticker  body: {instrument} (single) or omit for all."""
        return self.public_request("/full/v1/ticker", params)

    def get_mini_ticker(self, params):
        """POST /full/v1/mini  body: {instrument}"""
        return self.public_request("/full/v1/mini", params)

    def get_orderbook(self, params):
        """POST /full/v1/book  body: {instrument, depth}"""
        return self.public_request("/full/v1/book", params)

    def get_trades(self, params):
        """POST /full/v1/trade  body: {instrument, limit?}"""
        return self.public_request("/full/v1/trade", params)

    def get_kline(self, params):
        """POST /full/v1/kline  body: {instrument, interval, type?, start_time?, end_time?, limit?}"""
        return self.public_request("/full/v1/kline", params)

    def get_funding_rate(self, params):
        """POST /full/v1/funding  body: {instrument, limit?}"""
        return self.public_request("/full/v1/funding", params)

    # ── Trading (authenticated → trade-data host) ───────────────────────────

    def place_order(self, params):
        """
        POST /full/v1/create_order.

        ``params`` may be either:
          - a pre-signed wire body ``{"order": {...with signature...}}``, or
          - an unsigned order dict that this method will sign via ``_sign_order``.

        The unsigned form is what the SDK wrapper builds (sub_account_id, legs,
        is_market, time_in_force, post_only, reduce_only, metadata).
        """
        if not isinstance(params, dict):
            return {"error": "place_order expects a dict"}
        if "order" in params and isinstance(params["order"], dict) and "signature" in params["order"]:
            body = params
        else:
            signed = self._sign_order(params)
            if "error" in signed:
                return signed
            body = signed
        return self.sign_request("/full/v1/create_order", body)

    def cancel_order(self, params):
        """POST /full/v1/cancel_order  body: {sub_account_id, order_id?|client_order_id?}"""
        return self.sign_request("/full/v1/cancel_order", params)

    def cancel_all_orders(self, params):
        """POST /full/v1/cancel_all_orders  body: {sub_account_id, kind?}"""
        return self.sign_request("/full/v1/cancel_all_orders", params)

    def get_order(self, params):
        """POST /full/v1/order  body: {sub_account_id, order_id?|client_order_id?}"""
        return self.sign_request("/full/v1/order", params)

    def get_open_orders(self, params):
        """POST /full/v1/open_orders  body: {sub_account_id, kind?, instrument?}"""
        return self.sign_request("/full/v1/open_orders", params)

    def get_order_history(self, params):
        """POST /full/v1/order_history  body: {sub_account_id, kind?, limit?}"""
        return self.sign_request("/full/v1/order_history", params)

    def amend_order(self, params):
        """
        GRVT has no native amend endpoint. The SDK implements amend as
        cancel + recreate; this method is a no-op placeholder that returns
        an explicit error so callers know to go through the SDK wrapper.
        """
        return {"error": "GRVT has no native amend; use cancel + place_order"}

    # ── Positions / account (authenticated) ─────────────────────────────────

    def get_positions(self, params):
        """POST /full/v1/positions  body: {sub_account_id}"""
        return self.sign_request("/full/v1/positions", params)

    def set_leverage(self, params):
        """POST /full/v1/set_initial_leverage  body: {sub_account_id, instrument, leverage}"""
        return self.sign_request("/full/v1/set_initial_leverage", params)

    def get_all_initial_leverage(self, params):
        """POST /full/v1/get_all_initial_leverage  body: {sub_account_id}"""
        return self.sign_request("/full/v1/get_all_initial_leverage", params)

    def get_wallet_balance(self, params):
        """POST /full/v1/account_summary  body: {sub_account_id} (sub-account summary)."""
        return self.sign_request("/full/v1/account_summary", params)

    def get_funding_account_summary(self, params):
        """POST /full/v1/funding_account_summary"""
        return self.sign_request("/full/v1/funding_account_summary", params)

    def get_close_pnl(self, params):
        """POST /full/v1/fill_history  body: {sub_account_id, limit?, start_time?, end_time?}
        Used as the historical-position / fills source."""
        return self.sign_request("/full/v1/fill_history", params)

    def get_fill_history(self, params):
        return self.get_close_pnl(params)
