"""Offline BTSE v2.3 account and execution contracts. No exchange I/O."""
from datetime import datetime
from unittest.mock import Mock, call

import pytest

from nexrade.sdk.future.btse import BtseFutureSdk


@pytest.fixture
def sdk(monkeypatch):
    client = BtseFutureSdk({'enable_cache': False, 'create_symbol_details': False,
                            'debug': True, 'error_waiting': 0, 'is_show_error': False})
    client.session_auth = Mock()
    client.get_price = Mock(return_value=101.5)
    monkeypatch.setattr('nexrade.sdk.future.btse.sleep', lambda _: None)
    return client


def order(status=2, **values):
    return {'symbol': 'BTC-PERP', 'orderID': 'abc', 'clOrderID': 'tag',
            'side': 'BUY', 'price': 100, 'status': status, 'avgFilledPrice': 0,
            'currentOrderSize': 3, 'remainingSize': 3, 'totalFilledSize': 0, **values}


def pending(**values):
    row = order(orderState='STATUS_ACTIVE', reduceOnly=False, **values)
    del row['status']
    return row


def test_wallet_scoped_cache_and_fresh_reads(sdk):
    sdk.api_key = 'offline-cache-owner'
    sdk.delays = {'get_account_wallet': 5}
    sdk.redis_cache = Mock(WALLET='wallet')
    cached = [{'wallet': 'CROSS@', 'availableBalance': 3}]
    sdk.redis_cache.get_data.return_value = {'value': cached, 'timestamp': datetime.now()}
    assert sdk.get_account_wallet() == cached
    sdk.session_auth.get_wallet_balance.assert_not_called()
    live = [{'wallet': 'CROSS@', 'availableBalance': 7}]
    sdk.session_auth.get_wallet_balance.return_value = live
    assert sdk.get_account_wallet(delay=0) == live
    sdk.session_auth.get_wallet_balance.assert_called_once_with({'wallet': 'CROSS@'})
    args = sdk.redis_cache.save_data.call_args.args
    assert args[1] == sdk._cache_key() and args[2].startswith(sdk._user_key())
    assert sdk.api_key not in args[2]


def test_position_leg_and_wallet_codes_without_mutating_rows(sdk):
    long = {'symbol': 'BTC-PERP', 'size': 3, 'side': 'BUY', 'entryPrice': 97,
            'markPrice': 98, 'currentLeverage': 1.1, 'marginType': 91,
            'orderValue': 5, 'unrealizedProfitLoss': -0.25, 'liquidationPrice': 33,
            'timestamp': 1752138591588, 'positionDirection': None}
    short = dict(long, positionDirection='SHORT', side='SELL', marginType=92,
                 isolatedLeverage=20, positionMode='HEDGE')
    sdk.session_auth.get_positions.return_value = [long, {}, dict(long, size=0),
                                                   dict(long, size='NaN'), short]
    a, b = sdk.my_position_normalize()
    assert a == {'symbol': 'BTCUSDT', 'side': 'long', 'positionSide': 'long',
                 'entryPrice': 97, 'markPrice': 98, 'leverage': 1.1,
                 'contracts': 3, 'marginMode': 'cross', 'notional': 5,
                 'liquidationPrice': 33, 'timestamp': 1752138591588,
                 'unrealizedPnl': -0.25}
    assert (b['positionSide'], b['side'], b['marginMode'], b['leverage']) == (
        'short', 'short', 'isolated', 20)
    assert long['symbol'] == short['symbol'] == 'BTC-PERP'
    sdk.session_auth.get_positions.return_value = {'error': 'unauthorized'}
    assert sdk.my_position_normalize(delay=0) == []


def test_fills_are_not_closed_positions(sdk):
    assert sdk.get_historical_position() == sdk.skip_message
    sdk.session_auth.get_trade_history.assert_not_called()
    fills = [{'tradeId': 'trade', 'orderId': 'abc', 'symbol': 'BTC-PERP', 'filledSize': 1}]
    sdk.session_auth.get_trade_history.return_value = fills
    assert sdk.get_trade_history('BTCUSDT', startTime=1000, endTime=5000, limit=10) == fills
    sdk.session_auth.get_trade_history.assert_called_once_with(
        {'symbol': 'BTC-PERP', 'startTime': 1000, 'endTime': 5000, 'count': 10})


