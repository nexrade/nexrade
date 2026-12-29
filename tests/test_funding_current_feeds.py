"""Offline contract tests for current funding, not the last settlement."""
from unittest.mock import Mock, call

import pytest

from nexrade.sdk.future.bybit import BybitFutureSdk
from nexrade.sdk.future.gate import GateFutureSdk
from nexrade.sdk.future.grvt import GrvtFutureSdk
from nexrade.sdk.future.ondoperps import OndoperpsFutureSdk
from nexrade.sdk.future.whitebit import WhiteBitFutureSdk


NEXT_MS = 4102444800000  # 2100-01-01T00:00:00Z


@pytest.mark.parametrize('sdk_cls,request_call,response', [
    (BybitFutureSdk, call.get_tickers({'category': 'linear', 'symbol': 'BTCUSDT'}),
     {'retCode': 0, 'result': {'list': [
         {'symbol': 'BTCUSDT', 'fundingRate': '-0.0001', 'markPrice': '123.45',
          'nextFundingTime': str(NEXT_MS)},
     ]}}),
    (GateFutureSdk, call.get_contract('BTC_USDT'),
     {'name': 'BTC_USDT', 'funding_rate': '-0.0001', 'mark_price': '123.45',
      'funding_next_apply': NEXT_MS // 1000}),
    (WhiteBitFutureSdk, call.get_futures_markets(),
     {'success': True, 'result': [
         {'ticker_id': 'ETH_PERP', 'funding_rate': '0.002'},
         {'ticker_id': 'BTC_PERP', 'funding_rate': '-0.0001', 'mark_price': '123.45',
          'next_funding_rate_timestamp': str(NEXT_MS)},
     ]}),
    (GrvtFutureSdk, call.get_tickers({'instrument': 'BTC_USDT_Perp'}),
     {'result': {'instrument': 'BTC_USDT_Perp', 'funding_rate': '-0.01',
                 'event_time': '1700000000000000000', 'mark_price': '123.45',
                 'next_funding_time': str(NEXT_MS * 1_000_000)}}),
    (OndoperpsFutureSdk, call.get_contracts({}),
     {'success': True, 'result': [
         {'market': 'ETH-USD.P', 'nextFundingRate': '0.002'},
         {'market': 'BTC-USD.P', 'fundingRate': '0.002', 'nextFundingRate': '-0.0001',
          'nextFundingRateTimestamp': '2100-01-01T00:00:00Z', 'markPrice': '123.45'},
     ]}),
])
def test_single_current_funding_request(sdk_cls, request_call, response):
    sdk = sdk_cls({'enable_cache': False})
    sdk.handle_error = Mock(return_value=sdk.error_message)
    sdk.session_unauth = Mock()
    getattr(sdk.session_unauth, request_call[0]).return_value = response
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': -0.0001, 'next_funding_time': NEXT_MS, 'mark_price': 123.45,
    }
    assert sdk.session_unauth.mock_calls == [request_call]


@pytest.mark.parametrize('sdk_cls,endpoint,response', [
    (BybitFutureSdk, 'get_tickers', {'retCode': 0, 'result': {'list': []}}),
    (GateFutureSdk, 'get_contract', {'msg': 'failed'}),
    (WhiteBitFutureSdk, 'get_futures_markets',
     {'success': True, 'result': [{'ticker_id': 'ETH_PERP', 'funding_rate': '0.01'}]}),
    (GrvtFutureSdk, 'get_tickers', {'result': {'next_funding_time': str(NEXT_MS)}}),
    (OndoperpsFutureSdk, 'get_contracts', {'success': True, 'result': []}),
])
def test_no_current_funding_returns_sentinel(sdk_cls, endpoint, response):
    sdk = sdk_cls({'enable_cache': False})
    sdk.handle_error = Mock(return_value=sdk.error_message)
    sdk.session_unauth = Mock()
    getattr(sdk.session_unauth, endpoint).return_value = response
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


def test_grvt_zero_rate_and_expired_settlement_do_not_use_event_time():
    sdk = GrvtFutureSdk({'enable_cache': False})
    sdk.session_unauth = Mock()
    sdk.session_unauth.get_tickers.return_value = {'result': {
        'funding_rate': 0, 'next_funding_time': '1700000000000000000',
        'event_time': str(NEXT_MS * 1_000_000),
    }}
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0, 'next_funding_time': 0, 'mark_price': 0.0,
    }


def test_ondo_previous_rate_is_not_paired_with_next_timestamp():
    sdk = OndoperpsFutureSdk({'enable_cache': False})
    sdk.session_unauth = Mock()
    sdk.session_unauth.get_contracts.return_value = {'success': True, 'result': [{
        'market': 'BTC-USD.P', 'fundingRate': '0.0002', 'nextFundingRate': None,
        'nextFundingRateTimestamp': '2100-01-01T00:00:00Z', 'indexPrice': '123.45',
    }]}
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0002, 'next_funding_time': 0, 'mark_price': 0.0,
    }
