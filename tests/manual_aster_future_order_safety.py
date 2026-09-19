"""Post-fix verification for nexrade/sdk/future/aster.py.

Drives the SDK with a stubbed API client (no network, no credentials) and
asserts the order-safety fixes landed: no timeInForce on MARKET, error codes
routed to skip_message, cancel_all_orders sourcing symbols from open orders,
modify_order not double-placing, and hedge-mode reduce detection.

Run:  python tests/manual_aster_future_order_safety.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexrade.sdk.future.aster import AsterFutureSdk

PASS = 0
FAIL = 0


def check(name, cond, extra=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {extra}")


def mk(**cfg):
    base = dict(enable_cache=False, api_key='0xuser', secret='0xsigner',
                passphrase='', debug=True, is_show_error=False)
    base.update(cfg)
    return AsterFutureSdk(base)


def order(**over):
    o = {'orderId': 1, 'clientOrderId': 'x', 'symbol': 'BTCUSDT', 'side': 'BUY',
         'status': 'NEW', 'price': '50000', 'origQty': '1', 'reduceOnly': False,
         'positionSide': 'BOTH', 'code': 200}
    o.update(over)
    return o


# ── place_order: timeInForce only on LIMIT ───────────────────────────────────
s = mk()
cap = {}
s.session_auth.place_order = lambda p: (cap.update(p), order())[1]

s.place_order('BTCUSDT', 1, 0, 'BUY', False, 'gtc', 'market')
check('MARKET omits timeInForce', 'timeInForce' not in cap, cap)
check('MARKET omits price', 'price' not in cap, cap)
check('MARKET type is MARKET', cap.get('type') == 'MARKET', cap)

cap.clear()
s.place_order('BTCUSDT', 1, 50000, 'BUY', False, 'post_only', 'limit')
check('LIMIT keeps timeInForce=GTX', cap.get('timeInForce') == 'GTX', cap)
check('LIMIT carries price', cap.get('price') is not None, cap)
check('LIMIT type is LIMIT', cap.get('type') == 'LIMIT', cap)

cap.clear()
s.place_order('BTCUSDT', 1, 50000, 'BUY', False, 'ioc', 'limit')
check('LIMIT force=ioc -> IOC', cap.get('timeInForce') == 'IOC', cap)

# ── place_order: error codes -> skip_message (no infinite retry) ──────────────
s = mk()
for code, label in ((-1106, 'timeInForce on MARKET'), (-2019, 'margin'),
                    (-2018, 'balance'), (-2022, 'reduceOnly'), (-1013, 'filter'),
                    (-1111, 'precision'), (-4131, 'percent price'), (-4164, 'notional')):
    s.session_auth.place_order = lambda p, c=code: {'code': c, 'msg': label}
    got = s.place_order('BTCUSDT', 1, 0, 'BUY', False, 'gtc', 'market')
    check(f'place_order {code} -> skip_message', got == s.skip_message, got)

s.session_auth.place_order = lambda p: {'code': -2010, 'msg': 'unknown transient'}
check('place_order transient -> error_message', s.place_order('BTCUSDT', 1, 0, 'BUY', False) == s.error_message)

# ── place_order: hedge mode sends positionSide, never reduceOnly ─────────────
s = mk(is_hedge_mode=True)
cap.clear()
s.session_auth.place_order = lambda p: (cap.update(p), order())[1]
s.place_order('BTCUSDT', 1, 50000, 'SELL', True)   # close long
check('hedge close-long -> positionSide=LONG', cap.get('positionSide') == 'LONG', cap)
check('hedge omits reduceOnly', 'reduceOnly' not in cap, cap)
cap.clear()
s.place_order('BTCUSDT', 1, 50000, 'SELL', False)  # open short
check('hedge open-short -> positionSide=SHORT', cap.get('positionSide') == 'SHORT', cap)

s = mk()
cap.clear()
s.session_auth.place_order = lambda p: (cap.update(p), order())[1]
s.place_order('BTCUSDT', 1, 50000, 'SELL', True)   # one-way reduce
check('one-way reduce -> reduceOnly=true', cap.get('reduceOnly') == 'true', cap)

# ── _order_reduces ───────────────────────────────────────────────────────────
red = AsterFutureSdk._order_reduces
check('one-way reduceOnly=True reduces', red({'reduceOnly': True, 'side': 'SELL'}) is True)
check('one-way reduceOnly=False does not', red({'reduceOnly': False, 'side': 'SELL'}) is False)
check('hedge SELL on LONG reduces', red({'positionSide': 'LONG', 'side': 'SELL'}) is True)
check('hedge BUY on LONG does not', red({'positionSide': 'LONG', 'side': 'BUY'}) is False)
check('hedge BUY on SHORT reduces', red({'positionSide': 'SHORT', 'side': 'BUY'}) is True)
check('hedge SELL on SHORT does not', red({'positionSide': 'SHORT', 'side': 'SELL'}) is False)
check('hedge leg wins over absent reduceOnly', red({'positionSide': 'LONG', 'side': 'SELL', 'reduceOnly': False}) is True)

# ── cancel_all_orders: symbols from OPEN ORDERS, not positions ───────────────
s = mk()
cancelled = []
s.session_auth.get_open_orders = lambda p: [order(symbol='BTCUSDT'), order(symbol='ETHUSDT')]
s.session_auth.cancel_all_orders = lambda p: cancelled.append(p) or {'code': 200}
res = s.cancel_all_orders()
check('cancel_all_orders fans out over open-order symbols',
      [c.get('symbol') for c in cancelled] == ['BTCUSDT', 'ETHUSDT'], cancelled)
check('cancel_all_orders returns the result list', isinstance(res, list), res)

# The regression: an open order on a symbol with NO position must still cancel.
s = mk()
cancelled = []
s.session_auth.get_open_orders = lambda p: [order(symbol='SOLUSDT')]
s.session_auth.cancel_all_orders = lambda p: cancelled.append(p) or {'code': 200}
s.cancel_all_orders()
check('cancels order on a flat symbol (position-sourced bug)', cancelled == [{'symbol': 'SOLUSDT'}], cancelled)

# ── modify_order: fetch-before-cancel, no double-place on failed cancel ───────
s = mk()
seq = []
s.session_auth.get_order = lambda p: seq.append('get') or order(side='SELL', reduceOnly=True, origQty='2')
s.session_auth.cancel_order = lambda p: seq.append('cancel') or {'code': 200}
placed = []
s.place_order = lambda *a, **k: placed.append((a, k)) or order()
s.modify_order('BTCUSDT', 51000, 2, 42)
check('modify_order fetches before cancelling', seq == ['get', 'cancel'], seq)
check('modify_order preserves reduce intent', placed and placed[0][0][4] is True, placed)
check('modify_order preserves side', placed and placed[0][0][3] == 'SELL', placed)

# A failed cancel must NOT fall through to a second live order.
s = mk()
placed = []
s.session_auth.get_order = lambda p: order(side='SELL', reduceOnly=True)
s.session_auth.cancel_order = lambda p: s.error_message
s.place_order = lambda *a, **k: placed.append(1) or order()
s.modify_order('BTCUSDT', 51000, 2, 42)
check('failed cancel does NOT place a second order', placed == [], placed)

# A hedge-mode reduce order must be recreated as a reduce, not an increase.
s = mk(is_hedge_mode=True)
placed = []
s.session_auth.get_order = lambda p: order(side='SELL', positionSide='LONG', reduceOnly=False)
s.session_auth.cancel_order = lambda p: {'code': 200}
s.place_order = lambda *a, **k: placed.append((a, k)) or order()
s.modify_order('BTCUSDT', 51000, 2, 42)
check('hedge reduce survives modify (increase bug)', placed and placed[0][0][4] is True, placed)

# ── cancel_side_orders: hedge-mode reduce matching ───────────────────────────
s = mk(is_hedge_mode=True)
cancelled = []
s.session_auth.cancel_order = lambda p: cancelled.append(p) or {'code': 200}
pending = [order(orderId=11, side='SELL', positionSide='LONG', reduceOnly=False),
           order(orderId=12, side='BUY', positionSide='SHORT', reduceOnly=False)]
s.cancel_side_orders('BTCUSDT', reduce=True, side='SELL', all_order=pending)
check('hedge: cancels the LONG-reducing SELL', [c.get('orderId') for c in cancelled] == [11], cancelled)

cancelled.clear()
s.cancel_side_orders('BTCUSDT', reduce=True, side='BUY', all_order=pending)
check('hedge: cancels the SHORT-reducing BUY', [c.get('orderId') for c in cancelled] == [12], cancelled)

# one-way still works
s = mk()
cancelled = []
s.session_auth.cancel_order = lambda p: cancelled.append(p) or {'code': 200}
pending = [order(orderId=21, side='SELL', reduceOnly=True),
           order(orderId=22, side='SELL', reduceOnly=False)]
s.cancel_side_orders('BTCUSDT', reduce=True, side='SELL', all_order=pending)
check('one-way: reduceOnly matching still works', [c.get('orderId') for c in cancelled] == [21], cancelled)

# no shared mutable default across calls
s = mk()
cancelled = []
s.session_auth.cancel_order = lambda p: cancelled.append(p) or {'code': 200}
s.cancel_side_orders('BTCUSDT', side='SELL',
                     all_order=[order(orderId=31, side='SELL'), order(orderId=32, side='SELL')])
first = len(cancelled)
s.cancel_side_orders('BTCUSDT', side='SELL',
                     all_order=[order(orderId=41, side='SELL'), order(orderId=42, side='SELL')])
check('orders_id default is not shared/mutated', len(cancelled) == first * 2, (first, len(cancelled)))

# ── get_precision: stepSize vs minQty ────────────────────────────────────────
s = mk()
s.get_symbol_details = lambda d=-1: {'code': 200, 'symbols': [{
    'symbol': 'BTCUSDT', 'contractType': 'PERPETUAL', 'status': 'TRADING',
    'pricePrecision': 2, 'quantityPrecision': 3,
    'filters': [{'filterType': 'PRICE_FILTER', 'tickSize': '0.10'},
                {'filterType': 'LOT_SIZE', 'minQty': '0.001', 'maxQty': '50', 'stepSize': '0.010'},
                {'filterType': 'MIN_NOTIONAL', 'notional': '5'}]}]}
p = s.get_precision('BTCUSDT')['BTCUSDT']
check('minStepQty is stepSize (not minQty)', p['minStepQty'] == 0.010, p['minStepQty'])
check('sizeMultiplier is stepSize', p['sizeMultiplier'] == 0.010, p['sizeMultiplier'])
check('minQty preserved separately', p['minQty'] == 0.001, p['minQty'])
check('mintradingQty preserved', p['mintradingQty'] == 0.001, p['mintradingQty'])
check('maxtradingQty from LOT_SIZE maxQty', p['maxtradingQty'] == 50.0, p['maxtradingQty'])
check('mintradeUSDT from notional', p['mintradeUSDT'] == 5.0, p['mintradeUSDT'])
check('minStepPrice from tickSize', p['minStepPrice'] == 0.10, p['minStepPrice'])

s.get_symbol_details = lambda d=-1: {'code': 200, 'symbols': [
    {'symbol': 'BTCUSDT', 'contractType': 'PERPETUAL', 'status': 'TRADING', 'filters': []},
    {'symbol': 'OLDUSDT', 'contractType': 'PERPETUAL', 'status': 'BREAK', 'filters': []},
    {'symbol': 'DELYUSDT', 'contractType': 'CURRENT_QUARTER', 'status': 'TRADING', 'filters': []}]}
allp = s.get_precision()
check('filters non-TRADING contracts', 'OLDUSDT' not in allp, list(allp))
check('filters non-PERPETUAL contracts', 'DELYUSDT' not in allp, list(allp))
check('keeps PERPETUAL+TRADING', 'BTCUSDT' in allp, list(allp))
check('unknown symbol -> {}', s.get_precision('NOPEUSDT') == {})

# ── get_klines signature no longer raises ────────────────────────────────────
s = mk()
cap = {}
s.session_unauth.get_kline = lambda p: (cap.update(p), [[1700000000000, '1', '2', '0.5', '1.5', '10', 0, '15000', 5, '0', '0', '0']])[1]
r = s.get_klines('BTCUSDT')
check('get_klines() callable with no optional args', isinstance(r, list) and r, r)
check('get_klines defaults to 1m', cap.get('interval') == '1m', cap)
check('get_klines defaults limit 200', cap.get('limit') == 200, cap)
s.get_klines('BTCUSDT', '1m', None, None, 5000)
check('get_klines clamps limit to 1500', cap.get('limit') == 1500, cap)
n = s.get_kline_normalize('BTCUSDT')
check('get_kline_normalize delegates + normalizes', isinstance(n, list) and len(n[0]) == 8, n)
check('get_kline_normalize unknown tf -> error_message', s.get_kline_normalize('BTCUSDT', '7m') == s.error_message)
check('get_klines unknown tf -> error_message', s.get_klines('BTCUSDT', '7m') == s.error_message)

# ── get_historical_position filters incomeType ──────────────────────────────
s = mk()
cap = {}
s.session_auth.get_income = lambda p: (cap.update(p), {'code': 200, 'data': []})[1]
s.get_historical_position('BTCUSDT', limit=99999)
check('incomeType=REALIZED_PNL', cap.get('incomeType') == 'REALIZED_PNL', cap)
check('limit clamped to 1000', cap.get('limit') == 1000, cap)

# ── locked book ──────────────────────────────────────────────────────────────
s = mk()
s.session_unauth.get_orderbook = lambda p: {'bids': [['100', '1']], 'asks': [['100', '1']]}
check('locked book get_price -> 0', s.get_price('BTCUSDT') == 0)
check('locked book get_bid_ask -> (0,0)', s.get_bid_ask('BTCUSDT') == (0, 0))
s.session_unauth.get_orderbook = lambda p: {'bids': [['100', '1']], 'asks': [['99', '1']]}
check('crossed book get_price -> 0', s.get_price('BTCUSDT') == 0)

# ── loop_cancel terminates on every terminal status ──────────────────────────
for st in ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'EXPIRED_IN_MATCH'):
    s = mk()
    s.get_order = lambda *a, st=st, **k: order(status=st)
    s.cancel_order = lambda *a, **k: {'code': 200}
    import time as _t
    t0 = _t.time()
    s.loop_cancel('BTCUSDT', 1)
    check(f'loop_cancel exits on {st}', _t.time() - t0 < 2, _t.time() - t0)

# A resting order (NEW) must actually be cancelled, not treated as terminal.
s = mk()
cancelled = []
s.get_order = lambda *a, **k: order(status='NEW')
s.cancel_order = lambda *a, **k: (cancelled.append(1), {'code': 200})[1]
s.loop_cancel('BTCUSDT', 1)
check('loop_cancel cancels a NEW order', cancelled == [1], cancelled)

# ── get_order writes the ORDER_DETAIL cache ──────────────────────────────────
s = mk(enable_cache=True)
saved = {}
s.redis_cache.save_data = lambda *a, **k: saved.update({'args': a})
s.session_auth.get_order = lambda p: order()
s.get_order('BTCUSDT', 99, delay=-1)
check('get_order writes ORDER_DETAIL cache', saved.get('args') and 'ORDER_DETAIL' in str(saved['args']), saved)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