def test_isolated_leverage_requires_position_id(sdk):
    assert sdk.set_leverage('BTCUSDT', 3, 'isolated') == sdk.skip_message
    sdk.session_auth.set_leverage.assert_not_called()
    result = {'symbol': 'BTC-PERP', 'status': 20, 'type': 93}
    sdk.session_auth.set_leverage.return_value = result
    assert sdk.set_leverage('BTCUSDT', 3, 'isolated', positionId='leg-1') == result
    sdk.session_auth.set_leverage.assert_called_once_with(
        {'symbol': 'BTC-PERP', 'leverage': 3, 'marginMode': 'ISOLATED',
         'positionMode': 'ISOLATED', 'positionId': 'leg-1'})


def test_leverage_needs_success_status_and_hedge_leg(sdk):
    result = {'symbol': 'BTC-PERP', 'status': 20, 'type': 93}
    sdk.session_auth.set_leverage.return_value = result
    assert sdk.set_leverage('BTCUSDT', 0) == result
    sdk.session_auth.set_leverage.assert_called_once_with(
        {'symbol': 'BTC-PERP', 'leverage': 0, 'positionMode': 'ONE_WAY', 'marginMode': 'CROSS'})
    sdk.is_hedge_mode = True
    assert sdk.set_leverage('BTCUSDT', 5) == sdk.skip_message
    assert sdk.session_auth.set_leverage.call_count == 1
    sdk.session_auth.set_leverage.return_value = dict(result, status=13)
    assert sdk.set_leverage('BTCUSDT', 5, positionId='BTC-PERP-USDT|LONG') == sdk.skip_message
    assert sdk.session_auth.set_leverage.call_args.args[0]['positionMode'] == 'HEDGE'


def test_limit_order_native_contract_size_and_client_id(sdk):
    sdk.session_auth.place_order.return_value = [order()]
    assert sdk.place_order('BTCUSDT', '3.0', 100, 'buy', False, clientOid='tag') == [order()]
    sdk.session_auth.place_order.assert_called_once_with({
        'symbol': 'BTC-PERP', 'side': 'BUY', 'size': 3, 'price': 100,
        'type': 'LIMIT', 'time_in_force': 'GTC', 'postOnly': True,
        'positionMode': 'ONE_WAY', 'reduceOnly': False, 'clOrderID': 'tag'})
    assert type(sdk.session_auth.place_order.call_args.args[0]['size']) is int


@pytest.mark.parametrize('values', [dict(symbol=''), dict(symbol=None), dict(size=0),
                                    dict(size=1.9), dict(size=True), dict(size='NaN'),
                                    dict(side='bid'), dict(price='inf'), dict(reduce='false'),
                                    dict(force='unknown'), dict(clientOid=' ')])
def test_invalid_orders_are_never_sent(sdk, values):
    params = dict(symbol='BTCUSDT', size=3, price=100, side='buy', reduce=False)
    assert sdk.place_order(**{**params, **values}) == sdk.skip_message
    sdk.session_auth.place_order.assert_not_called()


@pytest.mark.parametrize('code, expected', [(2, 'open'), (4, 'filled'), (5, 'partially_filled'),
                                            (6, 'canceled'), (7, 'refunded'), (15, 'rejected'),
                                            (65, 'open'), (123, 'open')])
def test_native_status_mapping_and_order_lookup(sdk, code, expected):
    row = order(code, avgFilledPrice=101.1)
    sdk.session_auth.get_order.return_value = row
    assert sdk.get_order('BTCUSDT', clientOid='tag') == row
    sdk.session_auth.get_order.assert_called_once_with({'clOrderID': 'tag'})
    assert sdk.order_normalize(row) == sdk.order_normalize([row]) == {
        'orderId': 'abc', 'avgPrice': '101.1', 'status': expected}


@pytest.mark.parametrize('response', [None, [], {}, {'status': 2}, order(16), order(17),
                                      order(999), order(2, symbol='ETH-PERP'),
                                      order(4, orderID='wrong'), {'error': 'timeout'}])
