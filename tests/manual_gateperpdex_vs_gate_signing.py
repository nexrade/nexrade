"""Differential test: GateperpdexFutureApi._sign must match GateFutureApi's signing.

GateDEX's gateway is Gate.io-lineage and its docs specify the identical signature
string. GateDEX checks the API key BEFORE the signature, so its HMAC cannot be
validated without funded credentials — and GateDEX's docs publish example
signatures that are not reproducible from their own spec (the body SHA-512 in
them is genuine; the printed SIGN is not, for any reading of the spec: real vs
literal newlines, path with/without leading slash, path with host, int vs
float timestamp).

This therefore proves equivalence with nexrade's Gate client, which is
exercised live in production against the same algorithm. If the two agree on
every shape GateDEX uses, GateDEX's HMAC is as correct as Gate's.

Run:  python tests/manual_gateperpdex_vs_gate_signing.py
"""

import hashlib
import hmac
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.api.gateperpdex import GateperpdexFutureApi            # noqa: E402

KEY, SECRET = 'probe_key', 'probe_secret'
TS = '1541993715'

gdx = GateperpdexFutureApi(KEY, SECRET)

failures = []


def gate_sign(method, path, query_string, payload_string):
    """Reproduce GateFutureApi.sign_request's signing block verbatim."""
    hashed = hashlib.sha512(payload_string.encode('utf-8')).hexdigest()
    if not payload_string:
        hashed = hashlib.sha512(b'').hexdigest()
    sign_payload = f'{method}\n{path}\n{query_string}\n{hashed}\n{TS}'
    return hmac.new(SECRET.encode(), sign_payload.encode(),
                    hashlib.sha512).hexdigest()


CASES = [
    ('GET no query, no body',
     'GET', '/api/v1/dex_futures/usdt/contracts', '', ''),
    ('GET with query',
     'GET', '/api/v1/dex_futures/usdt/orders',
     'status=open&limit=100&contract=BTC_USDT', ''),
    ('GET single-query',
     'GET', '/api/v1/dex_futures/usdt/accounts', '', ''),
    ('POST order body',
     'POST', '/api/v1/dex_futures/usdt/orders', '',
     '{"contract":"BTC_USDT","size":"1","price":"3765","tif":"gtc",'
     '"reduce_only":false,"text":"t-abc"}'),
    ('POST close body',
     'POST', '/api/v1/dex_futures/usdt/orders', '',
     '{"contract":"BTC_USDT","size":"0","price":"3765","tif":"poc",'
     '"reduce_only":true,"close":true}'),
    ('POST market body',
     'POST', '/api/v1/dex_futures/usdt/orders', '',
     '{"contract":"BTC_USDT","size":"5","price":"0","tif":"ioc",'
     '"reduce_only":false}'),
    ('POST batch array body',
     'POST', '/api/v1/dex_futures/usdt/batch_orders', '',
     '[{"contract":"BTC_USDT","size":"1","price":"3765","tif":"gtc"}]'),
    ('POST id-array body',
     'POST', '/api/v1/dex_futures/usdt/batch_cancel_orders', '',
     '["1","2","3"]'),
    ('POST query param, empty body',
     'POST', '/api/v1/dex_futures/usdt/positions/BTC_USDT/leverage',
     'leverage=0&cross_leverage_limit=10', ''),
    ('POST bool query param',
     'POST', '/api/v1/dex_futures/usdt/dual_mode', 'dual_mode=true', ''),
    ('DELETE no query',
     'DELETE', '/api/v1/dex_futures/usdt/orders', '', ''),
    ('DELETE with query',
     'DELETE', '/api/v1/dex_futures/usdt/orders',
     'contract=BTC_USDT&side=bid&exclude_reduce_only=true', ''),
    ('DELETE path param',
     'DELETE', '/api/v1/dex_futures/usdt/orders/12345', '', ''),
    ('PUT amend body',
     'PUT', '/api/v1/dex_futures/usdt/orders/12345', '',
     '{"size":"2","price":"3770"}'),
]

print("GateDEX signature vs Gate client signing, per request shape:")
for label, method, path, qs, payload in CASES:
    want = gate_sign(method, path, qs, payload)
    got = gdx._sign(method, path, qs, payload, TS)['SIGN']
    same = got == want
    print(f"{'PASS' if same else 'FAIL'}  {label:34} {got[:28]}...")
    if not same:
        print(f"      gate: {want}")
        failures.append(label)

h = gdx._sign('GET', '/api/v1/x', '', '', TS)
for name, want in (('KEY', KEY), ('Timestamp', TS)):
    if h.get(name) != want:
        failures.append(f'header {name}')
        print(f"FAIL  header {name} = {h.get(name)!r}")
headers_ok = 'SIGN' in h and len(h['SIGN']) == 128
print(f"{'PASS' if headers_ok else 'FAIL'}  "
      f"KEY/Timestamp/SIGN headers present, SIGN is 128 hex")
if not headers_ok:
    failures.append('SIGN length')

print()
if failures:
    print(f"{len(failures)} FAILED: {failures}")
    sys.exit(1)
print(f"{len(CASES)}/{len(CASES)} signature shapes identical to the Gate client")
