"""
Gate.io hosted-MCP order transport (minimal Streamable-HTTP client).

What this is
------------
A thin MCP (Model Context Protocol) client for Gate's *hosted* CEX endpoint
``https://api.gatemcp.ai/mcp/exchange`` (see https://github.com/gate/gate-mcp).
It speaks Streamable-HTTP JSON-RPC: ``initialize`` -> capture ``mcp-session-id``
-> ``notifications/initialized`` -> ``tools/call``. Auth is an OAuth2 Bearer
token obtained by logging into your Gate account (scopes include ``trade``).

Purpose in nexrade
------------------
Route ORDER MUTATIONS (place / cancel / batch) through the hosted MCP proxy so
order flow lands in a different rate-limit bucket from the API key. Market-data
reads stay on the REST client.

IMPORTANT — still being validated
---------------------------------
This client exists to run an empirical rate-limit probe BEFORE committing to the
integration. The hosted proxy places orders *as your account* via OAuth, so the
account-level fill-ratio limit may still apply. Use ``call_tool``/``list_tools``
from the probe script to verify behavior before trusting the order wrappers.

Security: the OAuth token carries ``trade``/``wallet`` scope. Never log it, never
commit it; pass it via env (e.g. ``GATE_MCP_TOKEN``).

Interface contract (for later SDK wiring): mirrors GateSpotApi's order methods —
``create_order`` / ``cancel_order`` / ``cancel_orders`` / ``batch_order``, each
``(self, params)``.



npm install -g mcporter
mcporter config add gate-mcp --url https://api.gatemcp.ai/mcp/exchange --auth oauth
mcporter auth gate-mcp        # browser opens -> log in to Gate -> authorize

"""
import json
import orjson
import requests

import pyureq


class GateAgentApi:
    # Hosted Gate MCP endpoints (see github.com/gate/gate-mcp).
    MAINNET_URL = "https://api.gatemcp.ai/mcp/exchange"
    TESTNET_URL = "https://api.gatemcp.ai/mcp/exchange"

    # MCP protocol version we negotiate; the server may counter-propose.
    PROTOCOL_VERSION = "2025-06-18"

    def __init__(self, oauth_token=None, timeout=30, scraping=requests,
                 proxies=None, save_header=False, testnet=False):
        self.oauth_token = oauth_token
        self.timeout = timeout
        self.scraping = scraping
        self.proxies = proxies or {}
        self.save_header = save_header
        self.header = None
        self.base_url = self.TESTNET_URL if testnet else self.MAINNET_URL
        # Every MCP call carries the OAuth bearer token, so authenticated
        # traffic rides the pyureq session (repo-wide pattern).
        self.session = pyureq.Session()
        self.session_id = None
        self.server_info = None
        self._req_id = 0
        self._initialized = False

    # ── Low-level MCP plumbing ───────────────────────────────────────────────

    def _next_id(self):
        self._req_id += 1
        return self._req_id

    def _headers(self):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.oauth_token:
            h["Authorization"] = f"Bearer {self.oauth_token}"
        if self.session_id:
            h["mcp-session-id"] = self.session_id
        return h

    def _post(self, message):
        resp = self.session.post(
            self.base_url, json=message, headers=self._headers(),
            timeout=self.timeout, proxies=self.proxies,
        )
        if self.save_header:
            self.header = dict(resp.headers)
        sid = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = sid
        return resp

    @staticmethod
    def _parse_body(resp):
        """Return the JSON-RPC message from a JSON or SSE response body."""
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if resp.status_code == 202:      # notification accepted, no body
            return None
        if "text/event-stream" in ctype:
            last = None
            for line in resp.text.splitlines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                try:
                    msg = orjson.loads(payload)
                except Exception:
                    continue
                if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                    last = msg
            return last
        try:
            return resp.json()
        except Exception:
            return {"_http_status": resp.status_code, "_raw": resp.text[:500]}

    def initialize(self):
        """Run the MCP handshake; idempotent. Returns the initialize result."""
        if self._initialized:
            return self.server_info
        req = {
            "jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
            "params": {
                "protocolVersion": self.PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nexrade-gate-agent", "version": "0.1.0"},
            },
        }
        resp = self._post(req)
        msg = self._parse_body(resp)
        if isinstance(msg, dict) and "result" in msg:
            self.server_info = msg["result"]
        # finish the handshake regardless so the session is usable
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        self._initialized = True
        return self.server_info

    def call_tool(self, name, arguments):
        """Invoke one MCP tool. Returns the raw JSON-RPC message (dict)."""
        self.initialize()
        req = {
            "jsonrpc": "2.0", "id": self._next_id(), "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        resp = self._post(req)
        return self._parse_body(resp)

    def list_tools(self):
        """Return the server's tool list (each: name, description, inputSchema)."""
        self.initialize()
        req = {"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list", "params": {}}
        resp = self._post(req)
        msg = self._parse_body(resp)
        if isinstance(msg, dict) and isinstance(msg.get("result"), dict):
            return msg["result"].get("tools", [])
        return []

    @staticmethod
    def tool_payload(msg):
        """Extract (is_error, payload) from a tools/call JSON-RPC message.

        The tool result lives in ``result.content[0].text`` (usually a JSON
        string). Returns ``(False, parsed)`` on success, ``(True, err)`` otherwise.
        """
        if not isinstance(msg, dict):
            return True, {"_no_response": msg}
        if "error" in msg:
            return True, msg["error"]
        result = msg.get("result")
        if not isinstance(result, dict):
            return True, {"_unexpected": msg}
        is_error = bool(result.get("isError"))
        content = result.get("content") or []
        text = ""
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text += block.get("text", "")
        try:
            return is_error, orjson.loads(text) if text else {}
        except Exception:
            return is_error, text

    # ── Order wrappers (GateSpotApi-compatible) — validate schemas via probe ──

    def create_order(self, params):
        # cex_spot_create_spot_order requires currency_pair, side, amount.
        _, payload = self.tool_payload(self.call_tool("cex_spot_create_spot_order", params))
        return payload

    def cancel_order(self, params):
        params = dict(params)
        args = {"order_id": params.pop("order_id", None),
                "currency_pair": params.pop("currency_pair", None)}
        _, payload = self.tool_payload(self.call_tool("cex_spot_cancel_spot_order", args))
        return payload

    def cancel_orders(self, params):
        # params: list of {'id', 'currency_pair'} dicts (from GateSpotSdk.cancel_orders).
        # Tool wants currency_pair (string) + order_ids (comma-separated ID string).
        ids = [str(o.get("id")) for o in params if o.get("id")]
        currency_pair = params[0].get("currency_pair") if params else None
        args = {"order_ids": ",".join(ids), "currency_pair": currency_pair}
        _, payload = self.tool_payload(
            self.call_tool("cex_spot_cancel_spot_batch_orders", args))
        return payload

    def batch_order(self, params):
        # params: list of order dicts. The tool's 'orders' argument is a JSON
        # *string* of the orders array (per its inputSchema), not a native array.
        _, payload = self.tool_payload(
            self.call_tool("cex_spot_create_spot_batch_orders", {"orders": json.dumps(params)}))
        return payload
