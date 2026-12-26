"""Offline regression tests for spot venues with symbol-wide cancellation."""

from unittest.mock import Mock, call

import pytest

from nexrade.sdk.spot.bitunix import BitunixSpotSdk
from nexrade.sdk.spot.coinbase import CoinbaseSpotSdk
from nexrade.sdk.spot.kucoin import KuCoinSpotSdk
from nexrade.sdk.spot.lbank import LBankSpotSdk
from nexrade.sdk.spot.mexc import MexcSpotSdk
from nexrade.sdk.spot.probit import ProbitSpotSdk
from nexrade.sdk.spot.upbit import UpbitSpotSdk


ORDER_ONLY = (KuCoinSpotSdk, ProbitSpotSdk, CoinbaseSpotSdk, BitunixSpotSdk, UpbitSpotSdk)
CLIENT_IDS = (MexcSpotSdk, LBankSpotSdk)
ALL = ORDER_ONLY + CLIENT_IDS
SYMBOL = 'BTCUSDT'


def mock_sdk(cls):
    # Bypass even credential/session construction. Only the wire layer is mocked.
    sdk = cls.__new__(cls)
    sdk.session_auth = Mock()
    sdk.get_open_orders = Mock(return_value=[{'orderId': 'unrelated'}])
    sdk.error_message = {'msg': 'failed'}
    sdk.skip_message = {'msg': 'skip'}
    sdk.is_show_error = False
    sdk.handle_error = Mock(return_value=sdk.error_message)
    return sdk


@pytest.mark.parametrize('cls', ALL)
@pytest.mark.parametrize('bad', [False, 0, '', ' abc', {}, [None], [False], [0], [-1], [2.1],
                                 [[]], [{}], ['ok', ''], ['ok', '  ']])
def test_invalid_targets_never_become_cancel_all_or_partial_cancel(cls, bad):
    sdk = mock_sdk(cls)
    for args in ({'order_ids': bad}, {'client_oids': bad},
                 {'order_ids': ['valid'], 'client_oids': bad}):
        assert sdk.cancel_orders(SYMBOL, **args) in (sdk.error_message, sdk.skip_message)
    assert not sdk.session_auth.mock_calls
    sdk.get_open_orders.assert_not_called()


@pytest.mark.parametrize('cls', ALL)
def test_no_symbol_no_cancellation(cls):
    sdk = mock_sdk(cls)
    assert sdk.cancel_orders(' ') == sdk.error_message
    assert not sdk.session_auth.mock_calls
    sdk.get_open_orders.assert_not_called()


@pytest.mark.parametrize('cls', [KuCoinSpotSdk, CoinbaseSpotSdk])
@pytest.mark.parametrize('bad', ['.', '..', '../orders', '%2e', '?all', '#id', '/', '\\'])
def test_invalid_path_id_rejected_before_first_cancel(cls, bad):
    sdk = mock_sdk(cls)
    assert sdk.cancel_orders(SYMBOL, ['ok', bad]) == sdk.error_message
    assert not sdk.session_auth.mock_calls


@pytest.mark.parametrize('cls', ORDER_ONLY)
@pytest.mark.parametrize('orders', [[], ['valid']])
def test_unsupported_client_ids_are_explicitly_refused(cls, orders):
    sdk = mock_sdk(cls)
    assert sdk.cancel_orders(SYMBOL, orders, ['client']) == sdk.skip_message
    assert sdk.last_error_class == 'NotSupported'
    assert not sdk.session_auth.mock_calls
    sdk.get_open_orders.assert_not_called()


@pytest.mark.parametrize('cls,make_params,reply', [
    (KuCoinSpotSdk, lambda oid: oid, {'code': '200000'}),
    (CoinbaseSpotSdk, lambda oid: oid, {'id': 'ok'}),
    (ProbitSpotSdk, lambda oid: {'market_id': 'BTC-USDT', 'order_id': oid}, {'data': {}}),
    (UpbitSpotSdk, lambda oid: {'uuid': oid}, {'uuid': 'ok'}),
    (MexcSpotSdk, lambda oid: {'symbol': SYMBOL, 'orderId': oid}, {'orderId': 'ok'}),
    (LBankSpotSdk, lambda oid: {'symbol': 'btc_usdt', 'orderId': oid}, {'orderId': 'ok'}),
])
def test_only_requested_orders_are_cancelled_and_failures_stop_batch(cls, make_params, reply):
    sdk = mock_sdk(cls)
    last = dict(reply, sequence=2)
    sdk.session_auth.cancel_order.side_effect = [reply, last]
    result = sdk.cancel_orders(SYMBOL, ['first', 42])
    assert result == (last if cls is CoinbaseSpotSdk else [reply, last])
    expected = [call.cancel_order(make_params(oid)) for oid in ('first', '42')]
    assert sdk.session_auth.mock_calls == expected
    sdk.session_auth.reset_mock()
    sdk.session_auth.cancel_order.side_effect = [reply, RuntimeError('failed')]
    assert sdk.cancel_orders(SYMBOL, ['first', 42, 'third']) == sdk.error_message
    assert sdk.session_auth.mock_calls == expected
    sdk.get_open_orders.assert_not_called()


