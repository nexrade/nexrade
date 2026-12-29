"""Offline tests for single-market funding normalization."""

from time import time
from unittest.mock import Mock, call

import pytest

from nexrade.sdk.future.extended import ExtendedFutureSdk
from nexrade.sdk.future.hotcoin import HotcoinFutureSdk
from nexrade.sdk.future.poloniex import PoloniexFutureSdk


NEXT_MS = (int(time()) + 3600) * 1000
PAST_MS = NEXT_MS - 7200_000


def _sdk(cls):
    sdk = cls({'enable_cache': False, 'error_waiting': 0, 'is_show_error': False})
    sdk.session_unauth = Mock()
    sdk.session_auth = Mock()
    return sdk


def test_extended_refreshes_stats_but_keeps_market_alias_and_raw_envelope():
    sdk = _sdk(ExtendedFutureSdk)
    api = sdk.session_unauth
    api.get_markets.return_value = {'status': 'OK', 'data': [{
        'name': 'kNOT-USD', 'type': 'PERPETUAL',
        'marketStats': {'fundingRate': '0.01', 'nextFundingRate': PAST_MS},
    }]}
    api.get_market_stats.side_effect = [
        {'status': 'OK', 'data': {'fundingRate': '0', 'nextFundingRate': NEXT_MS,
                                   'markPrice': '12.5', 'indexPrice': '12.4'}},
        {'status': 'OK', 'data': {'fundingRate': '-0.000013', 'markPrice': '12.6',
                                   'nextFundingRate': NEXT_MS + 3600_000}},
        {'status': 'OK', 'data': {'fundingRate': '0', 'nextFundingRate': PAST_MS}},
    ]
    assert sdk.get_funding_rate('KNOTUSDT') == {'status': 'OK', 'data': {
        'symbol': 'KNOTUSDT', 'market': 'kNOT-USD', 'fundingRate': 0.0,
        'nextFundingRate': NEXT_MS, 'nextFundingTime': NEXT_MS,
        'markPrice': 12.5, 'indexPrice': 12.4,
    }}
    assert sdk.get_funding_rate_normalize('KNOTUSDT') == {
        'funding_rate': -0.000013, 'next_funding_time': NEXT_MS + 3600_000,
        'mark_price': 12.6,
    }
    assert sdk.get_funding_rate_normalize('kNOT-USD') == {
        'funding_rate': 0.0, 'next_funding_time': 0, 'mark_price': 0.0,
    }
    api.get_markets.assert_called_once_with({})
    assert api.get_market_stats.call_args_list == [call({'market': 'kNOT-USD'})] * 3


def test_poloniex_only_uses_upcoming_fields():
    sdk = _sdk(PoloniexFutureSdk)
    request = sdk.session_unauth.get_funding_rate
    data = {'s': 'BTC_USDT_PERP', 'fR': '0.01', 'fT': str(PAST_MS),
            'nFR': '-0.0001', 'nFT': str(NEXT_MS)}
    request.return_value = {'code': 200, 'data': data}
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': -0.0001, 'next_funding_time': NEXT_MS, 'mark_price': 0.0,
    }
    request.assert_called_once_with({'symbol': 'BTC_USDT_PERP'})
    data.update(nFR=0, nFT=str(PAST_MS))
    assert sdk.get_funding_rate_normalize('BTC_USDT_PERP') == {
        'funding_rate': 0.0, 'next_funding_time': 0, 'mark_price': 0.0,
    }
    assert sdk.get_funding_rate_normalize('ETHUSDT') == sdk.error_message
    del data['nFR']
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


def test_hotcoin_matches_perpetual_pair_and_contract_type():
    sdk = _sdk(HotcoinFutureSdk)
    request = sdk.session_unauth.get_contracts_gecko
    row = {'tickerId': 'BTC_USDT', 'productType': 'perpetual', 'contractType': 0,
           'fundingRate': 0.0001, 'nextFundingRate': -0.000012,
           'nextFundingRateTimestamp': NEXT_MS, 'indexPrice': 49000}
    request.return_value = {'code': 200, 'data': [
        dict(row, tickerId='BTC_USDC', nextFundingRate=0.01),
        dict(row, tickerId='BTC_USD', contractType=1, nextFundingRate=0.04),
        dict(row, contractType=1, nextFundingRate=0.02),
        dict(row, productType='delivery', nextFundingRate=0.03),
        row,
    ]}
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': -0.000012, 'next_funding_time': NEXT_MS, 'mark_price': 0.0,
    }
    request.assert_called_once_with({})
    assert sdk.get_funding_rate_normalize('BTCUSD')['funding_rate'] == 0.04
    row.update(nextFundingRate=0, nextFundingRateTimestamp=PAST_MS)
    assert sdk.get_funding_rate_normalize('btc_usdt') == {
        'funding_rate': 0.0, 'next_funding_time': 0, 'mark_price': 0.0,
    }
    assert sdk.get_funding_rate_normalize('ETHUSDT') == sdk.error_message


@pytest.mark.parametrize('cls, endpoint, missing', [
    (ExtendedFutureSdk, 'get_market_stats', {'status': 'OK', 'data': {}}),
    (PoloniexFutureSdk, 'get_funding_rate', {'code': 200, 'data': {'nFR': 'bad'}}),
    (HotcoinFutureSdk, 'get_contracts_gecko', {'code': 200, 'data': [{
        'tickerId': 'BTC_USDT', 'productType': 'perpetual', 'contractType': 0,
        'nextFundingRate': None,
    }]}),
])
def test_funding_errors_are_sentinels(cls, endpoint, missing):
    sdk = _sdk(cls)
    sdk.session_unauth.get_markets.return_value = {'status': 'OK', 'data': []}
    request = getattr(sdk.session_unauth, endpoint)
    request.side_effect = [missing, {'code': 500, 'status': 'ERROR'}, TimeoutError()]
    for _ in range(3):
        assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message
    assert request.call_count == 3
    assert not sdk.session_auth.mock_calls
