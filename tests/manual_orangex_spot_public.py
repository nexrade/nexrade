"""Live public-endpoint verification for OrangeX Spot SDK.

Run:  python tests/manual_orangex_spot_public.py
"""
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from nexrade.sdk.spot.orangex import OrangexSpotSdk
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS
SYMBOL = 'BTCUSDT'
failures = []

def check(name, cond, detail=''):
    marker = 'PASS' if cond else 'FAIL'
    print(f'{marker}  {name}{f"  |  {detail}" if detail else ""}')
    if not cond:
        failures.append(name)

def main():
    s = OrangexSpotSdk({'enable_cache': False, 'debug': True})
    check('reformat BTCUSDT -> BTC-USDT-SPOT',
          s.reformat_symbol('BTCUSDT') == 'BTC-USDT-SPOT')
    p = s.get_price(SYMBOL)
    check('price > 0', isinstance(p, float) and p > 0, p)
    b, a = s.get_bid_ask(SYMBOL)
    check('bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))
    ob = s.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook 5 levels', isinstance(ob, dict) and
          len(ob.get('bids',[])) == 5 and len(ob.get('asks',[])) == 5)
    tr = s.get_market_trades_normalize(SYMBOL, limit=5)
    check('trades normalize', isinstance(tr, list) and len(tr) > 0, len(tr))
    tk = s.get_ticker_normalize()
    check('tickers > 10', isinstance(tk, list) and len(tk) > 10, len(tk))
    if tk:
        btc = next((t for t in tk if t['symbol'] == 'BTCUSDT'), None)
        check('BTCUSDT in tickers', btc is not None)
        if btc:
            check('ticker schema', set(btc.keys()) == set(_UNIFIED_TICKER_KEYS))
    prec = s.get_precision('BTCUSDT')
    check('precision single', isinstance(prec, dict) and 'BTCUSDT' in prec)
    full = s.get_precision()
    check('precision full > 100', isinstance(full, dict) and len(full) > 100, len(full))
    print()
    if failures:
        print(f'{len(failures)} FAILED: {failures}')
        return 1
    print('All OrangeX spot public checks passed')
    return 0

if __name__ == '__main__':
    sys.exit(main())
