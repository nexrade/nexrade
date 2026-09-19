"""Live public-endpoint verification for the GateDEX futures SDK.

Needs no credentials — exercises every public required method against
api.gateperpdex.io and asserts the unified output shapes the rest of the repo relies
on, then drives place_order / modify_order / the cancel helpers and the API
client's path-vs-query-vs-body dispatch through stubbed transports, so the
wire format is checked without ever touching an account.

Run:  python tests/manual_gateperpdex_future_public.py
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nexrade.sdk.future.gateperpdex import GateperpdexFutureSdk  # noqa: E402
from nexrade.api.gateperpdex import GateperpdexFutureApi  # noqa: E402
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS  # noqa: E402

SYMBOL = 'BTCUSDT'
failures = []


def check(name, cond, detail=''):
    print(f"{'PASS' if cond else 'FAIL'}  {name}"
          f"{('  |  ' + str(detail)) if detail != '' else ''}")
    if not cond:
        failures.append(name)


def main():
    c = GateperpdexFutureSdk({'debug': True, 'is_show_error': True})

    # ---- price -------------------------------------------------------
    ask = c.get_price(SYMBOL, True)
    bid = c.get_price(SYMBOL, False)
    check('get_price ask > 0', isinstance(ask, float) and ask > 0, ask)
    check('get_price bid > 0', isinstance(bid, float) and bid > 0, bid)
    # NOTE: do NOT assert bid < ask across these two calls — they are two
    # independent round-trips taken at different instants, so a fast market
    # can legitimately return a bid from call 2 above the ask from call 1.
    # The crossed/locked-book guard is a per-response invariant and is
    # checked below against the single get_bid_ask snapshot.
    b, a = c.get_bid_ask(SYMBOL)
    check('get_bid_ask single snapshot not crossed',
          b > 0 and a > 0 and b < a, (b, a))
    check('get_price agrees with get_bid_ask snapshot',
          abs(ask - a) / a < 0.01 and abs(bid - b) / b < 0.01,
          (bid, b, ask, a))

    # ---- orderbook ---------------------------------------------------
    ob_raw = c.get_orderbook(SYMBOL, 20)
    check('get_orderbook raw has bids/asks',
          isinstance(ob_raw, dict) and 'bids' in ob_raw and 'asks' in ob_raw)
    ob = c.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook_normalize 5 levels each',
          isinstance(ob, dict) and len(ob.get('bids', [])) == 5
          and len(ob.get('asks', [])) == 5)
    check('bids descending',
          all(ob['bids'][i][0] >= ob['bids'][i + 1][0] for i in range(4)))
    check('asks ascending',
          all(ob['asks'][i][0] <= ob['asks'][i + 1][0] for i in range(4)))
    check('levels are float pairs',
          all(isinstance(x, float) for l in ob['bids'] + ob['asks'] for x in l))
    # Separate round-trips from the get_bid_ask snapshot, so compare with a
    # tolerance rather than for equality.
    check('orderbook agrees with get_price snapshot',
          abs(ob['asks'][0][0] - a) / a < 0.005
          or abs(ob['bids'][0][0] - b) / b < 0.005,
          (ob['bids'][0], ob['asks'][0], b, a))

    # ---- trades ------------------------------------------------------
    tr = c.get_market_trades(SYMBOL, 10)
    check('get_market_trades non-empty list',
          isinstance(tr, list) and len(tr) > 0)
    trn = c.get_market_trades_normalize(SYMBOL, 10)
    check('trades_normalize non-empty list',
          isinstance(trn, list) and len(trn) > 0)
    if trn:
        t0 = trn[0]
        check('trade keys exact',
              set(t0) == {'price', 'quantity', 'timestamp', 'is_buyer_maker'}, t0)
        # create_time_ms is really fractional SECONDS on this venue.
        check('trade timestamp promoted to ms',
              t0['timestamp'] > 10 ** 12, t0['timestamp'])
        check('trade price/qty > 0', t0['price'] > 0 and t0['quantity'] > 0, t0)
        check('is_buyer_maker is bool', isinstance(t0['is_buyer_maker'], bool))
        check('both maker sides seen in 50 trades',
              {t['is_buyer_maker'] for t in c.get_market_trades_normalize(SYMBOL, 50)}
              == {True, False})

    # ---- klines ------------------------------------------------------
    kl = c.get_kline_normalize(SYMBOL, '1m', limit=5)
    check('kline_normalize non-empty list',
          isinstance(kl, list) and len(kl) > 0)
    if isinstance(kl, list) and len(kl) >= 2:
        check('kline rows have 8 fields', all(len(r) == 8 for r in kl))
        check('kline ts in ms', all(r[0] > 10 ** 12 for r in kl), kl[0][0])
        check('kline sorted ascending',
              all(kl[i][0] <= kl[i + 1][0] for i in range(len(kl) - 1)))
        check('kline high >= low', all(r[2] >= r[3] for r in kl))
        check('kline ohlcv are floats',
              all(isinstance(r[i], float) for r in kl for i in (1, 2, 3, 4, 5, 6)))
        # `sum` is quote volume. Assert on a CLOSED candle: kl[-1] is still
        # forming and legitimately reports sum "0" just after a minute
        # rollover, which made an assertion on kl[-1] flake.
        check('kline quote_volume > 0 (closed candle)', kl[-2][6] > 0, kl[-2])
        check('kline quote_volume never negative', all(r[6] >= 0 for r in kl))
        gaps = {kl[i + 1][0] - kl[i][0] for i in range(len(kl) - 1)}
        check('kline 1m spacing == 60000ms', gaps <= {60000}, gaps)

    for tf in ('3m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h',
               '12h', '1d', '1w', '1M'):
        r = c.get_kline_normalize(SYMBOL, tf, limit=3)
        check(f'kline interval {tf}', isinstance(r, list) and len(r) > 0)
    check('kline unsupported timeframe -> error_message',
          c.get_kline_normalize(SYMBOL, '99m', limit=3) == c.error_message)
    check('get_klines raw list',
          isinstance(c.get_klines(SYMBOL, '1m', None, None, 3), list))

    # ---- tickers -----------------------------------------------------
    tk = c.get_tickers()
    check('get_tickers > 100 contracts',
          isinstance(tk, list) and len(tk) > 100,
          len(tk) if isinstance(tk, list) else tk)
    tkn = c.get_ticker_normalize()
    check('ticker_normalize > 100 records',
          isinstance(tkn, list) and len(tkn) > 100)
    if tkn:
        check('ticker unified keys exact',
              set(tkn[0]) == set(_UNIFIED_TICKER_KEYS), sorted(tkn[0]))
        btc = next((t for t in tkn if t['symbol'] == 'BTCUSDT'), None)
        check('BTCUSDT in normalized tickers', btc is not None)
        if btc:
            check('ticker symbol separator-free', '_' not in btc['symbol'])
            check('ticker lastPrice > 0', btc['lastPrice'] > 0, btc['lastPrice'])
            check('ticker bid/ask > 0',
                  btc['bidPrice'] > 0 and btc['askPrice'] > 0,
                  (btc['bidPrice'], btc['askPrice']))
            check('ticker bid <= ask', btc['bidPrice'] <= btc['askPrice'])
            check('ticker quoteVolume > 0', btc['quoteVolume'] > 0)
            check('ticker openPrice derived', btc['openPrice'] > 0, btc['openPrice'])
            check('ticker last within 2% of book ask',
                  abs(btc['lastPrice'] - ask) / ask < 0.02, (btc['lastPrice'], ask))
            check('ticker high >= low', btc['highPrice'] >= btc['lowPrice'])

    # ---- contracts / precision ---------------------------------------
    sd = c.get_symbol_details()
    check('get_symbol_details > 100 contracts',
          isinstance(sd, list) and len(sd) > 100)
    prec = c.get_precision()
    check('get_precision full map > 100',
          isinstance(prec, dict) and len(prec) > 100)
    check('precision keys unified (no separators)',
          all('_' not in k and '-' not in k for k in prec))
    check('BTCUSDT in precision map', 'BTCUSDT' in prec)
    trading = [x for x in sd
               if str(x.get('status', '')).lower() == 'trading'
               and not x.get('in_delisting')]
    check('precision == trading non-delisting contracts',
          len(prec) == len(trading), f'{len(prec)} vs {len(trading)} trading')

    for form in ('BTCUSDT', 'BTC_USDT', 'btc_usdt', 'btcusdt'):
        one = c.get_precision(form)
        check(f'get_precision("{form}") narrows to BTCUSDT',
              isinstance(one, dict) and list(one) == ['BTCUSDT'], list(one))
    check('get_precision unknown -> {}', c.get_precision('NOTAREALPAIR') == {})

    if 'BTCUSDT' in prec:
        e = prec['BTCUSDT']
        check('pricePrecision is int', isinstance(e['pricePrecision'], int))
        check('qtyPrecision is int', isinstance(e['qtyPrecision'], int))
        # Live BTC_USDT: order_price_round "0.1", quanto_multiplier "0.0001",
        # leverage_min "1", leverage_max "200", order_size_min 1.
        check('BTC pricePrecision == 1', e['pricePrecision'] == 1, e['pricePrecision'])
        check('BTC qtyPrecision == 4', e['qtyPrecision'] == 4, e['qtyPrecision'])
        check('BTC sizeMultiplier == 0.0001',
              abs(e['sizeMultiplier'] - 0.0001) < 1e-15, e['sizeMultiplier'])
        check('BTC minStepPrice == 0.1',
              abs(e['minStepPrice'] - 0.1) < 1e-15, e['minStepPrice'])
        check('BTC minLever == 1', e['minLever'] == 1, e['minLever'])
        check('BTC maxLever == 200', e['maxLever'] == 200, e['maxLever'])
        check('BTC orderSizeMin == 1', e['orderSizeMin'] == 1, e['orderSizeMin'])
        check('BTC mintradingQty == 1 contract in BTC',
              abs(e['mintradingQty'] - 0.0001) < 1e-15, e['mintradingQty'])
        check('BTC mintradeUSDT plausible (~$8 for 1e-4 BTC)',
              1 < e['mintradeUSDT'] < 100, e['mintradeUSDT'])
        check('BTC maxtradingQty > mintradingQty',
              e['maxtradingQty'] > e['mintradingQty'])
        check('BTC nativeSymbol == BTC_USDT', e['nativeSymbol'] == 'BTC_USDT')
        check('BTC enableDecimal is False', e['enableDecimal'] is False)

    priced = [k for k, v in prec.items() if v['mintradeUSDT'] > 0]
    check('most contracts priced off the ticker feed',
          len(priced) > len(prec) * 0.9, f'{len(priced)}/{len(prec)}')
    check('all entries have positive sizeMultiplier',
          all(v['sizeMultiplier'] > 0 for v in prec.values()))
    check('all entries have maxLever >= minLever',
          all(v['maxLever'] >= v['minLever'] for v in prec.values()))

    # ---- funding -----------------------------------------------------
    fr = c.get_funding_rate(SYMBOL)
    check('get_funding_rate has rate', isinstance(fr, dict) and 'r' in fr)
    frn = c.get_funding_rate_normalize(SYMBOL)
    check('funding_rate_normalize shape',
          isinstance(frn, dict) and 'funding_rate' in frn and frn['mark_price'] > 0,
          frn)

    # ---- error paths -------------------------------------------------
    check('get_price unknown symbol -> 0', c.get_price('NOTAREALPAIR') == 0)
    check('orderbook_normalize unknown -> error_message',
          c.get_orderbook_normalize('NOTAREALPAIR') == c.error_message)
    check('ticker_normalize unknown symbol absent',
          all(t['symbol'] != 'NOTAREALPAIR' for t in c.get_ticker_normalize()))

    # ---- place_order wire format (stubbed transport, no order sent) --
    # The size/close semantics are the riskiest part of this SDK: GateDEX reads
    # size 0 as "close the position", so a wrongly-truncated fractional size
    # would flatten an account.
    captured = {}

    class _StubAuth:
        def create_order(self, params):
            captured['params'] = params
            return {'id': 123, 'status': 'open'}

        def get_order(self, params):
            captured['get_order_params'] = params
            return {'id': 123, 'status': 'open',
                    'size': captured.get('live_size', '5')}

        def amend_order(self, params):
            captured['amend'] = params
            return {'id': 123, 'status': 'open'}

    real_auth = c.session_auth
    c.session_auth = _StubAuth()
    try:
        c.place_order(SYMBOL, 5, 81000, 'buy', False, 'post_only', 'limit',
                      clientOid='t-test1')
        p = captured['params']
        check('order contract is native', p.get('contract') == 'BTC_USDT')
        check('order size is signed string', p.get('size') == '5', p.get('size'))
        check('price is string', p.get('price') == '81000', p.get('price'))
        check('post_only -> poc', p.get('tif') == 'poc', p.get('tif'))
        check('reduce_only False serialised', p.get('reduce_only') is False)
        check('clientOid -> text', p.get('text') == 't-test1', p.get('text'))
        check('open order carries no close/auto_size',
              'close' not in p and 'auto_size' not in p, sorted(p))

        c.place_order(SYMBOL, 5, 81000, 'sell', False)
        check('sell -> negative size', captured['params'].get('size') == '-5')
        c.place_order(SYMBOL, 5, 81000, 'Buy', False)
        check('capitalised Buy -> positive size',
              captured['params'].get('size') == '5')

        c.place_order(SYMBOL, 0, 0, 'sell', True)
        p = captured['params']
        check('one-way close: size 0 + close=true',
              p.get('size') == '0' and p.get('close') is True
              and p.get('reduce_only') is True, p)
        check('one-way close omits auto_size', 'auto_size' not in p)

        c.is_hedge_mode = True
        c.place_order(SYMBOL, 0, 0, 'sell', True)
        p = captured['params']
        check('hedge close sell -> auto_size close_long',
              p.get('auto_size') == 'close_long' and 'close' not in p, p)
        c.place_order(SYMBOL, 0, 0, 'buy', True)
        check('hedge close buy -> auto_size close_short',
              captured['params'].get('auto_size') == 'close_short')
        c.is_hedge_mode = False

        c.place_order(SYMBOL, 5, 0, 'buy', False, 'gtc', 'market')
        p = captured['params']
        check('market -> price "0" + tif ioc',
              p.get('price') == '0' and p.get('tif') == 'ioc', p)
        c.place_order(SYMBOL, 5, 81000, 'buy', False, 'fok')
        check('fok tif passthrough', captured['params'].get('tif') == 'fok')
        c.place_order(SYMBOL, 5, 81000, 'buy', False, 'nonsense')
        check('unknown tif -> gtc', captured['params'].get('tif') == 'gtc')

        check('fractional open on whole-contract symbol -> skip',
              c.place_order(SYMBOL, 0.5, 81000, 'buy', False) == c.skip_message)
        check('fractional REDUCE refused (not a mistaken full close)',
              c.place_order(SYMBOL, 0.5, 81000, 'sell', True) == c.skip_message)
        check('zero size without reduce -> skip',
              c.place_order(SYMBOL, 0, 81000, 'buy', False) == c.skip_message)
        check('garbage size -> skip',
              c.place_order(SYMBOL, 'abc', 81000, 'buy', False) == c.skip_message)

        dec = [k for k, v in prec.items() if v['enableDecimal']]
        check('some contracts are decimal-enabled', len(dec) > 0, dec[:5])
        if dec:
            d = dec[0]
            c.place_order(d, 0.5, 1, 'buy', False)
            check(f'{d} (enable_decimal) accepts 0.5 contracts',
                  captured['params'].get('size') == '0.5',
                  captured['params'].get('size'))
            c.place_order(d, 0.5, 1, 'sell', True)
            check(f'{d} fractional reduce keeps the fraction',
                  captured['params'].get('size') == '-0.5'
                  and captured['params'].get('close') is None,
                  captured['params'].get('size'))

        # ---- modify_order (native amend) ----
        c.modify_order(SYMBOL, 81234, 5, 123)
        a = captured['amend']
        check('amend keeps long sign', a.get('size') == '5', a.get('size'))
        check('amend price is string', a.get('price') == '81234')
        check('amend hands order_id to the client',
              a.get('order_id') == '123', sorted(a))
        check('amend body carries size+price',
              {'size', 'price'} <= set(a), sorted(a))
        check('amend read the live order to recover its side',
              captured.get('get_order_params') == {'order_id': '123'},
              captured.get('get_order_params'))

        captured['live_size'] = '-5'   # a short order
        c.modify_order(SYMBOL, 81234, 5, 123)
        check('amend preserves SHORT sign (side may not change)',
              captured['amend'].get('size') == '-5', captured['amend'].get('size'))
        captured['live_size'] = '5'
        check('amend fractional on whole-contract symbol -> skip',
              c.modify_order(SYMBOL, 81234, 0.5, 123) == c.skip_message)
        c.modify_order(SYMBOL, 81234, 5, 123, newClientOid='t-amend1')
        check('amend_text forwarded',
              captured['amend'].get('amend_text') == 't-amend1')

        # ---- cancel helpers ----
        captured.clear()

        class _CancelStub(_StubAuth):
            def cancel_batch_orders(self, ids):
                captured['batch'] = ids
                return [{'id': i, 'status': 'finished'} for i in ids]

            def cancel_all_orders(self, params):
                captured['cancel_all'] = params
                return [{'id': '9', 'status': 'finished'}]

            def cancel_order(self, params):
                captured['cancel_one'] = params
                return {'id': params['order_id'], 'status': 'finished',
                        'finish_as': 'cancelled'}

        c.session_auth = _CancelStub()
        c.cancel_orders(SYMBOL)
        check('cancel_orders() with no ids scopes by native contract',
              captured.get('cancel_all') == {'contract': 'BTC_USDT'})
        c.cancel_orders(SYMBOL, [1, 2, 3])
        check('cancel_orders(ids) uses batch route',
              captured.get('batch') == ['1', '2', '3'], captured.get('batch'))
        c.cancel_orders(SYMBOL, None, ['abc', 't-def'])
        check('clientOids normalised to t- without doubling',
              captured.get('batch') == ['t-abc', 't-def'], captured.get('batch'))
        c.cancel_orders(SYMBOL, 42)
        check('scalar orderId accepted', captured.get('batch') == ['42'])
        c.cancel_all_orders()
        check('cancel_all_orders() sends no contract filter',
              captured.get('cancel_all') == {})
        c.cancel_all_orders(SYMBOL)
        check('cancel_all_orders(contract) scopes it',
              captured.get('cancel_all') == {'contract': 'BTC_USDT'})
        c.cancel_order(SYMBOL, 555)
        check('cancel_order by id', captured.get('cancel_one') == {'order_id': '555'})
        c.cancel_order(SYMBOL, clientOid='t-mine')
        check('cancel_order by clientOid',
              captured.get('cancel_one') == {'order_id': 't-mine'})
    finally:
        c.session_auth = real_auth

    # ---- API client routing: path vs query vs body -------------------
    calls = []

    def _capture_sign(self, method, path, params=None, params_in='body'):
        calls.append(('signed', method, path, params, params_in))
        return {'ok': True}

    def _capture_public(self, method, path, params=None):
        calls.append(('public', method, path, params))
        return []

    real_sign, real_pub = GateperpdexFutureApi.sign_request, GateperpdexFutureApi.public_request
    client = GateperpdexFutureApi('k', 's')
    GateperpdexFutureApi.sign_request = _capture_sign
    GateperpdexFutureApi.public_request = _capture_public
    try:
        client.get_contract({'contract': 'BTC_USDT'})
        check('single contract id goes to the PATH',
              calls[-1][2].endswith('/contracts/BTC_USDT') and not calls[-1][3],
              calls[-1])
        client.get_order_book({'contract': 'BTC_USDT', 'limit': 20})
        check('orderbook stays public with query params',
              calls[-1][0] == 'public'
              and calls[-1][3] == {'contract': 'BTC_USDT', 'limit': 20})
        client.update_position_leverage({'contract': 'BTC_USDT', 'leverage': '10'})
        kind, m, p, prm, pin = calls[-1]
        check('leverage: contract in PATH',
              p.endswith('/positions/BTC_USDT/leverage'), p)
        check('leverage: params as QUERY with empty body',
              m == 'POST' and pin == 'query' and prm == {'leverage': '10'},
              (m, pin, prm))
        client.create_order({'contract': 'BTC_USDT', 'size': '1'})
        kind, m, p, prm, pin = calls[-1]
        check('create_order: JSON BODY, no query',
              m == 'POST' and pin == 'body' and p.endswith('/orders'), (m, pin, p))
        client.amend_order({'order_id': '123', 'size': '2', 'price': '9'})
        kind, m, p, prm, pin = calls[-1]
        check('amend: PUT with id in PATH, id absent from BODY',
              m == 'PUT' and p.endswith('/orders/123')
              and prm == {'size': '2', 'price': '9'}, (m, p, prm))
        client.cancel_order({'order_id': 't-my-oid'})
        check('cancel: DELETE with text id in PATH',
              calls[-1][1] == 'DELETE' and calls[-1][2].endswith('/orders/t-my-oid'))
        client.set_position_mode({'dual_mode': True})
        check('dual_mode: bool query param',
              calls[-1][3] == {'dual_mode': True} and calls[-1][4] == 'query')
        client.create_batch_orders([{'contract': 'BTC_USDT'}])
        check('batch: array body passed through intact',
              calls[-1][3] == [{'contract': 'BTC_USDT'}], calls[-1])

        qs = GateperpdexFutureApi._query_string(
            {'contract': 'BTC_USDT', 'exclude_reduce_only': True, 'side': 'bid',
             'text': None})
        check('query renders bool as lowercase true',
              qs == 'contract=BTC_USDT&exclude_reduce_only=true&side=bid', qs)
        check('query drops None values', 'text' not in qs, qs)
        check('query preserves insertion order',
              qs.index('exclude_reduce_only') < qs.index('side=bid'), qs)
        check('empty payload serialises to ""',
              GateperpdexFutureApi._body_string(None) == ''
              and GateperpdexFutureApi._body_string([]) == ''
              and GateperpdexFutureApi._body_string({}) == '')
        check('empty-body hash is the documented SHA-512 of ""',
              hashlib_sha512_empty() == GateperpdexFutureApi.EMPTY_BODY_HASH)
    finally:
        GateperpdexFutureApi.sign_request, GateperpdexFutureApi.public_request = real_sign, real_pub

    # ---- cache -------------------------------------------------------
    p1 = c.get_price(SYMBOL, True, delay=5)
    p2 = c.get_price(SYMBOL, True, delay=5)
    check('get_price cache hit is identical', p1 == p2, (p1, p2))
    ob1 = c.get_orderbook_normalize(SYMBOL, 5)
    check('orderbook_normalize still valid after caching',
          isinstance(ob1, dict) and len(ob1['bids']) == 5)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all GateDEX public checks passed")
    return 0


def hashlib_sha512_empty():
    import hashlib
    return hashlib.sha512(b'').hexdigest()


if __name__ == '__main__':
    sys.exit(main())