@pytest.mark.parametrize('cls,native', [(MexcSpotSdk, SYMBOL), (LBankSpotSdk, 'btc_usdt')])
@pytest.mark.parametrize('orders', [[], ['first']])
def test_client_id_targets(cls, native, orders):
    sdk = mock_sdk(cls)
    reply = {'orderId': 'ok'}
    sdk.session_auth.cancel_order.return_value = reply
    result = sdk.cancel_orders(SYMBOL, orders, ['client'])
    assert result == [reply] * (len(orders) + 1)
    expected = [call.cancel_order({'symbol': native, 'orderId': oid}) for oid in orders]
    assert sdk.session_auth.mock_calls == expected + [
        call.cancel_order({'symbol': native, 'origClientOrderId': 'client'})]


@pytest.mark.parametrize('oid', ['single', 7])
def test_scalar_id_is_one_target(oid):
    sdk = mock_sdk(KuCoinSpotSdk)
    sdk.session_auth.cancel_order.return_value = {'code': '200000'}
    assert sdk.cancel_orders(SYMBOL, oid) == [{'code': '200000'}]
    assert sdk.session_auth.mock_calls == [call.cancel_order(str(oid))]


def test_bitunix_explicit_batch_does_not_enumerate_orders():
    sdk = mock_sdk(BitunixSpotSdk)
    sdk.session_auth.cancel_order.return_value = {'code': 0}
    assert sdk.cancel_orders(SYMBOL, ['a', 'b']) == {'code': 0}
    sdk.get_open_orders.assert_not_called()
    assert sdk.session_auth.mock_calls == [call.cancel_order({
        'orderIdList': [{'symbol': SYMBOL, 'orderId': oid} for oid in ('a', 'b')]})]


@pytest.mark.parametrize('cls,method,params,reply', [
    (KuCoinSpotSdk, 'cancel_all_orders', {'symbol': 'BTC-USDT'}, {'code': '200000'}),
    (MexcSpotSdk, 'cancel_all_orders', {'symbol': SYMBOL}, []),
    (LBankSpotSdk, 'cancel_orders', {'symbol': 'btc_usdt'}, {'data': [], 'error_code': 0}),
    (ProbitSpotSdk, 'cancel_orders', {'market_id': 'BTC-USDT'}, []),
    (CoinbaseSpotSdk, 'cancel_all', {'product_id': 'BTC-USDT'}, ['all']),
])
@pytest.mark.parametrize('args', [(), ([], []), (None, None)])
def test_deliberate_symbol_wide_cancel(cls, method, params, reply, args):
    sdk = mock_sdk(cls)
    getattr(sdk.session_auth, method).return_value = reply
    assert sdk.cancel_orders(SYMBOL, *args) == reply
    assert sdk.session_auth.mock_calls == [getattr(call, method)(params)]


def test_bitunix_and_upbit_no_id_behavior():
    sdk = mock_sdk(BitunixSpotSdk)
    sdk.session_auth.cancel_order.return_value = {'code': 0}
    assert sdk.cancel_orders(SYMBOL) == {'code': 0}
    sdk.get_open_orders.assert_called_once_with(SYMBOL)
    assert sdk.session_auth.mock_calls == [call.cancel_order({
        'orderIdList': [{'symbol': SYMBOL, 'orderId': 'unrelated'}]})]
    sdk = mock_sdk(UpbitSpotSdk)
    assert sdk.cancel_orders(SYMBOL) == sdk.error_message
    assert not sdk.session_auth.mock_calls
    sdk.get_open_orders.assert_not_called()
