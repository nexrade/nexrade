# -*- coding: utf-8 -*-
"""CoinW spot — authenticated live verification.

Credentials are read from the environment (never hardcode them here):
  COINW_API_KEY / COINW_SECRET  (or export via BOT_ACCOUNT for the
  aggregator). Run:  python tests/manual_coinw_spot_auth.py

This exercises the MD5 signing scheme from the docs' *Spot > RESTful
Private Interface* snippet, which dummy-credential probes cannot fully
verify because the gateway checks key existence before signature validity
(both wrong-key and wrong-sign return the same ``{"code":6000,"message":
"api error",...}``):

  1. ``sign = MD5(sorted(params) joined "k=v&" + "secret_key=" + secret)``,
     **uppercased hex**;
  2. the API key travels in the QUERY STRING, not a header;
  3. the request is POSTed with an EMPTY body — every parameter is in the
     url (``/api/v1/private?command=...&sign=...&param=value``);
  4. ``command`` is NOT part of the signed string (it lives in the url,
     not in the parameter set).

If get_account_wallet() below succeeds → all four are correct. Note the
spot API is entirely separate from the perpum futures one, which uses a
different scheme (HMAC-SHA256 headers) on the same host.

All calls here are READ-ONLY (balances, open orders, fills, history).
No orders are placed.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nexrade.sdk.spot.coinw import CoinwSpotSdk

API_KEY = os.environ.get('COINW_API_KEY', '')
SECRET = os.environ.get('COINW_SECRET', '')
if not API_KEY or not SECRET:
    print('Set COINW_API_KEY and COINW_SECRET in the environment first.')
    sys.exit(1)

sdk = CoinwSpotSdk({
    'api_key': API_KEY,
    'secret': SECRET,
    'debug': True,          # no 30-60s error sleeps while probing
    'enable_cache': False,
})

print('reformat BTCUSDT ->', sdk.reformat_symbol('BTCUSDT'))

# ── 1. The wallet envelope discriminator ──
wallet = sdk.get_account_wallet(delay=0)
print('wallet          :', str(wallet)[:400])
assert sdk.is_success(wallet), 'AUTH FAILED — see signing notes above'

print('balance BTC     :', sdk.get_balance('BTC', delay=0))
print('balance USDT    :', sdk.get_balance('USDT', delay=0))

# ── 2. Open orders ──
pending = sdk.get_open_orders('BTCUSDT', delay=0)
print('open orders     :', str(pending)[:300])

# ── 3. My fills (wrapped in data.list) ──
trades = sdk.get_my_trades('BTCUSDT', limit=5, delay=0)
print('my trades       :', str(trades)[:300])

# ── 4. Order history ──
hist = sdk.get_history_orders('BTCUSDT', limit=5)
print('order history   :', str(hist)[:300])

# ── 5. Total assets (prices every holding via the ticker feed) ──
print('total_assets    :', sdk.total_assets())

print('\nALL AUTH PROBES PASSED — the MD5 signing defaults are correct.')