"""Live public-endpoint and stubbed authenticated test for ApeX Omni Futures SDK.

Exercises every public required method against omni.apex.exchange and asserts
the unified output shapes, then validates signed order placement and cancel
logic through a stubbed session.

Run:  python tests/manual_apex_future_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.apex import ApexFutureSdk
from nexrade.api.apex.v3.future import ApexFutureApi
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    print(f"{'PASS' if cond else 'FAIL'}  {name}"
          f"{('  |  ' + str(detail)) if detail != '' else ''}")
    if not cond:
        failures.append(name)


def main():
    c = ApexFutureSdk({'debug': True, 'is_show_error': True})

    # ---- price ----
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', isinstance(ask, float) and ask > 0, ask)
    check('get_price bid > 0', isinstance(bid, float) and bid > 0, bid)

    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))

    # ---- orderbook ----
    ob_raw = c.get_orderbook(SYMBOL, 15)
    check('get_orderbook raw', isinstance(ob_raw, dict) and 'a' in ob_raw.get('data', {}))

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

    # ---- trades ----
    trn = c.get_market_trades_normalize(SYMBOL, limit=5)
    check('trades_normalize list', isinstance(trn, list) and len(trn) > 0, len(trn))
    if trn:
        t0 = trn[0]
        check('trade keys', set(t0.keys()) == {'price', 'quantity', 'timestamp', 'is_buyer_maker'})
        check('trade price > 0', t0['price'] > 0, t0['price'])
        check('trade timestamp in ms', t0['timestamp'] > 10 ** 12, t0['timestamp'])

    # ---- tickers ----
    tkn = c.get_ticker_normalize(symbol=SYMBOL)
    check('ticker_normalize list', isinstance(tkn, list) and len(tkn) > 0, len(tkn))
    btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
    check('BTCUSDT in tickers', btc is not None)
    if btc:
        check('ticker lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
        check('ticker openPrice > 0', btc['openPrice'] > 0, btc['openPrice'])
        check('ticker priceChange derived', btc['priceChange'] != 0.0 or btc['openPrice'] == btc['lastPrice'])
        check('ticker schema keys', set(btc.keys()) == set(_UNIFIED_TICKER_KEYS))

    # ---- precision ----
    prec = c.get_precision('BTCUSDT')
    check('get_precision single symbol', isinstance(prec, dict) and 'BTCUSDT' in prec)
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('BTC pricePrecision is 1', e['pricePrecision'] == 1, e['pricePrecision'])
        check('BTC qtyPrecision is 3', e['qtyPrecision'] == 3, e['qtyPrecision'])
        check('BTC minLever is 1', e['minLever'] == 1, e['minLever'])
        check('BTC maxLever is 100', e['maxLever'] == 100, e['maxLever'])
        check('BTC nativeSymbol is BTC-USDT', e['nativeSymbol'] == 'BTC-USDT', e['nativeSymbol'])

    # ---- funding rate ----
    fr = c.get_funding_rate_normalize(SYMBOL)
    check('funding_rate_normalize', isinstance(fr, dict) and 'funding_rate' in fr and fr.get('next_funding_time') > 0, fr)

    # ---- stubbed authenticated checks ----
    captured = {}

    class _StubAuth:
        def place_order(self, params):
            captured['place_order'] = params
            return {'code': 0, 'data': {'id': '98765', 'clientId': params.get('clientOrderId')}}

        def cancel_order(self, params):
            captured['cancel_order'] = params
            return {'code': 0, 'data': '98765'}

        def cancel_order_by_client_id(self, params):
            captured['cancel_order_by_client_id'] = params
            return {'code': 0, 'data': 'client_123'}

        def cancel_all_orders(self, params):
            captured['cancel_all_orders'] = params
            return {'code': 0, 'data': ''}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        # place order — needs an L2 signature; supply a stub to reach the wire
        c.place_order('BTCUSDT', 0.01, 80000.0, 'buy', False, force='post_only',
                      signature='0xSTUBZKSIG')
        p = captured.get('place_order', {})
        check('place_order symbol has hyphen', p.get('symbol') == 'BTC-USDT', p.get('symbol'))
        check('place_order side is BUY', p.get('side') == 'BUY', p.get('side'))
        check('place_order type is LIMIT', p.get('type') == 'LIMIT', p.get('type'))
        check('place_order timeInForce is POST_ONLY', p.get('timeInForce') == 'POST_ONLY', p.get('timeInForce'))
        check('place_order reduceOnly is False', p.get('reduceOnly') is False)
        check('place_order clientId key (wire parity)', 'clientId' in p and 'clientOrderId' not in p, sorted(p))
        check('place_order brokerId present', p.get('brokerId') == '6956', p.get('brokerId'))
        check('place_order signature forwarded', p.get('signature') == '0xSTUBZKSIG')
        # expiration must be SECONDS, not ms — a ~1.7e9 magnitude, not ~1.7e12
        check('place_order expiration in seconds',
              1_000_000_000 < p.get('expiration', 0) < 10_000_000_000, p.get('expiration'))
        # limitFee uses 0.0005 taker, not 0.005 (10x): 80000*0.01*0.0005 = 0.4
        check('place_order limitFee uses 0.0005 taker',
              abs(float(p.get('limitFee', 0)) - 0.4) < 1e-6, p.get('limitFee'))

        # Without an L2 signature, place_order must refuse rather than send
        captured.pop('place_order', None)
        no_sig = c.place_order('BTCUSDT', 0.01, 80000.0, 'buy', False)
        check('place_order without signature -> error_message (no request sent)',
              no_sig == c.error_message and 'place_order' not in captured,
              (no_sig, 'place_order' in captured))

        # cancel order by orderId
        c.cancel_order('BTCUSDT', orderId='98765')
        cp = captured.get('cancel_order', {})
        check('cancel_order id format', cp == {'id': '98765'}, cp)

        # cancel order by clientOid
        c.cancel_order('BTCUSDT', clientOid='client_123')
        cp2 = captured.get('cancel_order_by_client_id', {})
        check('cancel_order_by_client_id format', cp2 == {'id': 'client_123'}, cp2)

        # cancel all on symbol
        c.cancel_orders('BTCUSDT')
        ca = captured.get('cancel_all_orders', {})
        check('cancel_orders symbol has hyphen', ca.get('symbol') == 'BTC-USDT', ca)

        # cancel all across all symbols
        c.cancel_all_orders()
        ca2 = captured.get('cancel_all_orders', {})
        check('cancel_all_orders empty params', ca2 == {}, ca2)

    finally:
        c.session_auth = real_auth

    # ---- signing unit check ----
    api = ApexFutureApi('test_key', 'test_secret', 'test_pass')
    full_path, body, headers = api._sign('GET', '/api/v3/open-orders', {'symbol': 'BTC-USDT'}, '1700000000000')
    check('sign GET full_path', full_path == '/api/v3/open-orders?symbol=BTC-USDT', full_path)
    check('sign GET headers present', 'APEX-SIGNATURE' in headers and 'APEX-API-KEY' in headers)
    check('sign GET timestamp header', headers['APEX-TIMESTAMP'] == '1700000000000')

    full_path_post, body_post, headers_post = api._sign('POST', '/api/v3/delete-open-orders', {'symbol': 'BTC-USDT'}, '1700000000000')
    check('sign POST body_data', body_post == 'symbol=BTC-USDT', body_post)
    check('sign POST content-type', headers_post['Content-Type'] == 'application/x-www-form-urlencoded')

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("All ApeX Omni futures checks passed!")
    return 0


if __name__ == '__main__':
    sys.exit(main())
