"""Offline funding settlement regressions. No authenticated clients or live reads."""
from unittest.mock import Mock

import pytest

from nexrade.sdk.base import Base
from nexrade.sdk.future.aden import AdenFutureSdk
from nexrade.sdk.future.apex import ApexFutureSdk
from nexrade.sdk.future.bitget import BitgetFutureSdk
from nexrade.sdk.future.gateperpdex import GateperpdexFutureSdk
from nexrade.sdk.future.kucoin import KuCoinFutureSdk
from nexrade.sdk.future.mexc import MexcFutureSdk
from nexrade.sdk.future.okx import OkxFutureSdk
from nexrade.sdk.future.weex import WeexFutureSdk
from nexrade.sdk.future.xt import XtFutureSdk


NOW = 1_798_516_800_000  # 2026-12-29 04:00 UTC
NEXT = 1_798_531_200_000  # 08:00 UTC


@pytest.fixture(autouse=True)
def freeze_clock(monkeypatch):
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: NOW / 1000)


def _sdk(cls):
    sdk = cls({'enable_cache': False, 'is_show_error': False, 'error_waiting': 0})
    sdk.session_unauth = Mock()
    return sdk


@pytest.mark.parametrize('value', [NEXT // 1000, NEXT, str(NEXT), NEXT * 1000,
                                   str(NEXT * 1_000_000 + 999999),
                                   '2026-12-29T08:00:00Z', '2026-12-29T17:00:00+09:00'])
def test_upcoming_timestamp_units(value):
    assert Base._next_funding_ms(value) == NEXT


@pytest.mark.parametrize('value', [None, '', 'bad', 0, 14400000, NOW, NOW - 1,
                                   '2026-12-29T03:00:00Z', '05:00:00', float('nan')])
def test_stale_unknown_and_countdowns_are_not_next_settlements(value):
    assert Base._next_funding_ms(value) == 0


@pytest.mark.parametrize('cls,response', [
    (OkxFutureSdk, {'code': '0', 'data': [{'fundingRate': '0.0001',
        'fundingTime': str(NEXT), 'nextFundingTime': str(NEXT + 28_800_000)}]}),
    (KuCoinFutureSdk, {'code': '200000', 'data': {'value': '0.0001',
        'timePoint': NEXT - 28_800_000, 'fundingTime': NEXT}}),
    (BitgetFutureSdk, {'code': '00000', 'data': [{'fundingRate': '0.0001',
        'nextUpdate': str(NEXT)}]}),
    (XtFutureSdk, {'returnCode': 0, 'result': {'fundingRate': '0.0001',
        'nextCollectionTime': NEXT}}),
])
def test_settlement_matches_the_quoted_period(cls, response):
    sdk = _sdk(cls)
    sdk.get_funding_rate = Mock(return_value=response)
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0001, 'next_funding_time': NEXT, 'mark_price': 0.0,
    }


@pytest.mark.parametrize('funding_time', [None, '', NOW - 1])
def test_okx_does_not_substitute_following_period(funding_time):
    sdk = _sdk(OkxFutureSdk)
    sdk.get_funding_rate = Mock(return_value={'code': '0', 'data': [{
        'fundingRate': '0', 'fundingTime': funding_time, 'nextFundingTime': NEXT,
    }]})
    assert sdk.get_funding_rate_normalize('BTCUSDT')['next_funding_time'] == 0


def test_mexc_calculation_time_is_not_a_settlement():
    sdk = _sdk(MexcFutureSdk)
    sdk.get_funding_rate = Mock(return_value={'success': True, 'data': {
        'fundingRate': '0.0001', 'nextCalculateTime': NEXT,
    }})
    assert sdk.get_funding_rate_normalize('BTCUSDT')['next_funding_time'] == 0


def test_apex_uses_live_ticker_not_settled_rate():
    sdk = _sdk(ApexFutureSdk)
    api = sdk.session_unauth
    api.get_ticker.return_value = {'data': [
        {'symbol': 'ETHUSDT', 'fundingRate': '0.9'},
        {'symbol': 'BTCUSDT', 'fundingRate': '-0.0001', 'markPrice': '49001.7',
         'nextFundingTime': '2026-12-29T05:00:00Z'},
    ]}
    assert sdk.get_funding_rate_normalize('BTC-USDT') == {
        'funding_rate': -0.0001, 'next_funding_time': NOW + 3600000, 'mark_price': 49001.7,
    }
    api.get_ticker.assert_called_once_with({'symbol': 'BTCUSDT'})
    api.get_history_funding.assert_not_called()
    assert sdk.get_funding_rate_normalize('SOLUSDT') == sdk.error_message


@pytest.mark.parametrize('cls', [AdenFutureSdk, GateperpdexFutureSdk])
def test_contract_schedule_is_not_attached_to_a_history_row(cls):
    sdk = _sdk(cls)
    api = sdk.session_unauth
    api.get_contract.return_value = {'funding_rate': '0.0002', 'funding_next_apply': NEXT // 1000,
                                     'mark_price': '49001.3'}
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': 0.0002, 'next_funding_time': NEXT, 'mark_price': 49001.3,
    }
    api.get_funding_rate.assert_not_called()
    api.get_contract.return_value = {'label': 'CONTRACT_NOT_FOUND'}
    api.get_funding_rate.return_value = [{'r': '-0.0001', 't': NOW // 1000}]
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': -0.0001, 'next_funding_time': 0, 'mark_price': 0.0,
    }
    sdk.get_funding_rate = Mock(return_value=sdk.skip_message)
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message


@pytest.mark.parametrize('forecast,rate,settlement', [
    ('-0.0001', -0.0001, NEXT), (0, 0.0, NEXT), (None, 0.0002, 0),
])
def test_weex_uses_forecast_with_next_settlement(forecast, rate, settlement):
    sdk = _sdk(WeexFutureSdk)
    sdk.get_funding_rate = Mock(return_value=[{
        'symbol': 'BTCUSDT', 'forecastFundingRate': forecast,
        'lastFundingRate': '0.0002', 'nextFundingTime': NEXT,
    }])
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': rate, 'next_funding_time': settlement, 'mark_price': 0.0,
    }


def test_weex_cannot_borrow_another_markets_schedule():
    sdk = _sdk(WeexFutureSdk)
    sdk.get_funding_rate = Mock(return_value=[{
        'symbol': 'ETHUSDT', 'lastFundingRate': '0.0002', 'nextFundingTime': NEXT,
    }])
    assert sdk.get_funding_rate_normalize('BTCUSDT') == sdk.error_message