def test_bad_order_queries_are_not_success(sdk, response):
    sdk.session_auth.get_order.return_value = response
    assert sdk.get_order('BTCUSDT', orderId='abc') in (sdk.skip_message, sdk.error_message)
    sdk.session_auth.get_order.assert_called_once_with({'orderID': 'abc'})


@pytest.mark.parametrize('price,size,fields', [(102, None, {'type': 'PRICE', 'value': 102}),
                                               (None, 2, {'type': 'SIZE', 'value': 2}),
                                               (102, 2, {'type': 'ALL', 'orderPrice': 102,
                                                         'orderSize': 2})])
def test_native_amend(sdk, price, size, fields):
    sdk.session_auth.amend_order.return_value = [order(123)]
    assert sdk.modify_order('BTCUSDT', price, size, orderId='abc') == [order(123)]
    sdk.session_auth.amend_order.assert_called_once_with(
        {'orderID': 'abc', 'symbol': 'BTC-PERP', **fields})


def test_no_implicit_cancel_all_or_identifier_fallback(sdk):
    for invalid in (None, '', ' ', False):
        assert sdk.cancel_order('BTCUSDT', orderId=invalid) == sdk.skip_message
        assert sdk.cancel_order(invalid, orderId='abc') == sdk.skip_message
        assert sdk.cancel_orders(invalid) == sdk.skip_message
        assert sdk.modify_order('BTCUSDT', 2, orderId=invalid) == sdk.skip_message
        assert sdk.get_order('BTCUSDT', orderId=invalid) == sdk.skip_message
    assert sdk.session_auth.mock_calls == []


def test_client_id_cancellation_does_not_cancel_multiple_orders(sdk):
    sdk.session_auth.get_open_orders.return_value = [pending(), pending(orderID='other')]
    assert sdk.cancel_order('BTCUSDT', clientOid='tag') == sdk.skip_message
    sdk.session_auth.cancel_order.assert_not_called()
    sdk.session_auth.get_open_orders.return_value = [pending()]
    sdk.session_auth.cancel_order.return_value = [order(6)]
    assert sdk.cancel_order('BTCUSDT', clientOid='tag') == [order(6)]
    sdk.session_auth.cancel_order.assert_called_once_with({'symbol': 'BTC-PERP', 'orderID': 'abc'})


@pytest.mark.parametrize('bad', [order(17), order(4), pending(symbol='BTCUSDT'),
                                  pending(symbol=''), pending(orderID=None)])
def test_unknown_pending_snapshot_cannot_drive_global_cancel(sdk, bad):
    sdk.session_auth.get_open_orders.return_value = [pending(), bad]
    assert sdk.cancel_all_orders() in (sdk.error_message, sdk.skip_message)
    sdk.session_auth.cancel_order.assert_not_called()


def test_error_taxonomy_separates_balance_failure_from_unknown_outcome(sdk):
    sdk.session_auth.place_order.side_effect = [[order(8)], [order(17)]]
    assert sdk.place_order('BTCUSDT', 3, 100, 'buy', False) == sdk.skip_message
    assert sdk.last_error_class == sdk.EXCHANGE_INFO['exceptions']['INSUFFICIENT_BALANCE'][0]
    assert sdk.place_order('BTCUSDT', 3, 100, 'buy', False) == sdk.error_message
    assert sdk.last_error_class == ''


def test_cancel_symbols_once_and_do_not_hide_partial_errors(sdk):
    sdk.session_auth.get_open_orders.return_value = [pending(), pending(orderID='b'),
                                                    pending(symbol='ETH-PERP', orderID='c')]
    sdk.session_auth.cancel_order.side_effect = [[order(6)], [order(6, symbol='ETH-PERP'), order(17)]]
    assert sdk.cancel_all_orders() in (sdk.error_message, sdk.skip_message)
    sdk.session_auth.get_open_orders.assert_called_once_with({})
    assert sdk.session_auth.cancel_order.call_args_list == [call({'symbol': 'BTC-PERP'}),
                                                           call({'symbol': 'ETH-PERP'})]


