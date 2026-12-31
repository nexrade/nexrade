"""Offline BTSE Spot v3.3 transport and wallet v3.2 wire contracts."""

import hashlib
import hmac
from unittest.mock import Mock

import pytest

from nexrade.api.btse import BtseFutureApi, BtseSpotApi
from nexrade.api.btse.v2_3 import BtseFutureApi as FutureV23
from nexrade.api.btse.v3_3 import spot


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(spot.time, 'time', lambda: 1700000000.125)
    client = BtseSpotApi('test-key', 'test-secret', timeout=7, scraping=Mock(),
                         proxies={'https': 'http://proxy.invalid'}, save_header=True)
    assert isinstance(client.session, spot.pyureq.Session)
    client.session = Mock()
    for response in (client.session.request.return_value, client.scraping.get.return_value):
        response.status_code = 200
        response.headers = {'X-RateLimit-Remaining': '10'}
        response.json.return_value = []
    return client


def test_product_exports_are_independent():
    assert BtseFutureApi is FutureV23 and BtseSpotApi is spot.BtseSpotApi
    assert not issubclass(BtseSpotApi, BtseFutureApi)
    assert not hasattr(BtseSpotApi, 'set_leverage')


@pytest.mark.parametrize('name, route, params', [
    ('get_tickers', 'market_summary', {}),
    ('get_orderbook', 'orderbook/L2', {'symbol': 'BTC-USD', 'depth': 20}),
    ('get_trades', 'trades', {'symbol': 'BTC-USD', 'count': 10}),
    ('get_candlesticks', 'ohlcv', {'symbol': 'BTC-USD', 'resolution': '60'}),
])
def test_public_routes_use_injected_get_only(api, name, route, params):
    assert getattr(api, name)(params) == []
    api.scraping.get.assert_called_once_with(
        'https://api.btse.com/spot/api/v3.3/' + route,
        params=params, timeout=7, proxies=api.proxies, allow_redirects=False)
    assert not api.session.mock_calls
    assert api.header == {'X-RateLimit-Remaining': '10'}


@pytest.mark.parametrize('name, method, path, params, body', [
    ('get_account_info', 'GET', '/api/v3.2/user/wallet', {}, b''),
    ('get_order', 'GET', '/api/v3.3/order', {'clOrderID': 'test+id /1'}, b''),
    ('get_open_orders', 'GET', '/api/v3.3/user/open_orders', {'symbol': 'BTC-USD'}, b''),
    ('get_trade_history', 'GET', '/api/v3.3/user/trade_history',
     {'symbol': 'BTC-USD', 'startTime': 123, 'count': 20}, b''),
    ('cancel_order', 'DELETE', '/api/v3.3/order', {'symbol': 'BTC-USD', 'orderID': '123'}, b''),
    ('cancel_order', 'DELETE', '/api/v3.3/order', {'symbol': 'BTC-USD', 'clOrderID': 'custom'}, b''),
    ('create_order', 'POST', '/api/v3.3/order',
     {'symbol': 'BTC-USD', 'side': 'BUY', 'size': 0.002, 'type': 'LIMIT', 'price': 8500.0, 'postOnly': False},
     b'{"symbol":"BTC-USD","side":"BUY","size":0.002,"type":"LIMIT","price":8500.0,"postOnly":false}'),
])
def test_private_wire_format(api, name, method, path, params, body):
    original = dict(params)
    assert getattr(api, name)(params) == []
    assert params == original
    assert not api.scraping.mock_calls
    # Sign the literal API path and body, never the /spot prefix, HTTP verb or query.
    message = path.encode() + b'1700000000125' + body
    api.session.request.assert_called_once_with(
        method, 'https://api.btse.com/spot' + path,
        params=None if body else params, data=body or None, timeout=7,
        proxies=api.proxies, allow_redirects=False, headers={
            'request-api': 'test-key',
            'request-nonce': '1700000000125',
            'request-sign': hmac.new(b'test-secret', message, hashlib.sha384).hexdigest(),
            'Content-Type': 'application/json',
        })
    assert api.header == {'X-RateLimit-Remaining': '10'}


def test_testnet_uses_spot_host_for_market_and_wallet(api):
    client = BtseSpotApi('test-key', 'test-secret', scraping=api.scraping, testnet=True)
    client.session = api.session
    balances = [{'currency': 'USD', 'total': 25.0, 'available': 20.0}]
    client.session.request.return_value.json.return_value = balances
    client.get_tickers({})
    assert client.get_account_info({}) == balances
    root = 'https://testapi.btse.io/spot/api/'
    assert client.scraping.get.call_args.args == (root + 'v3.3/market_summary',)
    assert client.session.request.call_args.args == ('GET', root + 'v3.2/user/wallet')
    assert not client.header


@pytest.mark.parametrize('key, secret', [('', 'test-secret'), ('test-key', ''), (None, None), (' ', ' ')])
def test_missing_credentials_fail_before_io(api, key, secret):
    api.api_key, api.secret = key, secret
    assert api.get_account_info({})['error']
    assert api.create_order({'symbol': 'BTC-USD'})['error']
    assert not api.scraping.mock_calls and not api.session.mock_calls


@pytest.mark.parametrize('target', [
    {}, {'orderID': None}, {'clOrderID': ' '}, {'orderID': []},
    {'orderID': '123', 'clOrderID': '456'}, {'symbol': '', 'orderID': '123'},
])
def test_invalid_target_cannot_cancel_market(api, target):
    assert api.cancel_order({'symbol': 'BTC-USD', **target})['error']
    assert not api.session.mock_calls


@pytest.mark.parametrize('status', [302, 401, 429, 503])
def test_http_failures_never_echo_content_or_retry(api, status):
    response = api.session.request.return_value
    response.status_code = status
    response.json.return_value = {'message': 'test-secret', 'errorCode': -7006}
    assert api.create_order({}) == {'error': f'HTTP {status}: BTSE -7006'}
    api.session.request.assert_called_once()
    assert not api.scraping.mock_calls


def test_error_envelopes_are_sanitized_but_order_statuses_pass_through(api):
    api.scraping.get.return_value.json.return_value = {'success': False, 'code': -7006, 'msg': 'test-key'}
    assert api.get_tickers({}) == {'error': 'BTSE request failed: BTSE -7006'}
    api.session.request.return_value.json.return_value = {'message': 'test-secret'}
    assert api.get_account_info({}) == {'error': 'BTSE request failed'}
    result = [{'status': 2, 'orderID': '123'}, {'status': 15}]
    api.session.request.return_value.json.return_value = result
    assert api.create_order({}) == result


def test_transport_and_decode_failures_are_sanitized(api):
    api.session.request.side_effect = TimeoutError('test-secret')
    api.scraping.get.return_value.json.side_effect = ValueError('test-key')
    for result in (api.create_order({}), api.get_tickers({})):
        assert result['error'] and 'test-' not in str(result)
    api.session.request.assert_called_once()
    api.scraping.get.assert_called_once()
