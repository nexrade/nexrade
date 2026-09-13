# -*- coding: utf-8 -*-
"""Hotcoin USDT-M futures — authenticated live verification.

Credentials are read from the environment (never hardcode them here):
  HOTCOIN_API_KEY / HOTCOIN_SECRET  (or export via BOT_ACCOUNT for the
  aggregator). Run:  python tests/manual_hotcoin_future_auth.py

This exercises the two things dummy-credential probes CANNOT verify,
because the gateway checks key existence before signature validity
(both variants return the same HTTP 401 {"message": "无效的ACCESS-KEY"}):

  1. SIGN_HOST  — the signature payload canonicalizes "api.hotcoin.top"
     (doc-mandated; differs from the request host api-ct.hotcoin.fit,
     which live probing confirmed is the only host that serves traffic —
     api.hotcoin.top doesn't even resolve, so it exists ONLY inside the
     signature string).
  2. SIGN_METHOD — the real HTTP verb is signed by default (GET/POST/
     DELETE); the spot API's doc example instead always signed "GET\n".

If get_account_wallet() below succeeds → both defaults are correct.
If it fails with a signature error ("签名" / "signature"), flip the
one-line constants in nexrade/api/hotcoin/v1/future.py:

    HotcoinFutureApi.SIGN_METHOD = 'GET'   # try spot-style always-GET first
    # and/or
    HotcoinFutureApi.SIGN_HOST = 'api-ct.hotcoin.fit'  # try request host

All calls here are READ-ONLY (wallet, positions, configs, open orders).
No orders are placed.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nexrade.sdk.future.hotcoin import HotcoinFutureSdk

API_KEY = os.environ.get('HOTCOIN_API_KEY', '')
SECRET = os.environ.get('HOTCOIN_SECRET', '')
if not API_KEY or not SECRET:
    print('Set HOTCOIN_API_KEY and HOTCOIN_SECRET in the environment first.')
    sys.exit(1)

sdk = HotcoinFutureSdk({
    'api_key': API_KEY,
    'secret': SECRET,
    'debug': True,          # no 30-60s error sleeps while probing
    'enable_cache': False,
})

# ── 1. GET, signed — the discriminator for SIGN_HOST / SIGN_METHOD ──
wallet = sdk.get_account_wallet(delay=0)
print('wallet          :', wallet)
assert isinstance(wallet, list), 'AUTH FAILED — see SIGN_HOST/SIGN_METHOD notes above'

usdt = sdk.get_balance('USDT', delay=0)
print('balance USDT    :', usdt, '(equity, available)')

# ── 2. Positions (bare list) ──
positions = sdk.my_position(delay=0)
print('positions raw   :', positions)
print('positions norm  :', sdk.my_position_normalize(delay=0))

# ── 3. Per-contract margin account + configs (bare dicts) ──
acct = sdk.session_auth.get_account_assets({'contractCode': 'btcusdt'})
print('btcusdt account :', acct)
cfgs = sdk.session_auth.get_position_configs({'contractCode': 'btcusdt'})
print('btcusdt configs :', cfgs)

# ── 4. Open orders for one symbol (bare list) ──
pending = sdk.get_pending_orders('BTCUSDT', delay=0)
print('pending orders  :', pending)

# ── 5. Deal record (envelope) ──
deals = sdk.get_historical_position(symbol='BTCUSDT', limit=5, delay=0)
print('deal record     :', str(deals)[:400])

print('\nALL AUTH PROBES PASSED — SIGN_HOST and SIGN_METHOD defaults are correct.')
