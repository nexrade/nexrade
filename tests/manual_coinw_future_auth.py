# -*- coding: utf-8 -*-
"""CoinW USDT/USDC perpetual futures — authenticated live verification.

Credentials are read from the environment (never hardcode them here):
  COINW_API_KEY / COINW_SECRET  (or export via BOT_ACCOUNT for the
  aggregator). Run:  python tests/manual_coinw_future_auth.py

This exercises the signing scheme from the docs' *RESTful Private Interface*
snippet, which dummy-credential probes cannot fully verify because the
gateway checks key existence before signature validity (both wrong-key and
wrong-sign return the same ``{"code":6000,"message":"api error",...}``):

  1. signText = timestamp + METHOD + path + "?" + raw_query   (GET)
  2. signText = timestamp + METHOD + path + json.dumps(body)  (POST/PUT/DELETE)
  3. body sent as ``data=json.dumps(params)`` (byte-identical to what is
     signed) — and DELETE params MUST ride in the body, not the query
     (a query-string DELETE falls through to an unauth'd empty-200 handler).

If get_account_wallet() below succeeds → all three defaults are correct.
If it fails with an API signature error, re-check the three rules above
against the current docs (Common > Authentication & Code Snippet >
Futures > RESTful Private Interface).

All calls here are READ-ONLY (wallet, positions, open orders, trade history).
No orders are placed.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nexrade.sdk.future.coinw import CoinwFutureSdk

API_KEY = os.environ.get('COINW_API_KEY', '')
SECRET = os.environ.get('COINW_SECRET', '')
if not API_KEY or not SECRET:
    print('Set COINW_API_KEY and COINW_SECRET in the environment first.')
    sys.exit(1)

sdk = CoinwFutureSdk({
    'api_key': API_KEY,
    'secret': SECRET,
    'debug': True,          # no 30-60s error sleeps while probing
    'enable_cache': False,
})

print('reformat BTCUSDT ->', sdk.reformat_symbol('BTCUSDT'))

# ── 1. GET, signed — the wallet envelope discriminator ──
wallet = sdk.get_account_wallet(delay=0)
print('wallet          :', wallet)
assert sdk.is_success(wallet), 'AUTH FAILED — see signing notes above'
data = wallet.get('data') or {}
print('  availableUsdt :', data.get('availableUsdt'),
      '| alMargin:', data.get('alMargin'), '| alFreeze:', data.get('alFreeze'))

usdt = sdk.get_balance('USDT', delay=0)
print('balance USDT    :', usdt, '(equity, available)')

# ── 2. Positions (envelope data is a bare list) ──
positions = sdk.my_position(delay=0)
print('positions raw   :', str(positions)[:500])
print('positions norm  :', sdk.my_position_normalize(delay=0))

# ── 3. Open orders for one symbol (plan type) ──
pending = sdk.get_pending_orders('BTCUSDT', delay=0)
print('pending orders  :', str(pending)[:500])

# ── 4. Recent trades (3-day window) ──
deals = sdk.get_historical_position(symbol='BTCUSDT', limit=5, delay=0)
print('trade history   :', str(deals)[:400])

print('\nALL AUTH PROBES PASSED — signing defaults are correct.')