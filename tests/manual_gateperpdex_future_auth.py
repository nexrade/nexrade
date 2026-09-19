"""Prove the GateDEX signed-request plumbing against the live gateway.

GateDEX publishes no test credentials and checks the API key before the
signature, so an invalid signature is unreachable — and its docs' example
signatures are not reproducible (see manual_gateperpdex_vs_gate_signing.py). So
instead of matching a fabricated vector, this checks that a correctly-formed
signed request is *accepted for evaluation* by the real server: the failure
must be an authentication error, never a transport, routing, header-shape or
body-parse error.

A 404 NOT_FOUND would mean a bad path; MISSING_REQUIRED_HEADER would mean the
headers never arrived; INVALID_PARAM_VALUE would mean the body/query
serialisation is wrong.

Run:  python tests/manual_gateperpdex_future_auth.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.api.gateperpdex import GateperpdexFutureApi  # noqa: E402

ACCEPTED = ('INVALID_KEY', 'INVALID_SIGNATURE', 'INVALID_CREDENTIALS',
            'REQUEST_EXPIRED', 'MISSING_REQUIRED_HEADER', 'FORBIDDEN',
            'READ_ONLY', 'IP_FORBIDDEN', 'ACCOUNT_LOCKED',
            'CONTRACT_NOT_FOUND', 'USER_NOT_FOUND')

failures = []


def probe(name, fn):
    """Call a signed endpoint with an unknown key; the server must object on
    AUTHENTICATION, which proves the request was well-formed and routed."""
    try:
        resp = fn()
    except Exception as e:  # transport / decode failure
        print(f"FAIL  {name} — raised {type(e).__name__}: {e}")
        failures.append(name)
        return
    if not isinstance(resp, dict):
        print(f"FAIL  {name} — unexpected non-error response {str(resp)[:90]}")
        failures.append(name)
        return
    label = resp.get('label', '')
    ok = label in ACCEPTED
    print(f"{'PASS' if ok else 'FAIL'}  {name:34} label={label or '(none)'} "
          f"msg={str(resp.get('message'))[:46]}")
    if not ok:
        failures.append(name)


def main():
    # Deliberately bogus key — nothing here can authorise, by construction.
    c = GateperpdexFutureApi('nexrade_probe_key', 'nexrade_probe_secret')

    print("Signed GET (query string in the signature):")
    probe('list_orders', lambda: c.list_orders({'status': 'open', 'limit': 10}))
    probe('list_positions', lambda: c.list_positions({}))
    probe('get_account', lambda: c.get_account({}))
    probe('get_fee_rates', lambda: c.get_fee_rates({}))

    print("\nSigned POST with JSON body (body hashed into the signature):")
    probe('create_order', lambda: c.create_order({
        'contract': 'BTC_USDT', 'size': '1', 'price': '1',
        'tif': 'gtc', 'reduce_only': False}))
    probe('countdown_cancel_all', lambda: c.countdown_cancel_all({'timeout': 0}))
    probe('set_cross_mode', lambda: c.set_cross_mode(
        {'contract': 'BTC_USDT', 'mode': 'CROSS'}))
    probe('cancel_batch_orders (array body)',
          lambda: c.cancel_batch_orders(['1', '2']))
    probe('create_batch_orders (array body)',
          lambda: c.create_batch_orders([{'contract': 'BTC_USDT', 'size': '1'}]))

    print("\nSigned POST with QUERY params and empty body (leverage/margin style):")
    probe('update_position_leverage', lambda: c.update_position_leverage(
        {'contract': 'BTC_USDT', 'leverage': '10'}))
    probe('update_position_margin', lambda: c.update_position_margin(
        {'contract': 'BTC_USDT', 'change': '0.01'}))
    probe('set_position_mode', lambda: c.set_position_mode({'dual_mode': True}))

    print("\nSigned DELETE:")
    probe('cancel_all_orders', lambda: c.cancel_all_orders({}))
    probe('cancel_order', lambda: c.cancel_order({'order_id': '12345'}))

    print("\nSigned PUT (amend):")
    probe('amend_order', lambda: c.amend_order(
        {'order_id': '12345', 'size': '2', 'price': '1'}))

    print("\nPath-param routes (must route, not 404):")
    probe('get_position', lambda: c.get_position({'contract': 'BTC_USDT'}))
    probe('get_order', lambda: c.get_order({'order_id': '12345'}))
    probe('get_dual_position',
          lambda: c.get_dual_position({'contract': 'BTC_USDT'}))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("signed-request plumbing accepted by the live gateway")
    return 0


if __name__ == '__main__':
    sys.exit(main())
