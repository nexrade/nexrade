"""BTSE v2.3 public fixtures. No credentials, Redis or network required."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock

import pytest
import requests

import nexrade
from nexrade.sdk.base_future import BaseFuture
from nexrade.sdk.future.btse import BtseFutureSdk


BTC = {'symbol': 'BTC-PERP', 'base': 'BTC', 'quote': 'USDT', 'active': True,
       'timeBasedContract': False, 'last': 51000, 'highestBid': 50998, 'lowestAsk': 51001,
       'percentageChange': 2, 'high24Hr': 52000, 'low24Hr': 48000, 'volume': 1000000,
       'contractSize': 0.00001, 'minOrderSize': 1, 'minSizeIncrement': 1,
       'maxOrderSize': 7500000, 'minPriceIncrement': 0.1,
       'fundingRate': -0.00005, 'fundingTime': 4102444800000}
DATED = dict(BTC, symbol='BTC-270326', timeBasedContract=True)


def sdk_for(routes):
    def get(url, **kwargs):
        value = routes[url.split('/api/v2.3/')[1]]
        if isinstance(value, Exception):
            raise value
        return Mock(status_code=200, headers={}, json=lambda: value)

    transport = Mock()
    transport.get.side_effect = get
    sdk = nexrade.future_exchange('btse', {'enable_cache': False, 'scraping': transport,
                                          'error_waiting': 0, 'is_show_error': False})
    assert not transport.mock_calls
    return sdk, transport


def test_registration_and_interface():
    BaseFuture.check_subclass(BtseFutureSdk)
    group = nexrade.Futures({'exchanges': ['btse'], 'enable_cache': False,
                             'env_data': {'BTSE': {}}, 'max_workers': 0})
    assert isinstance(group['btse'], BtseFutureSdk)
    assert group['btse'].is_unsupported('get_historical_position')


@pytest.mark.parametrize('native,key', [('BTC-PERP', 'BTCUSDT'), ('BTC-270326', 'BTCUSDT270326'),
                                        ('1KBONK-PERP', '1KBONKUSDT'), ('TRUMP-PERP', 'TRUMPUSDT')])
def test_symbols(native, key):
    sdk, _ = sdk_for({})
    assert sdk.reformat_symbol(native) == sdk.reformat_symbol(key) == native
    assert sdk.unformat_symbol(native) == sdk.unformat_symbol(key) == key
    assert sdk.reformat_symbol('btc_usdt') == 'BTC-PERP'
    assert not sdk.reformat_symbol('BTC-PERPUSDT')


def test_board_joins_marks_by_contract_without_mutating_raw():
    board = [BTC, DATED, None, {}, {'error': 'bad row'}, {'symbol': 'EMPTY-PERP'},
             dict(BTC, symbol='1KBONK-PERP', fundingRate=0),
             dict(BTC, symbol='ETH-PERP', highestBid=52000, fundingRate='NaN'), BTC]
    original = deepcopy(board)
    sdk, transport = sdk_for({'market_summary': board, 'price': [
        {'symbol': 'BTC-270326', 'markPrice': 1}, {'symbol': 'BTC-PERP', 'markPrice': 51003}]})
    rows = sdk.get_tickers_normalize(0)
    assert transport.get.call_count == 2
    assert all(c.kwargs['allow_redirects'] is False for c in transport.get.call_args_list)
    assert any(str(c.kwargs['params'].get('listFullAttributes')).lower() == 'true'
               for c in transport.get.call_args_list)
    assert board == original
    assert [r['symbol'] for r in rows] == ['BTCUSDT', 'BTCUSDT270326', '1KBONKUSDT', 'ETHUSDT']
    btc, dated, multiplier, crossed = rows
    assert (btc['bidPrice'], btc['askPrice'], btc['quoteVolume']) == (50998, 51001, 1000000)
    assert btc['priceChangePercent'] == 2 and btc['openPrice'] == pytest.approx(50000)
    assert btc['funding_rate'] == -0.00005 and btc['next_funding_time'] == BTC['fundingTime']
    assert btc['mark_price'] == 51003 and multiplier['funding_rate'] == 0
    assert 'funding_rate' not in dated and 'funding_rate' not in crossed
    assert crossed['bidPrice'] == crossed['askPrice'] == 0


@pytest.mark.parametrize('marks', [requests.Timeout(), {'error': 'unavailable'}, [None, {}]])
def test_optional_mark_failure_and_stale_funding(marks):
    sdk, transport = sdk_for({'market_summary': [BTC, dict(BTC, symbol='ETH-PERP', fundingTime=1)],
                              'price': marks})
    btc, stale = sdk.get_tickers_normalize(0)
    assert btc['funding_rate'] == BTC['fundingRate'] and 'mark_price' not in btc
    assert 'next_funding_time' not in stale and stale['lastPrice'] == BTC['last']
    assert transport.get.call_count == 2


def test_cached_board_does_not_roll_settlement_forward(monkeypatch):
    sdk, transport = sdk_for({'price': []})
    sdk.redis_cache = Mock()
    sdk.redis_cache.get_data.return_value = {'value': [BTC], 'timestamp': datetime.now()}
    monkeypatch.setattr('nexrade.sdk.base.time.time', lambda: BTC['fundingTime'] / 1000)
    row, = sdk.get_tickers_normalize(60)
    assert 'funding_rate' not in row and row['bidPrice'] == 50998
    assert transport.get.call_count <= 1


def test_requested_funding_and_failure():
    sdk, _ = sdk_for({'market_summary': [DATED, dict(BTC, symbol='ETH-PERP', fundingRate=1), BTC],
                      'price': [{'symbol': 'BTC-PERP', 'markPrice': 51003}]})
    assert sdk.get_funding_rate_normalize('BTCUSDT') == {
        'funding_rate': BTC['fundingRate'], 'next_funding_time': BTC['fundingTime'], 'mark_price': 51003}
    assert sdk.get_funding_rate_normalize('BTC-270326') == sdk.error_message
    sdk, t = sdk_for({'market_summary': requests.Timeout(), 'price': []})
    assert sdk.get_tickers_normalize(0) == [] and t.get.call_count <= 2


def test_precision_is_in_contracts():
    sdk, _ = sdk_for({'market_summary': [BTC, DATED, dict(BTC, symbol='BAD-PERP', contractSize=0)]})
    assert set(sdk.get_precision()) == {'BTCUSDT', 'BTCUSDT270326'}
    info = sdk.get_precision('BTC-PERP')['BTCUSDT']
    assert info['contractSize'] == 0.00001 and info['qtyPrecision'] == 0 and info['pricePrecision'] == 1
    assert sdk.get_precision('UNKNOWNUSDT') == {}
    sdk.load_symbols()
    sized = sdk.calculate_qty('BTCUSDT', 10.49, price=50000)
    assert sized['orderQty'] == 20 and sized['baseQty'] == pytest.approx(0.0002)
    assert sdk.calculate_qty('BTCUSDT', 0.49, price=50000) is None


def test_public_data_shapes_and_units():
    sdk, t = sdk_for({'orderbook/L2': {'symbol': 'BTC-PERP',
                                      'buyQuote': [{'price': '41', 'size': '3'}, {'price': '42', 'size': '2'}],
                                      'sellQuote': [{'price': '43', 'size': '1'}]},
                      'trades': [{'symbol': 'BTC-PERP', 'side': 'SELL', 'price': 42,
                                  'size': 10, 'timestamp': 1798695843886}],
                      'ohlcv': [[1798695840, 42, 43, 39, 40, 250], [1798695780, 40, 43, 38, 42, 200]]})
    assert sdk.get_orderbook_normalize('BTCUSDT', 1) == {'bids': [[42, 2]], 'asks': [[43, 1]]}
    assert sdk.get_price('BTCUSDT', False) == 42
    trade, = sdk.get_market_trades_normalize('BTCUSDT')
    assert trade == {'price': 42, 'quantity': 10, 'timestamp': 1798695843886, 'is_buyer_maker': True}
    candles = sdk.get_kline_normalize('BTCUSDT', '1m', start_time=1798695780)
    assert candles[0] == [1798695780000, 40, 43, 38, 42, 0, 200, 0]
    assert candles[1][0] == 1798695840000
    assert t.get.call_args.kwargs['params'] == {'symbol': 'BTC-PERP', 'resolution': '1', 'start': 1798695780000}
    assert sdk.get_kline_normalize('BTCUSDT', '3m') == sdk.error_message