def test_cancel_side_filters_native_symbol_reduce_price_and_ids(sdk):
    rows = [pending(), pending(side='SELL', orderID='b'), pending(price=99, orderID='c'),
            pending(symbol='ETH-PERP', orderID='d'), pending(orderID='e'),
            dict(pending(orderID='f'), reduceOnly=True)]
    sdk.session_auth.cancel_order.return_value = [order(6)]
    sdk.cancel_side_orders('BTCUSDT', side='buy', skip_price=99,
                           orders_id=['abc', 'b', 'c', 'd', 'f'], all_order=rows)
    sdk.session_auth.cancel_order.assert_called_once_with({'symbol': 'BTC-PERP', 'orderID': 'abc'})


def test_loop_cancel_checks_terminal_order(sdk):
    sdk.session_auth.get_order.return_value = order(4)
    assert sdk.loop_cancel('BTCUSDT', 'abc') == order(4)
    sdk.session_auth.cancel_order.assert_not_called()


@pytest.mark.parametrize('response', [TimeoutError(), [], {'error': 'transport'}, [order(17)],
                                      [order(15)], [order(8)], [order(6)], [order(999)],
                                      [order(orderID='')], [order(2), order(17)]])
def test_ambiguous_or_rejected_submit_never_replays(sdk, response):
    sdk.session_auth.place_order.side_effect = [response]
    assert sdk.open_position_fill('BTCUSDT', 3, 1, True) in (sdk.skip_message, sdk.error_message)
    assert sdk.session_auth.place_order.call_count == 1
    sdk.session_auth.get_order.assert_not_called()


@pytest.mark.parametrize('close, long, side', [(False, True, 'BUY'), (False, False, 'SELL'),
                                              (True, True, 'SELL'), (True, False, 'BUY')])
def test_hedge_market_leg_never_reopens(sdk, close, long, side):
    sdk.is_hedge_mode = True
    result = order(4, remainingSize=0, totalFilledSize=3, avgFilledPrice=100, side=side)
    sdk.session_auth.place_order.return_value = [result]
    run = sdk.close_position_fill if close else sdk.open_position_fill
    assert run('BTCUSDT', 3, 1, is_long=long) == result
    params = sdk.session_auth.place_order.call_args.args[0]
    assert (params['side'], params['reduceOnly'], params['positionMode']) == (side, close, 'HEDGE')
    assert params['type'] == 'MARKET' and 'price' not in params and not params.get('postOnly')
    assert params['clOrderID']
    sdk.session_auth.get_order.assert_not_called()


def test_passive_close_uses_ask_and_reduces_only(sdk):
    sdk.session_auth.place_order.return_value = [order(side='SELL')]
    sdk.session_auth.get_order.return_value = order(side='SELL')
    sdk.close_position_limit('BTCUSDT', 3, 1, 102, is_long=True)
    params = sdk.session_auth.place_order.call_args.args[0]
    assert (params['side'], params['reduceOnly'], params['price']) == ('SELL', True, 102)
    sdk.get_price.assert_called_once_with('BTCUSDT', is_ask=True, delay=0)


def test_partial_fill_chases_price_only_then_canceled(sdk):
    sdk.session_auth.place_order.return_value = [order()]
    partial = order(5, totalFilledSize=1, remainingSize=2)
    terminal = dict(partial, status=6)
    # A stale query immediately after the amendment cannot trigger a duplicate.
    sdk.session_auth.get_order.side_effect = [partial, partial, terminal]
    sdk.session_auth.amend_order.return_value = [order(123)]
    assert sdk.open_position_fill('BTCUSDT', 3, 1, True, is_market=False) == terminal
    sdk.session_auth.amend_order.assert_called_once_with(
        {'symbol': 'BTC-PERP', 'orderID': 'abc', 'type': 'PRICE', 'value': 101.5})
    assert sdk.session_auth.place_order.call_count == 1


def test_ambiguous_lookup_after_submit_stops_and_stop_flag_blocks_submission(sdk):
    sdk.session_auth.place_order.return_value = [order()]
    sdk.session_auth.get_order.return_value = order(17)
    assert sdk.open_position_fill('BTCUSDT', 3, 1, True) in (sdk.skip_message, sdk.error_message)
    sdk.stop_trade()
    assert sdk.open_position_limit('BTCUSDT', 3, 1, None, True) == sdk.skip_message
    assert sdk.session_auth.place_order.call_count == 1
