"""Live public + stubbed authenticated verification for the Blofin futures SDK.

Exercises the public required methods against openapi.blofin.com, then checks
the signed wire format (headers, auth string, order payload) without touching
an account.

Run:  python tests/manual_blofin_future_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.blofin import BlofinFutureSdk
from nexrade.api.blofin.v1.future import BlofinFutureApi
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    marker = 'PASS' if cond else 'FAIL'
    print('%s  %s  |  %s' % (marker, name, detail) if detail != '' else '%s  %s' % (marker, name))
    if not cond:
        failures.append(name)


def main():
    c = BlofinFutureSdk({'debug': True, 'is_show_error': True})

    # ---- price / book ----
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', isinstance(ask, float) and ask > 0, ask)
    check('get_price bid > 0', isinstance(bid, float) and bid > 0, bid)
    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))

    ob = c.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook_normalize 5 levels',
          len(ob.get('bids', [])) == 5 and len(ob.get('asks', [])) == 5)
    check('bids descending', all(ob['bids'][i][0] >= ob['bids'][i + 1][0] for i in range(4)))
    check('asks ascending', all(ob['asks'][i][0] <= ob['asks'][i + 1][0] for i in range(4)))

    # ---- klines ----
    kl = c.get_kline_normalize(SYMBOL, '1m', limit=5)
    check('kline_normalize 5 rows', isinstance(kl, list) and len(kl) == 5, len(kl))
    if isinstance(kl, list) and len(kl) >= 2:
        check('kline rows 8 fields', all(len(r) == 8 for r in kl))
        check('kline ts ms', all(r[0] > 10 ** 12 for r in kl))
        check('kline ascending', all(kl[i][0] <= kl[i + 1][0] for i in range(len(kl) - 1)))
        check('kline has base volume', kl[0][5] > 0, kl[0])
    for tf in ('1m', '5m', '15m', '30m', '1h', '4h', '1d', '1w'):
        r = c.get_kline_normalize(SYMBOL, tf, limit=2)
        check('kline interval ' + tf, isinstance(r, list) and len(r) > 0)

    # ---- trades ----
    tr = c.get_market_trades_normalize(SYMBOL, limit=10)
    check('trades_normalize list', isinstance(tr, list) and len(tr) > 0, len(tr))
    if tr:
        t0 = tr[0]
        check('trade keys', set(t0.keys()) == {'price', 'quantity', 'timestamp', 'is_buyer_maker'})
        check('trade ts ms', t0['timestamp'] > 10 ** 12, t0['timestamp'])

    # ---- tickers ----
    tkn = c.get_ticker_normalize()
    check('tickers > 100', isinstance(tkn, list) and len(tkn) > 100, len(tkn))
    btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
    check('BTCUSDT in tickers', btc is not None)
    if btc:
        check('ticker schema keys', set(btc.keys()) == set(_UNIFIED_TICKER_KEYS))
        check('ticker last > 0', btc['lastPrice'] > 0, btc['lastPrice'])
        check('ticker bid <= ask', btc['bidPrice'] > 0 and btc['bidPrice'] <= btc['askPrice'],
              (btc['bidPrice'], btc['askPrice']))

    # ---- precision ----
    prec = c.get_precision('BTCUSDT')
    check('get_precision single', isinstance(prec, dict) and 'BTCUSDT' in prec)
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('pricePrecision int', isinstance(e['pricePrecision'], int), e['pricePrecision'])
        check('sizeMultiplier > 0', e['sizeMultiplier'] > 0, e['sizeMultiplier'])
        check('maxLever >= 1', e['maxLever'] >= 1, e['maxLever'])
    allp = c.get_precision()
    check('precision full map > 100', isinstance(allp, dict) and len(allp) > 100, len(allp))

    # ---- funding ----
    fr = c.get_funding_rate_normalize(SYMBOL)
    check('funding_rate_normalize', isinstance(fr, dict) and 'funding_rate' in fr, fr)

    # ---- signed wire format (stubbed, no account touched) ----
    captured = {}

    class _StubAuth(object):
        def place_order(self, params):
            captured['order'] = params
            return {'code': '0', 'msg': 'success', 'data': [{'orderId': '11111'}]}

        def cancel_order(self, params):
            captured['cancel'] = params
            return {'code': '0', 'msg': 'success', 'data': [{'orderId': '11111'}]}

        def cancel_batch_orders(self, params):
            captured['cancel_batch'] = params
            return {'code': '0', 'msg': 'success', 'data': []}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        c.place_order('BTCUSDT', 1, 86000.0, 'buy', False, force='post_only')
        p = captured.get('order', {})
        check('place instId hyphen', p.get('instId') == 'BTC-USDT', p.get('instId'))
        check('place side buy', p.get('side') == 'buy', p.get('side'))
        check('place orderType limit', p.get('orderType') == 'limit', p.get('orderType'))
        check('place marginMode cross', p.get('marginMode') == 'cross', p.get('marginMode'))
        check('place post_only type', p.get('type') == 'post_only', p.get('type'))
        check('place price', p.get('price') == '86000', p.get('price'))

        c.place_order('BTCUSDT', 1, 0, 'buy', True, force='gtc', orderType='market')
        p = captured.get('order', {})
        check('place market orderType', p.get('orderType') == 'market')

        c.place_order('BTCUSDT', 1, 86000.0, 'buy', True, force='gtc')
        check('place reduceOnly true', captured['order'].get('reduceOnly') == 'true')

        c.cancel_order('BTCUSDT', orderId='11111')
        check('cancel orderId', captured.get('cancel') == {'instId': 'BTC-USDT', 'orderId': '11111'},
              captured.get('cancel'))
        c.cancel_order('BTCUSDT', clientOid='c1')
        check('cancel clientOrderId', captured.get('cancel') == {'instId': 'BTC-USDT', 'clientOrderId': 'c1'},
              captured.get('cancel'))
    finally:
        c.session_auth = real_auth

    # ---- signing unit check ----
    api = BlofinFutureApi('k', 's', 'pp')
    ts = '1790097036272'
    headers = api._sign('GET', '/api/v1/account/positions',
                        'instId=BTC-USDT', '', ts)
    check('sign headers present',
          {'ACCESS-KEY', 'ACCESS-PASSPHRASE', 'ACCESS-TIMESTAMP', 'ACCESS-NONCE', 'ACCESS-SIGN'}
          <= set(headers.keys()), sorted(headers))
    check('ACCESS-TIMESTAMP == ACCESS-NONCE',
          headers['ACCESS-TIMESTAMP'] == headers['ACCESS-NONCE'] == ts)
    check('ACCESS-SIGN base64(hex) 88', len(headers['ACCESS-SIGN']) == 88, len(headers['ACCESS-SIGN']))

    # recompute the signature manually for a POST with body
    import base64, hashlib, hmac
    body = '{"instId":"BTC-USDT"}'
    auth = '/api/v1/trade/order' + 'POST' + ts + ts + body
    digest = hmac.new(b's', auth.encode('utf-8'), hashlib.sha256).hexdigest()
    expect = base64.b64encode(digest.encode('utf-8')).decode('utf-8')
    hp = api._sign('POST', '/api/v1/trade/order', '', body, ts)
    check('POST ACCESS-SIGN recomputes', hp['ACCESS-SIGN'] == expect, (hp['ACCESS-SIGN'], expect))

    print()
    if failures:
        print(str(len(failures)) + ' FAILED: ' + str(failures))
        return 1
    print('All Blofin futures checks passed!')
    return 0


if __name__ == '__main__':
    sys.exit(main())