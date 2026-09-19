"""Live public-endpoint and stubbed authenticated test for CoinW Spot SDK.

Exercises every public required method against api.coinw.com's command API
(``/api/v1/public?command=...``) and asserts the unified output shapes, then
validates MD5 signing, order placement and cancel logic through a stubbed
session.

Run:  python tests/manual_coinw_spot_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.api.coinw.v1.spot import CoinWSpotApi
from nexrade.sdk.spot.coinw import CoinwSpotSdk

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    print(f"{'PASS' if cond else 'FAIL'}  {name}"
          f"{('  |  ' + str(detail)) if detail != '' else ''}")
    if not cond:
        failures.append(name)


def main():
    c = CoinwSpotSdk({'debug': True, 'is_show_error': True})

    # ---- symbol mapping ----
    check('reformat BTCUSDT -> BTC_USDT',
          c.reformat_symbol('BTCUSDT') == 'BTC_USDT')
    check('reformat ETHUSDC -> ETH_USDC',
          c.reformat_symbol('ETHUSDC') == 'ETH_USDC')
    check('reformat native BTC_USDT passthrough',
          c.reformat_symbol('BTC_USDT') == 'BTC_USDT')

    # ---- price / bid_ask ----
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', ask > 0, ask)
    check('get_price bid > 0', bid > 0, bid)
    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask snapshot', b > 0 and a > 0 and b < a, (b, a))

    # ---- orderbook ----
    ob = c.get_orderbook_normalize(SYMBOL, limit=5)
    check('orderbook_normalize capped', isinstance(ob, dict)
          and len(ob.get('bids', [])) <= 5 and len(ob.get('asks', [])) <= 5)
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
    check('market_trades_normalize list', isinstance(tr, list) and tr, len(tr))
    if tr:
        check('trade schema keys',
              set(tr[0].keys()) == {'price', 'quantity', 'timestamp',
                                    'is_buyer_maker'}, tr[0].keys())
        check('trade timestamps in ms and recent',
              all(t['timestamp'] > 10 ** 12 for t in tr), tr[0]['timestamp'])

    # ---- klines ----
    kl = c.get_kline_normalize(SYMBOL, '1m', limit=5)
    check('kline_normalize 5 rows', isinstance(kl, list) and len(kl) == 5, len(kl) if isinstance(kl, list) else kl)
    if isinstance(kl, list) and len(kl) >= 2:
        check('kline rows have 8 fields', all(len(r) == 8 for r in kl))
        check('kline ts in ms', all(r[0] > 10 ** 12 for r in kl), kl[0][0])
        check('kline sorted ascending',
              all(kl[i][0] <= kl[i + 1][0] for i in range(len(kl) - 1)))
        check('kline high >= low', all(r[2] >= r[3] for r in kl))

    for tf in ('1m', '5m', '15m', '1h', '4h', '1d', '1w'):
        r = c.get_kline_normalize(SYMBOL, tf, limit=3)
        check(f'kline interval {tf}', isinstance(r, list) and len(r) > 0)

    # unsupported intervals -> error_message (documented CoinW limitation)
    for tf in ('8h', '1M'):
        check(f'kline {tf} unsupported -> error_message',
              c.get_kline_normalize(SYMBOL, tf) == c.error_message)

    # ---- tickers ----
    tkn = c.get_ticker_normalize()
    check('ticker_normalize list > 300', isinstance(tkn, list) and len(tkn) > 300,
          len(tkn) if isinstance(tkn, list) else tkn)
    btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
    check('BTCUSDT in tickers', btc is not None)
    if btc:
        check('ticker lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
        check('ticker bid/ask present', btc['bidPrice'] > 0 and btc['askPrice'] > 0,
              (btc['bidPrice'], btc['askPrice']))
        check('ticker openPrice derived > 0', btc['openPrice'] > 0, btc['openPrice'])

    # ---- precision ----
    prec = c.get_precision('BTCUSDT')
    check('get_precision single symbol',
          isinstance(prec, dict) and 'BTCUSDT' in prec, list(prec))
    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('BTC pricePrecision is 2', e['pricePrecision'] == 2, e['pricePrecision'])
        check('BTC qtyPrecision is 4', e['qtyPrecision'] == 4, e['qtyPrecision'])
        check('BTC minQty in base units', e['mintradingQty'] > 0, e['mintradingQty'])
        check('BTC minStepQty matches qtyPrecision',
              abs(e['minStepQty'] - 10 ** -e['qtyPrecision']) < 1e-12, e['minStepQty'])

    check('get_precision native key BTC_USDT', 'BTCUSDT' in c.get_precision('BTC_USDT'))

    # ---- signing unit check (MD5 uppercase) ----
    api = CoinWSpotApi('test_key', 'test_secret')
    sig = api._sign({'symbol': 'BTC_USDT', 'api_key': 'test_key'})
    check('MD5 sign is uppercase hex of length 32',
          len(sig) == 32 and sig == sig.upper(), sig)
    # command is excluded from the signed string
    sig2 = api._sign({'command': 'returnBalances', 'api_key': 'test_key'})
    sig3 = api._sign({'api_key': 'test_key'})
    check('command excluded from signature', sig2 == sig3, (sig2, sig3))
    # key order must not matter
    a = api._sign({'symbol': 'BTC_USDT', 'api_key': 'k'})
    bb = api._sign({'api_key': 'k', 'symbol': 'BTC_USDT'})
    check('signature is key-order independent', a == bb)

    # ---- stubbed authenticated checks ----
    captured = {}

    class _StubAuth:
        def place_order(self, params):
            captured['place_order'] = params
            return {'code': '200', 'data': {'orderNumber': '4624603081039753080'},
                    'msg': 'SUCCESS', 'success': True, 'failed': False}

        def cancel_order(self, params):
            captured['cancel_order'] = params
            return {'code': '200', 'data': {'clientOrderId': params.get('orderNumber')},
                    'msg': 'SUCCESS', 'success': True, 'failed': False}

        def cancel_all_orders(self, params):
            captured['cancel_all'] = params
            return {'code': '200', 'data': None, 'msg': 'SUCCESS', 'success': True, 'failed': False}

        def get_open_orders(self, params):
            return {'code': '200', 'success': True, 'data': [
                {'orderNumber': '1', 'currencyPair': 'BTC_USDT', 'type': 'buy',
                 'prize': '80000', 'total': '0.001', 'status': '1'},
                {'orderNumber': '2', 'currencyPair': 'BTC_USDT', 'type': 'sell',
                 'prize': '85000', 'total': '0.001', 'status': '1'},
            ]}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        # limit BUY
        c.place_order('BTCUSDT', 0.001, 80000.0, 'BUY', client_oid='TESTBUY')
        p = captured.get('place_order', {})
        check('place_order symbol underscored', p.get('symbol') == 'BTC_USDT', p.get('symbol'))
        check('place_order type buy is "0"', p.get('type') == '0', p.get('type'))
        check('place_order isMarket false for limit', p.get('isMarket') == 'false', p.get('isMarket'))
        check('place_order amount in base', p.get('amount') == '0.001', p.get('amount'))
        check('place_order rate set', p.get('rate') == '80000', p.get('rate'))
        check('place_order out_trade_no', p.get('out_trade_no') == 'TESTBUY', p.get('out_trade_no'))

        # limit SELL
        c.place_order('BTCUSDT', 0.001, 85000.0, 'SELL', client_oid='TESTSELL')
        check('place_order type sell is "1"', captured['place_order'].get('type') == '1',
              captured['place_order'].get('type'))

        # market BUY (funds = size x price)
        c.place_order('BTCUSDT', 0.001, 80000.0, 'BUY', order_type='market', client_oid='TESTMKT')
        p = captured.get('place_order', {})
        check('market isMarket true', p.get('isMarket') == 'true', p.get('isMarket'))
        check('market uses funds (quote)', p.get('funds') == '80' and 'amount' not in p, p)

        # cancel by id
        c.cancel_order('BTCUSDT', orderId='4624603081039753080')
        check('cancel_order orderNumber', captured['cancel_order'].get('orderNumber') == '4624603081039753080',
              captured.get('cancel_order'))

        # cancel_orders with explicit id list
        c.cancel_orders('BTCUSDT', ['1', '2'])
        check('cancel_orders cancels each id', captured['cancel_order'].get('orderNumber') == '2',
              captured.get('cancel_order'))

        # cancel_orders with no ids -> cancelAllOrder for the symbol
        c.cancel_orders('BTCUSDT')
        check('cancel_orders empty -> cancelAllOrder',
              captured['cancel_all'].get('currencyPair') == 'BTC_USDT',
              captured.get('cancel_all'))

        # client oid shape: <=50 chars, [A-Za-z0-9_-]
        oid = c.create_client_oid('BTCUSDT')
        check('create_client_oid <= 50 chars', len(oid) <= 50, oid)
        check('create_client_oid charset', all(ch.isalnum() or ch in '_-' for ch in oid), oid)

    finally:
        c.session_auth = real_auth

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all CoinW spot checks passed!")
    return 0


if __name__ == '__main__':
    sys.exit(main())