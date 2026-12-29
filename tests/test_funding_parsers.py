"""Offline regression checks at the public HTTP boundary for futures funding."""
from unittest.mock import Mock

import pytest

from nexrade.sdk.future.aster import AsterFutureSdk
from nexrade.sdk.future.bitmart import BitmartFutureSdk
from nexrade.sdk.future.bitrue import BitrueFutureSdk
from nexrade.sdk.future.coinex import CoinexFutureSdk
from nexrade.sdk.future.phemex import PhemexFutureSdk


FUTURE_MS = 4102444800000  # 2100-01-01 UTC


def _sdk(cls, payload):
    sdk = cls({'enable_cache': False, 'is_show_error': False, 'error_waiting': 0})
    sdk.session_unauth.public_request = Mock(return_value=payload)
    return sdk


@pytest.mark.parametrize('cls, path, params, payload, rate, settlement, mark', [
    (AsterFutureSdk, '/fapi/v3/premiumIndex', {'symbol': 'BTCUSDT'},
     {'symbol': 'BTCUSDT', 'markPrice': '49202.1', 'lastFundingRate': '0.00005335',
      'nextFundingTime': FUTURE_MS}, 0.00005335, FUTURE_MS, 49202.1),
    (BitrueFutureSdk, '/fapi/v1/index', {'contractName': 'E-BTC-USDT'},
     {'currentFundRate': -0.00007001, 'nextFundRate': 0.00011, 'remainingSecond': 12329,
      'tagPrice': 49200.6, 'indexPrice': 49219.36}, -0.00007001, 0, 49200.6),
    (PhemexFutureSdk, '/md/v3/ticker/24hr', {'symbol': 'BTCUSDT'},
     {'error': None, 'result': {'fundingRateRr': '0.00008711', 'markRp': '49199.2',
                                'predFundingRateRr': '-0.0001', 'timestamp': FUTURE_MS * 10**6}},
     0.00008711, 0, 49199.2),
    (CoinexFutureSdk, '/v2/futures/funding-rate', {'market': 'BTCUSDT'},
     {'code': 0, 'data': [{'market': 'ETHUSDT', 'next_funding_rate': '0.0001'},
                          {'market': 'BTCUSDT', 'mark_price': '49203.5',
                           'latest_funding_rate': '0.0002', 'next_funding_rate': '-0.00027732',
                           'next_funding_time': FUTURE_MS}]}, -0.00027732, FUTURE_MS, 49203.5),
    (BitmartFutureSdk, '/contract/public/funding-rate', {'symbol': 'BTCUSDT'},
     {'code': 1000, 'data': {'rate_value': '0.000164', 'expected_rate': '0',
                             'funding_time': FUTURE_MS}}, 0.0, FUTURE_MS, 0.0),
])
def test_current_funding(cls, path, params, payload, rate, settlement, mark):
    sdk = _sdk(cls, payload)
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': rate, 'next_funding_time': settlement, 'mark_price': mark,
    }
    sdk.session_unauth.public_request.assert_called_once_with('GET', path, params)


@pytest.mark.parametrize('cls, payload', [
    (AsterFutureSdk, {'lastFundingRate': '0.0001', 'nextFundingTime': 1700000000000}),
    (BitmartFutureSdk, {'code': 1000, 'data': {'expected_rate': '0.0001', 'funding_time': 1700000000000}}),
    (CoinexFutureSdk, {'code': 0, 'data': [{'market': 'BTCUSDT', 'next_funding_rate': '0.0001',
                                           'next_funding_time': 1700000000000}]}),
])
def test_stale_time_preserves_rate_without_inventing_a_settlement(cls, payload):
    assert _sdk(cls, payload).get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0001, 'next_funding_time': 0, 'mark_price': 0.0,
    }


@pytest.mark.parametrize('cls, payload', [
    (AsterFutureSdk, [{'fundingRate': '0.0001', 'fundingTime': 1700000000000}]),
    (BitrueFutureSdk, {'msg': 'failed'}),
    (PhemexFutureSdk, {'error': None, 'result': {}}),
    (CoinexFutureSdk, {'code': 0, 'data': []}),
    (CoinexFutureSdk, {'code': 0, 'data': [{'market': 'ETHUSDT', 'next_funding_rate': '0'}]}),
    (BitmartFutureSdk, {'code': 1000, 'data': {'rate_value': '0.0001'}}),
])
def test_missing_current_rate_is_not_zero(cls, payload):
    sdk = _sdk(cls, payload)
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


@pytest.mark.parametrize('cls', [CoinexFutureSdk, PhemexFutureSdk])
def test_rejected_raw_request_returns_sentinel(cls):
    sdk = _sdk(cls, {'code': -1, 'message': 'failed'})
    assert sdk.get_funding_rate('BTCUSDT') == sdk.error_message


@pytest.mark.parametrize('cls, path, payload', [
    (AsterFutureSdk, '/fapi/v3/fundingRate', [{'fundingRate': '0.0001'}]),
    (BitmartFutureSdk, '/contract/public/funding-rate-history', {'code': 1000, 'data': []}),
    (PhemexFutureSdk, '/api-data/public/data/funding-rate-history', {'code': 0, 'data': {'rows': []}}),
])
def test_raw_history_still_available(cls, path, payload):
    sdk = _sdk(cls, payload)
    assert sdk.get_funding_rate('BTCUSDT') == payload
    sdk.session_unauth.public_request.assert_called_once_with('GET', path, {'symbol': 'BTCUSDT'})
