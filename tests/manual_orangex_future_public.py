"""Live public-endpoint verification for OrangeX Futures SDK.

Run:  python tests/manual_orangex_future_public.py
"""
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from nexrade.sdk.future.orangex import OrangexFutureSdk
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS
SYMBOL = 'BTCUSDT'
failures = []

def check(name, cond, detail=''):
    marker = 'PASS' if cond else 'FAIL'
    print(f'{marker}  {name}{f"  |  {detail}" if detail else ""}')
    if not cond:
        failures.append(name)

def main():
    s = OrangexFutureSdk({'enable_cache': False, 'debug': True})
    # reformat
    check('reformat BTCUSDT -> BTC-USDT-PERPETUAL',
          s.reformat_symbol('BTCUSDT') == 'BTC-USDT-PERPETUAL')
    check('reformat lower', s.reformat_symbol('btcusdt') == 'BTC-USDT-PERPETUAL')
    # price / bid_ask
    p = s.get_price(SYMBOL)
    check('price > 0', isinstance(p, float) and p > 0, p)
    b, a = s.get_bid_ask(SYMBOL)
    check('bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))
    # orderbook
    ob = s.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook 5 levels', isinstance(ob, dict) and
          len(ob.get('bids',[])) == 5 and len(ob.get('asks',[])) == 5)
    check('bids desc', all(ob['bids'][i][0] >= ob['bids'][i+1][0] for i in range(4)))
    check('asks asc', all(ob['asks'][i][0] <= ob['asks'][i+1][0] for i in range(4)))
    # tickers
    tk = s.get_ticker_normalize()
    check('tickers > 10', isinstance(tk, list) and len(tk) > 10, len(tk))
    if tk:
        btc = next((t for t in tk if t['symbol'] == 'BTCUSDT'), None)
        check('BTCUSDT in tickers', btc is not None)
        if btc:
            check('ticker schema', set(btc.keys()) == set(_UNIFIED_TICKER_KEYS))
            check('lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
    # precision
    prec = s.get_precision('BTC-USDT')
    check('precision single', isinstance(prec, dict) and 'BTCUSDT' in prec)
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('pricePrecision int', isinstance(e['pricePrecision'], int))
        check('qtyPrecision int', isinstance(e['qtyPrecision'], int))
        check('sizeMultiplier > 0', e['sizeMultiplier'] > 0, e['sizeMultiplier'])
        check('maxLever >= 1', e['maxLever'] >= 1, e['maxLever'])
    full = s.get_precision()
    check('precision full > 100', isinstance(full, dict) and len(full) > 100, len(full))
    print()
    if failures:
        print(f'{len(failures)} FAILED: {failures}')
        return 1
    print('All OrangeX futures public checks passed')
    return 0

if __name__ == '__main__':
    import os
    sys.exit(main())
