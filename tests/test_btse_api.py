"""BTSE Futures v2.3 wire contract. No network access or live credentials."""

import hashlib
import hmac
from unittest.mock import Mock

import pytest

from nexrade.api.btse import BtseFutureApi
from nexrade.api.btse.v2_3 import future


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(future.time, 'time', lambda: 1700000000.125)
    client = BtseFutureApi('test-key', 'test-secret', timeout=7, scraping=Mock(),
                           proxies={'https': 'http://proxy.invalid'}, save_header=True)
    assert isinstance(client.session, future.pyureq.Session)
    client.session = Mock()
    for response in (client.session.request.return_value, client.scraping.get.return_value):
        response.status_code = 200
        response.headers = {'X-RateLimit-Remaining': '10'}
        response.json.return_value = [{'symbol': 'BTC-PERP'}]
    return client


@pytest.mark.parametrize('name, route', [
    ('get_tickers', 'market_summary'), ('get_orderbook', 'orderbook/L2'),
    ('get_trades', 'trades'), ('get_kline', 'ohlcv'),
    ('get_market_price', 'price'), ('get_funding_history', 'funding_history'),
])
def test_public_routes_use_injected_get_only(api, name, route):
    params = {'symbol': 'BTC-PERP'}
    assert getattr(api, name)(params) == [params]
    api.scraping.get.assert_called_once_with(
        'https://api.btse.com/futures/api/v2.3/' + route,
        params=params, timeout=7, proxies=api.proxies, allow_redirects=False)
    assert not api.session.mock_calls
    assert api.header == {'X-RateLimit-Remaining': '10'}


@pytest.mark.parametrize('name, method, route, params, body', [
    ('get_wallet_balance', 'GET', 'user/wallet', {}, b''),
    ('get_positions', 'GET', 'user/positions', {'symbol': 'BTC-PERP'}, b''),
    ('get_order', 'GET', 'order', {'clOrderID': 'test+id /1'}, b''),
    ('get_open_orders', 'GET', 'user/open_orders', {'symbol': 'BTC-PERP'}, b''),
    ('get_trade_history', 'GET', 'user/trade_history', {'start': 123}, b''),
    ('cancel_order', 'DELETE', 'order', {'symbol': 'BTC-PERP', 'orderID': '123'}, b''),
    ('place_order', 'POST', 'order',
     {'symbol': 'BTC-PERP', 'side': 'BUY', 'size': 1, 'type': 'LIMIT', 'price': 8500.0, 'reduceOnly': False},
     b'{"symbol":"BTC-PERP","side":"BUY","size":1,"type":"LIMIT","price":8500.0,"reduceOnly":false}'),
    ('amend_order', 'PUT', 'order',
     {'symbol': 'BTC-PERP', 'orderID': '123', 'type': 'PRICE', 'value': 8501},
     b'{"symbol":"BTC-PERP","orderID":"123","type":"PRICE","value":8501}'),
    ('set_leverage', 'POST', 'leverage', {'symbol': 'BTC-PERP', 'leverage': 0},
     b'{"symbol":"BTC-PERP","leverage":0}'),
])
def test_private_wire_format(api, name, method, route, params, body):
    original = dict(params)
    assert getattr(api, name)(params) == [{'symbol': 'BTC-PERP'}]
    assert params == original
    assert not api.scraping.mock_calls
    api.session.request.assert_called_once()
    args, kwargs = api.session.request.call_args
    path = '/api/v2.3/' + route
    assert args == (method, 'https://api.btse.com/futures' + path)
    assert kwargs['timeout'] == 7 and kwargs['proxies'] == api.proxies
    assert kwargs['allow_redirects'] is False
    assert not kwargs.get('json')
    assert kwargs.get('params') == (None if body else params)
    assert (kwargs.get('data') or b'') == body
    # Neither the /futures prefix, HTTP verb nor query enters BTSE's preimage.
    message = path.encode() + b'1700000000125' + body
    headers = kwargs['headers']
    assert headers['request-api'] == 'test-key'
    assert headers['request-nonce'] == '1700000000125'
    assert headers['request-sign'] == hmac.new(b'test-secret', message, hashlib.sha384).hexdigest()
    assert headers['Content-Type'] == 'application/json'
    assert api.header == {'X-RateLimit-Remaining': '10'}


def test_testnet_applies_to_public_and_signed_requests(api):
    client = BtseFutureApi('test-key', 'test-secret', scraping=api.scraping, testnet=True)
    client.session = api.session
    client.get_tickers({})
    client.get_wallet_balance({})
    root = 'https://testapi.btse.io/futures/api/v2.3/'
    assert client.scraping.get.call_args.args == (root + 'market_summary',)
    assert client.session.request.call_args.args == ('GET', root + 'user/wallet')
    assert not client.header


@pytest.mark.parametrize('key, secret', [('', 'test-secret'), ('test-key', ''), (None, None), (' ', ' ')])
def test_missing_credentials_fail_before_io(api, key, secret):
    api.api_key, api.secret = key, secret
    assert api.get_wallet_balance({})['error']
    assert api.place_order({'symbol': 'BTC-PERP'})['error']
    assert not api.scraping.mock_calls and not api.session.mock_calls


@pytest.mark.parametrize('status', [302, 400, 401, 429, 503])
def test_http_errors_never_echo_server_content_or_retry(api, status):
    response = api.session.request.return_value
    response.status_code = status
    response.json.return_value = {'message': 'test-secret', 'errorCode': -7006}
    assert api.get_order({'orderID': '123'}) == {'error': f'HTTP {status}: BTSE -7006'}
    api.session.request.assert_called_once()
    assert not api.scraping.mock_calls


def test_public_error_envelope_does_not_expose_messages_or_look_like_empty_data(api):
    api.scraping.get.return_value.json.return_value = {
        'success': False, 'code': -7006, 'msg': 'test-secret', 'data': [],
    }
    assert api.get_kline({}) == {'error': 'BTSE request failed: BTSE -7006'}
    api.scraping.get.assert_called_once()


def test_transport_and_decode_failures_are_sanitized(api):
    api.session.request.side_effect = TimeoutError('test-secret')
    api.scraping.get.return_value.json.side_effect = ValueError('test-key')
    for result in (api.place_order({}), api.get_tickers({})):
        assert result['error'] and 'test-' not in str(result)
    api.session.request.assert_called_once()
    api.scraping.get.assert_called_once()
