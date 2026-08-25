"""
Gate hosted-MCP rate-limit probe.

Question this answers
---------------------
Does routing order place/cancel through Gate's hosted MCP proxy
(api.gatemcp.ai/mcp/exchange) land in a DIFFERENT rate-limit bucket than your
API key? The proxy places orders *as your account* via OAuth, so the account
fill-ratio limit may still apply — this measures it empirically.

Modes
-----
  probe   Connect, initialize, and list the spot ORDER tools + their input
          schemas. Places NO orders. RUN THIS FIRST to validate the token and
          to read the exact create/cancel argument names.
  burst   Fire N place/cancel pairs via MCP as fast as possible and report when
          throttling kicks in. With --api-compare, runs the identical burst via
          your API key (raw REST) and prints Gate's x-gate-ratelimit-* headers
          for a direct A/B.

Safety
------
* burst places REAL (tiny) limit orders far from market and cancels them. It
  requires --yes to actually send; otherwise it dry-runs.
* Start with a small --count. Unfilled order requests count against your fill
  ratio, so don't crank --count needlessly.

Token
-----
Set GATE_MCP_TOKEN to the OAuth Bearer token for api.gatemcp.ai/mcp/exchange
(see the setup notes — obtained via a one-time browser login). It is never
printed in full.

Usage
-----
  python examples/utilities/gate_mcp_rate_probe.py probe
  python examples/utilities/gate_mcp_rate_probe.py burst --symbol BTC_USDT --count 10 --yes
  python examples/utilities/gate_mcp_rate_probe.py burst --count 20 --api-compare --yes
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import requests
from nexrade.api.gate.v4.agent import GateAgentApi

MCP_URL = GateAgentApi.MAINNET_URL
REST_TICKERS = "https://api.gateio.ws/api/v4/spot/tickers"


def redact(tok):
    if not tok:
        return "<none>"
    return f"{tok[:6]}...{tok[-4:]}" if len(tok) > 12 else "***"


def _token_from_mcporter():
    """Fallback: read the access_token mcporter saved after `mcporter auth`."""
    path = os.path.join(os.path.expanduser("~"), ".mcporter", "credentials.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("access_token"):
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    for c in found:                       # prefer an entry that mentions gate
        if "gate" in json.dumps(c).lower():
            return c.get("access_token")
    return found[0].get("access_token") if found else None


def get_token():
    tok = os.environ.get("GATE_MCP_TOKEN")
    if not tok:
        tok = _token_from_mcporter()
        if tok:
            print("Using access_token from ~/.mcporter/credentials.json")
    if not tok:
        print("ERROR: no token. Set GATE_MCP_TOKEN, or run `mcporter auth gate-mcp` first.")
        sys.exit(2)
    return tok


def ref_price(symbol):
    """Public last price (no auth) used to place orders safely off-market."""
    try:
        r = requests.get(REST_TICKERS, params={"currency_pair": symbol}, timeout=15)
        data = r.json()
        if isinstance(data, list) and data:
            return float(data[0].get("last", 0))
    except Exception as e:
        print(f"warning: could not fetch reference price: {e}")
    return 0


def _is_ratelimit(payload):
    s = str(payload).lower()
    return any(k in s for k in ("rate limit", "ratelimit", "too many", "too_many",
                                "429", "frequency", "exceed"))


# ── probe ─────────────────────────────────────────────────────────────────────

def do_probe(args):
    tok = get_token()
    print(f"Connecting to {MCP_URL}\n  token={redact(tok)}")
    api = GateAgentApi(oauth_token=tok, timeout=args.timeout)
    info = api.initialize()
    if not info:
        print("\ninitialize FAILED — token missing/expired or wrong scopes. Re-run the OAuth login.")
        return
    print("\ninitialize OK:")
    print("  serverInfo     :", json.dumps(info.get("serverInfo", {})))
    print("  protocolVersion:", info.get("protocolVersion"))
    print("  session_id     :", redact(api.session_id or ""))

    tools = api.list_tools()
    print(f"\ntotal tools: {len(tools)}")
    order_tools = [t for t in tools if "spot" in t.get("name", "") and "order" in t.get("name", "")]
    print(f"spot ORDER tools: {len(order_tools)}\n")
    for t in order_tools:
        print("=" * 72)
        print("tool    :", t.get("name"))
        print("desc    :", (t.get("description") or "").strip()[:220])
        schema = t.get("inputSchema") or {}
        print("required:", schema.get("required", []))
        for k, v in (schema.get("properties") or {}).items():
            print(f"   - {k:18s} {v.get('type','?'):8s} {(v.get('description') or '')[:70]}")
    print("\nNext: tune the burst create/cancel arguments to the schemas above, then run burst.")


# ── burst ─────────────────────────────────────────────────────────────────────

def _mcp_burst(args, price):
    tok = get_token()
    api = GateAgentApi(oauth_token=tok, timeout=args.timeout)
    api.initialize()
    if not api.session_id:
        print("MCP initialize failed — run 'probe' to check the token.")
        return None

    res = {"placed": 0, "place_err": 0, "cancelled": 0, "cancel_err": 0, "ratelimit": 0}
    lat = []
    t0 = time.time()
    for i in range(args.count):
        s = time.time()
        msg = api.call_tool("cex_spot_create_spot_order", {
            "currency_pair": args.symbol, "side": "buy", "type": "limit",
            "amount": str(args.amount), "price": str(price),
            "text": f"t-mcpprobe-{int(time.time()*1000)}-{i}",
        })
        err, payload = api.tool_payload(msg)
        lat.append(time.time() - s)
        order_id = None
        if not err and isinstance(payload, dict):
            order_id = payload.get("id") or payload.get("order_id")
            res["placed"] += 1
            returned_text = payload.get("text", "?")
            print(f"  [mcp {i}] placed id={order_id} text={returned_text}")
        else:
            res["place_err"] += 1
            if _is_ratelimit(payload):
                res["ratelimit"] += 1
            print(f"  [mcp {i}] PLACE ERR ({lat[-1]:.2f}s): {str(payload)[:160]}")
        
        if order_id:
            s = time.time()
            cmsg = api.call_tool("cex_spot_cancel_spot_order",
                                 {"order_id": str(order_id), "currency_pair": args.symbol})
            cerr, cpayload = api.tool_payload(cmsg)
            lat.append(time.time() - s)
            if not cerr:
                res["cancelled"] += 1
            else:
                res["cancel_err"] += 1
                if _is_ratelimit(cpayload):
                    res["ratelimit"] += 1
                print(f"  [mcp {i}] CANCEL ERR ({lat[-1]:.2f}s): {str(cpayload)[:160]}")
        if args.delay > 0:
            time.sleep(args.delay)
    _summarize("MCP", res, lat, time.time() - t0)
    return res


def _api_burst(args, price):
    """Same burst via the API key (raw REST) so we can read Gate's headers."""
    bot = os.environ.get("BOT_ACCOUNT")
    if not bot:
        print("\n[api-compare] no BOT_ACCOUNT set — skipping API-key burst.")
        return None
    creds = json.loads(bot).get("GATE_MAIN", {})
    if not creds.get("API_KEY") or not creds.get("API_SECRET"):
        print("\n[api-compare] no GATE_MAIN API_KEY/API_SECRET — skipping.")
        return None
    from nexrade.api.gate import GateSpotApi
    api = GateSpotApi(creds["API_KEY"], creds["API_SECRET"], timeout=args.timeout, save_header=True)

    res = {"placed": 0, "place_err": 0, "cancelled": 0, "cancel_err": 0, "ratelimit": 0}
    lat = []
    last_remain = None
    t0 = time.time()
    for i in range(args.count):
        params = {"currency_pair": args.symbol, "amount": str(args.amount),
                  "price": str(price), "side": "buy", "type": "limit",
                  "time_in_force": "gtc", "text": f"t-mcpprobe-{i}"}
        s = time.time()
        resp = api.create_order(dict(params))
        lat.append(time.time() - s)
        if api.header:
            last_remain = api.header.get("x-gate-ratelimit-requests-remain")
        order_id = None
        if isinstance(resp, dict) and resp.get("id"):
            order_id = resp.get("id")
            res["placed"] += 1
        else:
            res["place_err"] += 1
            if _is_ratelimit(resp):
                res["ratelimit"] += 1
            print(f"  [api {i}] PLACE ERR ({lat[-1]:.2f}s): {str(resp)[:160]}")
        if order_id:
            s = time.time()
            cresp = api.cancel_order({"order_id": str(order_id), "currency_pair": args.symbol})
            lat.append(time.time() - s)
            if isinstance(cresp, dict) and (cresp.get("id") or cresp.get("status") == "cancelled"):
                res["cancelled"] += 1
            else:
                res["cancel_err"] += 1
                if _is_ratelimit(cresp):
                    res["ratelimit"] += 1
        if args.delay > 0:
            time.sleep(args.delay)
    _summarize("API-KEY", res, lat, time.time() - t0)
    if last_remain is not None:
        print(f"  last x-gate-ratelimit-requests-remain: {last_remain}")
    return res


