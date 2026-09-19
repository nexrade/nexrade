"""Live public-endpoint and stubbed authenticated test for CoinW Futures SDK.

Exercises every public required method against api.coinw.com (the futures
``/v1/perpum...`` API shares the spot host) and asserts the unified output
shapes, then validates signed order placement / close / cancel / amend logic
through a stubbed session.

Run:  python tests/manual_coinw_future_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.coinw import CoinwFutureSdk

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    print(f"{'PASS' if cond else 'FAIL'}  {name}"
          f"{('  |  ' + str(detail)) if detail != '' else ''}")
    if not cond:
        failures.append(name)


def main():
    c = CoinwFutureSdk({'debug': True, 'is_show_error': True})

    # ---- symbol mapping ----
    check('reformat BTCUSDT -> BTC', c.reformat_symbol('BTCUSDT') == 'BTC')
    check('reformat BTCUSDC -> BTC_USDC',
          c.reformat_symbol('BTCUSDC') == 'BTC_USDC')
    check('reformat 1000PEPEUSDT -> 1000PEPE',
          c.reformat_symbol('1000PEPEUSDT') == '1000PEPE')

    # ---- price ----
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', isinstance(ask, (int, float)) and ask > 0, ask)
    check('get_price bid > 0', isinstance(bid, (int, float)) and bid > 0, bid)

    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))

    # ---- orderbook ----
    ob_raw = c.get_orderbook(SYMBOL, 15)
    check('get_orderbook raw',
          isinstance(ob_raw, dict) and 'asks' in ob_raw.get('data', {}))

    ob = c.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook_normalize capped at 5',
          isinstance(ob, dict) and len(ob.get('bids', [])) <= 5
          and len(ob.get('asks', [])) <= 5)
    check('bids descending',
          all(ob['bids'][i][0] >= ob['bids'][i + 1][0]
              for i in range(len(ob['bids']) - 1)))
    check('asks ascending',
          all(ob['asks'][i][0] <= ob['asks'][i + 1][0]
              for i in range(len(ob['asks']) - 1)))
    check('levels are float pairs',
          all(isinstance(x, float) for l in ob['bids'] + ob['asks'] for x in l))

    # ---- trades ----
    tr = c.get_market_trades_normalize(SYMBOL, limit=5)
    check('market_trades_normalize list',
          isinstance(tr, list) and len(tr) > 0, len(tr))
    if tr:
        check('trade schema keys',
              set(tr[0].keys()) == {'price', 'quantity', 'timestamp',
                                    'is_buyer_maker'}, tr[0].keys())
        check('is_buyer_maker is a bool',
              all(isinstance(x['is_buyer_maker'], bool) for x in tr))
        # `direction` is the MAKER side on this venue (live-verified: the
        # direction-vs-next-move association is negative), so a 'long' print
        # means the resting buyer was filled -> is_buyer_maker True.
        check('quantity is base coins (multiple of oneLotSize 0.001)',
              all(abs(x['quantity'] * 1000 - round(x['quantity'] * 1000)) < 1e-6
                  for x in tr))

    # ---- klines ----
    kl = c.get_kline_normalize(SYMBOL, '1m', limit=5)
    check('kline_normalize 5 rows', isinstance(kl, list) and len(kl) == 5,
          len(kl) if isinstance(kl, list) else kl)
    if isinstance(kl, list) and len(kl) >= 2:
        check('kline rows have 8 fields', all(len(r) == 8 for r in kl))
        check('kline ts in ms', all(r[0] > 10 ** 12 for r in kl), kl[0][0])
        check('kline sorted ascending',
              all(kl[i][0] <= kl[i + 1][0] for i in range(len(kl) - 1)))
        check('kline OHLC bounds', all(r[3] <= r[1] <= r[2] for r in kl))

    for tf in ('1m', '5m', '15m', '30m', '1h', '4h', '1d', '1w'):
        r = c.get_kline_normalize(SYMBOL, tf, limit=3)
        check(f'kline interval {tf}', isinstance(r, list) and len(r) > 0)

    # ---- tickers ----
    tkn = c.get_ticker_normalize()
    check('ticker_normalize list > 100',
          isinstance(tkn, list) and len(tkn) > 100, len(tkn) if isinstance(tkn, list) else tkn)
    btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
    check('BTCUSDT in tickers', btc is not None)
    if btc:
        check('ticker lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
        check('ticker openPrice derived > 0', btc['openPrice'] > 0, btc['openPrice'])
        check('ticker priceChangePercent is percent',
              isinstance(btc['priceChangePercent'], (int, float)))

    # ---- precision ----
    prec = c.get_precision('BTCUSDT')
    check('get_precision single symbol',
          isinstance(prec, dict) and 'BTCUSDT' in prec, list(prec)[:3])
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('BTC pricePrecision is 1', e['pricePrecision'] == 1,
              e['pricePrecision'])
        check('BTC qtyPrecision is 0 (contracts)', e['qtyPrecision'] == 0,
              e['qtyPrecision'])
        check('BTC minLever is 1', e['minLever'] == 1, e['minLever'])
        check('BTC maxLever is 200', e['maxLever'] == 200, e['maxLever'])
        check('BTC contract oneLotSize 0.001', e['oneLotSize'] == 0.001,
              e['oneLotSize'])

    # ---- funding rate ----
    fr = c.get_funding_rate(SYMBOL)
    check('funding_rate float', isinstance(fr, (int, float)), fr)

    # ---- stubbed authenticated checks ----
    captured = {}

    class _StubAuth:
        def place_order(self, params):
            captured['place_order'] = params
            return {'code': 0,
                    'data': {'value': '33308751556999718', 'ts': 1775443378356},
                    'msg': ''}

        def get_positions(self, params):
            captured['get_positions'] = params
            return {'code': 0, 'data': [
                {'id': 1001, 'instrument': 'BTC', 'direction': 'long',
                 'currentPiece': 3},
                {'id': 1002, 'instrument': 'BTC', 'direction': 'short',
                 'currentPiece': 5},
            ], 'msg': ''}

        def get_positions_all(self, params):
            return {'code': 0, 'data': [], 'msg': ''}

        def close_position(self, params):
            captured['close_position'] = params
            return {'code': 0,
                    'data': {'value': '33308751557000001', 'ts': 1775443378356},
                    'msg': ''}

        def cancel_order(self, params):
            captured['cancel_order'] = params
            return {'code': 0, 'data': None, 'msg': 'Success'}

        def amend_order(self, params):
            captured['amend_order'] = params
            return {'code': 0,
                    'data': {'editId': '33308751557000002',
                             'originId': '33308751556999718'},
                    'msg': ''}

        def get_order(self, params):
            captured['get_order'] = params
            return {'code': 0, 'data': [{
                'id': '33308751556999718', 'instrument': 'BTC',
                'direction': 'long', 'posType': 'plan', 'orderPrice': 80000,
                'totalPiece': '1', 'orderStatus': 'unFinish',
                'quantityUnit': 1, 'positionModel': 0, 'leverage': 5,
            }], 'msg': ''}

        def get_order_history(self, params):
            return {'code': 0, 'data': {'rows': []}, 'msg': ''}

        def cancel_orders(self, params):
            captured.setdefault('batch_cancel_sizes', []).append(
                len(params.get('sourceIds', [])))
            return {'code': 0, 'msg': 'Success'}

        def get_balances(self, params):
            captured['get_balances'] = params
            return {'code': 0, 'data': {
                'availableUsdt': 10.0, 'alMargin': 1.0, 'alFreeze': 2.0,
                'availableMargin': 11.0, 'userId': 1}, 'msg': ''}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        # ---- open limit order (BUY long, GTC plan) ----
        c.place_order('BTCUSDT', 1, 80000.0, 'BUY', False, force='gtc')
        p = captured.get('place_order', {})
        check('place_order instrument base coin', p.get('instrument') == 'BTC',
              p.get('instrument'))
        check('place_order direction long', p.get('direction') == 'long',
              p.get('direction'))
        check('place_order positionType plan', p.get('positionType') == 'plan',
              p.get('positionType'))
        check('place_order quantity contracts',
              p.get('quantity') == '1.0' or p.get('quantity') == '1', p.get('quantity'))
        check('place_order quantityUnit contracts',
              p.get('quantityUnit') == 1, p.get('quantityUnit'))
        check('place_order cross positionModel',
              p.get('positionModel') == 1, p.get('positionModel'))
        check('place_order openPrice sent',
              p.get('openPrice') == '80000', p.get('openPrice'))

        # ---- open market order ----
        c.place_order('BTCUSDT', 1, 0, 'SELL', False, force='gtc',
                      orderType='market')
        p = captured.get('place_order', {})
        check('market positionType execute', p.get('positionType') == 'execute',
              p.get('positionType'))
        check('market no openPrice', 'openPrice' not in p, p)

        # ---- post-only force mapping ----
        c.place_order('BTCUSDT', 1, 80000.0, 'BUY', False, force='post_only')
        check('post_only positionType PostOnly',
              captured.get('place_order', {}).get('positionType') == 'PostOnly',
              captured.get('place_order', {}).get('positionType'))

        # ---- reduce (close) routes through the positions endpoint ----
        c.place_order('BTCUSDT', 2, 85000.0, 'SELL', True, force='gtc')
        cp = captured.get('close_position', {})
        check('close_position id = short... (SELL+reduce closes a LONG)',
              cp.get('id') == 1001, cp.get('id'))
        check('close_position closeNum contracts',
              cp.get('closeNum') == 2, cp.get('closeNum'))
        check('close_position plan + orderPrice',
              cp.get('positionType') == 'plan' and cp.get('orderPrice') == '85000',
              cp)

        # ---- cancel ----
        c.cancel_order('BTCUSDT', orderId='33308751556999718')
        check('cancel_order body id', captured.get('cancel_order', {}).get('id')
              == '33308751556999718', captured.get('cancel_order', {}))

        # ---- amend ----
        mod = c.modify_order('BTCUSDT', newPrice=80500.0, newSize=1,
                             orderId='33308751556999718')
        am = captured.get('amend_order', {})
        # docs: `id` is MANDATORY on PUT /v1/perpum/order
        check('amend_order sends mandatory id', am.get('id') == 33308751556999718,
              am.get('id'))
        check('amend_order body openPrice', am.get('openPrice') == '80500',
              am.get('openPrice'))
        check('amend_order direction recovered', am.get('direction') == 'long',
              am.get('direction'))
        check('amend_order quantity recovered', am.get('quantity') == '1.0'
              or am.get('quantity') == '1', am.get('quantity'))
        check('amend returns editId for loop swap',
              c._order_id(mod) == '33308751557000002', mod)

        # ---- get_order uses open query ----
        c.get_order('BTCUSDT', orderId='33308751556999718', delay=0)
        go = captured.get('get_order', {})
        check('get_order positionType execute (loose filter)',
              go.get('positionType') == 'execute', go)
        check('get_order sourceIds', go.get('sourceIds') == '33308751556999718',
              go.get('sourceIds'))

        # ---- batch cancel is capped at 20 ids per docs ----
        captured.pop('batch_cancel_sizes', None)
        c.cancel_orders('BTCUSDT', orderId=[str(i) for i in range(25)])
        sizes = captured.get('batch_cancel_sizes', [])
        check('batch cancel chunks <= 20', sizes and max(sizes) <= 20, sizes)

        # ---- balance pools: USDT cached, USDC via quote=usdc ----
        eq, av = c.get_balance('USDC')
        check('get_balance USDC uses quote param',
              captured.get('get_balances', {}).get('quote') == 'usdc',
              captured.get('get_balances'))
        check('get_balance USDC (equity, available)', (eq, av) == (13.0, 10.0),
              (eq, av))
        check('get_balance non-settlement token -> (0,0)',
              c.get_balance('BTC') == (0, 0))

        # ---- position normalize rebuilds the unified symbol ----
        # Position rows carry NO `quote` field; the currency is implied by
        # `instrument` (bare base = USDT, BASE_QUOTE = that quote).
        c.session_auth.get_positions = lambda p: {'code': 0, 'data': [
            {'id': 1, 'instrument': 'BTC', 'base': 'btc', 'direction': 'long',
             'currentPiece': 2, 'leverage': 5, 'positionModel': 1,
             'openPrice': 80000.0, 'profitUnreal': 12.5,
             'liquidationPrice': 70000.0, 'indexPrice': 80100.0,
             'updatedDate': 1}], 'msg': ''}
        rec = c.my_position_normalize()
        check('position symbol -> BTCUSDT (not bare BTC)',
              bool(rec) and rec[0]['symbol'] == 'BTCUSDT',
              rec[0]['symbol'] if rec else None)
        c.session_auth.get_positions = lambda p: {'code': 0, 'data': [
            {'id': 1, 'instrument': 'BTC_USDC', 'base': 'btc',
             'direction': 'short', 'currentPiece': 3, 'leverage': 10,
             'positionModel': 0, 'openPrice': 1800.0, 'profitUnreal': -2.0}],
            'msg': ''}
        rec = c.my_position_normalize()
        check('USDC position symbol -> BTCUSDC',
              bool(rec) and rec[0]['symbol'] == 'BTCUSDC',
              rec[0]['symbol'] if rec else None)
        check('position contracts = currentPiece',
              bool(rec) and rec[0]['contracts'] == 3.0,
              rec[0]['contracts'] if rec else None)

    finally:
        c.session_auth = real_auth

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all CoinW futures checks passed!")
    return 0


if __name__ == '__main__':
    sys.exit(main())