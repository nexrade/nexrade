"""Live public-endpoint and stubbed authenticated test for Bitunix Futures SDK.

Exercises every public required method against fapi.bitunix.com and asserts
the unified output shapes, then validates signed order placement and cancel
logic through a stubbed session.

Run:  python tests/manual_bitunix_future_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.bitunix import BitunixFutureSdk
from nexrade.api.bitunix.v1.future import BitunixFutureApi

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    print(f"{'PASS' if cond else 'FAIL'}  {name}"
          f"{('  |  ' + str(detail)) if detail != '' else ''}")
    if not cond:
        failures.append(name)


def main():
    c = BitunixFutureSdk({'debug': True, 'is_show_error': True})

    # ---- price ----
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', isinstance(ask, float) and ask > 0, ask)
    check('get_price bid > 0', isinstance(bid, float) and bid > 0, bid)

    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))

    # ---- orderbook ----
    ob_raw = c.get_orderbook(SYMBOL, 15)
    check('get_orderbook raw', isinstance(ob_raw, dict) and 'bids' in ob_raw.get('data', {}))

    ob = c.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook_normalize 5 levels',
          isinstance(ob, dict) and len(ob.get('bids', [])) == 5 and len(ob.get('asks', [])) == 5)
    check('bids descending',
          all(ob['bids'][i][0] >= ob['bids'][i + 1][0] for i in range(4)))
    check('asks ascending',
          all(ob['asks'][i][0] <= ob['asks'][i + 1][0] for i in range(4)))
    check('levels are float pairs',
          all(isinstance(x, float) for l in ob['bids'] + ob['asks'] for x in l))

    # ---- klines ----
    kl = c.get_kline_normalize(SYMBOL, '1m', limit=5)
    check('kline_normalize 5 rows', isinstance(kl, list) and len(kl) == 5, len(kl))
    if isinstance(kl, list) and len(kl) >= 2:
        check('kline rows have 8 fields', all(len(r) == 8 for r in kl))
        check('kline ts in ms', all(r[0] > 10 ** 12 for r in kl), kl[0][0])
        check('kline sorted ascending',
              all(kl[i][0] <= kl[i + 1][0] for i in range(len(kl) - 1)))
        check('kline high >= low', all(r[2] >= r[3] for r in kl))

    for tf in ('1m', '5m', '15m', '30m', '1h', '2h', '4h', '1d'):
        r = c.get_kline_normalize(SYMBOL, tf, limit=3)
        check(f'kline interval {tf}', isinstance(r, list) and len(r) > 0)

    # ---- tickers ----
    tkn = c.get_ticker_normalize()
    check('ticker_normalize list > 100', isinstance(tkn, list) and len(tkn) > 100, len(tkn))
    btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
    check('BTCUSDT in tickers', btc is not None)
    if btc:
        check('ticker lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
        check('ticker openPrice > 0', btc['openPrice'] > 0, btc['openPrice'])
        check('ticker priceChange derived', btc['priceChange'] != 0.0 or btc['openPrice'] == btc['lastPrice'])

    # ---- precision ----
    prec = c.get_precision('BTCUSDT')
    check('get_precision single symbol', isinstance(prec, dict) and 'BTCUSDT' in prec)
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('BTC pricePrecision is 1', e['pricePrecision'] == 1, e['pricePrecision'])
        check('BTC qtyPrecision is 4', e['qtyPrecision'] == 4, e['qtyPrecision'])
        check('BTC minLever is 1', e['minLever'] == 1, e['minLever'])
        check('BTC maxLever is 200', e['maxLever'] == 200, e['maxLever'])

    # ---- funding rate ----
    fr = c.get_funding_rate_normalize(SYMBOL)
    check('funding_rate_normalize', isinstance(fr, dict) and 'funding_rate' in fr and fr.get('next_funding_time') > 0, fr)

    # ---- stubbed authenticated checks ----
    captured = {}

    class _StubAuth:
        def place_order(self, params):
            captured['place_order'] = params
            return {'code': 0, 'data': {'orderId': '98765', 'clientId': params.get('clientId')}, 'msg': 'Success'}

        def cancel_orders(self, params):
            captured['cancel_orders'] = params
            return {'code': 0, 'data': {'successList': [{'orderId': '98765'}]}, 'msg': 'Success'}

        def modify_order(self, params):
            captured['modify_order'] = params
            return {'code': 0, 'data': {'orderId': params.get('orderId')}, 'msg': 'Success'}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        # place order
        c.place_order('BTCUSDT', 0.1, 80000.0, 'buy', False, force='post_only')
        p = captured.get('place_order', {})
        check('place_order symbol', p.get('symbol') == 'BTCUSDT', p.get('symbol'))
        check('place_order side is BUY', p.get('side') == 'BUY', p.get('side'))
        check('place_order orderType is LIMIT', p.get('orderType') == 'LIMIT', p.get('orderType'))
        check('place_order effect is POST_ONLY', p.get('effect') == 'POST_ONLY', p.get('effect'))
        check('place_order reduceOnly is False', p.get('reduceOnly') is False)

        # cancel order
        c.cancel_order('BTCUSDT', orderId='98765')
        cp = captured.get('cancel_orders', {})
        check('cancel_order orderList format', cp.get('orderList') == [{'orderId': '98765'}], cp)

        # modify order
        c.modify_order('BTCUSDT', newPrice=80500.0, newSize=0.2, orderId='98765')
        mp = captured.get('modify_order', {})
        check('modify_order price', mp.get('price') == '80500', mp.get('price'))
        check('modify_order qty', mp.get('qty') == '0.2', mp.get('qty'))
        check('modify_order orderId', mp.get('orderId') == '98765', mp.get('orderId'))

    finally:
        c.session_auth = real_auth

    # ---- signing unit check ----
    api = BitunixFutureApi('test_key', 'test_secret')
    q = api._query_to_sign({'symbol': 'BTCUSDT', 'limit': 15})
    check('query_to_sign concatenation', q == 'limit15symbolBTCUSDT', q)

    b = api._body_to_sign({'symbol': 'BTCUSDT', 'qty': '0.1'})
    check('body_to_sign compact json', b == '{"symbol":"BTCUSDT","qty":"0.1"}', b)

    s = api._sign('nonce123', '1700000000000', q, b)
    check('signature length is 64 hex', len(s) == 64, len(s))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all Bitunix futures checks passed!")
    return 0


if __name__ == '__main__':
    sys.exit(main())