def _summarize(label, res, lat, elapsed):
    print(f"\n=== {label} burst summary ===")
    print(json.dumps(res, indent=2))
    n = len(lat)
    print(f"elapsed={elapsed:.2f}s  calls={n}  avg_lat={(sum(lat)/n if n else 0):.3f}s  "
          f"throughput={(n/elapsed if elapsed else 0):.2f} calls/s")
    if res["ratelimit"]:
        print(f">>> {label}: saw {res['ratelimit']} rate-limit responses")
    else:
        print(f">>> {label}: no rate-limit responses in this burst")


def do_burst(args):
    last = ref_price(args.symbol)
    if last <= 0:
        print(f"could not get a reference price for {args.symbol}")
        return
    price = round(last * args.price_offset, 8)
    print(f"symbol={args.symbol} last={last} place_price={price} (buy below market, won't fill)")
    print(f"amount={args.amount} count={args.count} delay={args.delay}s api_compare={args.api_compare}")

    if not args.yes:
        print("\nDRY-RUN (no orders sent). Re-run with --yes to execute.")
        return

    mcp_res = _mcp_burst(args, price)
    if args.api_compare:
        print()
        _api_burst(args, price)

    if mcp_res:
        print("\nInterpretation:")
        print("  - MCP throttled at the same rate as your API key  -> same bucket, no escape.")
        print("  - MCP not throttled where the API key is          -> separate bucket, worth pursuing.")


def main():
    p = argparse.ArgumentParser(description="Gate hosted-MCP rate-limit probe")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--timeout", type=int, default=30)
    sub = p.add_subparsers(dest="mode", required=True)

    pr = sub.add_parser("probe", parents=[common], help="connect + list spot order tools (no orders)")
    pr.set_defaults(func=do_probe)

    bu = sub.add_parser("burst", parents=[common], help="fire place/cancel pairs and measure throttling")
    bu.add_argument("--symbol", default="BTC_USDT")
    bu.add_argument("--count", type=int, default=10, help="place/cancel pairs to fire")
    bu.add_argument("--amount", default="0.0001", help="base-currency amount per order")
    bu.add_argument("--price-offset", type=float, default=0.95,
                    help="place price = last*offset (buy below market so it won't fill)")
    bu.add_argument("--delay", type=float, default=0.0, help="sleep between pairs (0 = max rate)")
    bu.add_argument("--api-compare", action="store_true",
                    help="also run the identical burst via the API key (needs BOT_ACCOUNT/GATE_MAIN)")
    bu.add_argument("--yes", action="store_true", help="actually send orders (default is dry-run)")
    bu.set_defaults(func=do_burst)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
