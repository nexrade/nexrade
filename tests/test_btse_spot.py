"""BTSE spot fixtures: mock all authenticated calls and public transport."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock

import pytest
import requests

import nexrade
from nexrade.api.btse import BtseFutureApi, BtseSpotApi
from nexrade.sdk.base_spot import BaseSpot
from nexrade.sdk.spot.btse import BtseSpotSdk
from nexrade.utils.normalize import _UNIFIED_TICKER_KEYS


BTC = {'symbol': 'BTC-USDT', 'base': 'BTC', 'quote': 'USDT', 'active': True,
       'isMarketOpenToSpot': True, 'futures': False, 'last': 51000,
       'highestBid': 50999, 'lowestAsk': 51001, 'high24Hr': 52000, 'low24Hr': 49000,
       'percentageChange': 2, 'size': 10, 'volume': 505000, 'fundingRate': 0,
       'minPriceIncrement': 0.1, 'minOrderSize': 0.00002, 'minSizeIncrement': 1e-5,
       'maxOrderSize': 100, 'minValidPrice': 0.1}


@pytest.fixture
def sdk():
    client = nexrade.exchange('btse', {'enable_cache': False, 'scraping': Mock(),
                                       'is_show_error': False, 'error_waiting': 0})
    client.session_auth = Mock()
    assert not client.scraping.mock_calls
    return client


def feed(client, payload):
    client.scraping.get.return_value = Mock(status_code=200, headers={}, json=lambda: payload)


def test_factory_and_products(sdk):
    BaseSpot.check_subclass(BtseSpotSdk)
    assert isinstance(sdk.session_unauth, BtseSpotApi)
    group = nexrade.Spot({'exchanges': ['btse'], 'enable_cache': False,
                          'max_workers': 0, 'env_data': {'BTSE': {}}})
    assert isinstance(group['btse'], BtseSpotSdk)
    futures = nexrade.future_exchange('btse', {'enable_cache': False})
    assert isinstance(futures.session_unauth, BtseFutureApi)
    assert futures.reformat_symbol('BTCUSDT') == 'BTC-PERP'
    assert sdk._cache_key() != futures._cache_key()


@pytest.mark.parametrize('key,native', [('BTCUSDT', 'BTC-USDT'), ('ETHUSD', 'ETH-USD'),
                                        ('ETHUSDC', 'ETH-USDC'), ('KHTXUSDT', 'K_HTX-USDT'),
                                        ('1INCHETH', '1INCH-ETH'), ('BTCFDUSD', 'BTC-FDUSD'),
                                        ('BTCEUR', 'BTC-EUR'), ('ETHBTC', 'ETH-BTC')])
def test_symbols(sdk, key, native):
    assert sdk.reformat_symbol(key.lower()) == sdk.reformat_symbol(native) == native
    assert sdk.unformat_symbol(native) == sdk.unformat_symbol(key) == key
    assert not sdk.reformat_symbol('BTC-PERP')
    assert not sdk.reformat_symbol('BTC-270326')


def test_one_request_spot_only_no_mutation(sdk):
    rows = [BTC, None, {}, BTC, dict(BTC, symbol='BTC-PERP', futures=True),
            dict(BTC, symbol='SOL-USDT', base='SOL', isMarketOpenToSpot=False),
            dict(BTC, symbol='ETH-USDT', base='ETH', active=False),
            dict(BTC, symbol='K_HTX-USD', base='HTX', quote='USD')]
    before = deepcopy(rows)
    feed(sdk, rows)
    btc, htx = sdk.get_tickers_normalize(0)
    assert rows == before and sdk.scraping.get.call_count == 1
    args = sdk.scraping.get.call_args
    assert args.args[0].endswith('/spot/api/v3.3/market_summary')
    assert args.kwargs['params'] == {} and args.kwargs['allow_redirects'] is False
    assert set(btc) == set(_UNIFIED_TICKER_KEYS)
    assert (btc['symbol'], htx['symbol']) == ('BTCUSDT', 'KHTXUSD')
    assert (btc['openPrice'], btc['priceChange'], btc['priceChangePercent']) == (50000, 1000, 2)
    assert (btc['volume'], btc['quoteVolume']) == (10, 505000)
    assert (btc['bidPrice'], btc['askPrice']) == (50999, 51001)


@pytest.mark.parametrize('bid,ask', [(1, 1), (2, 1), (0, 2), (True, 2), ('NaN', 2), (1, 'inf'), (1, None)])
def test_invalid_book_retains_ticker(sdk, bid, ask):
    feed(sdk, [dict(BTC, highestBid=bid, lowestAsk=ask)])
    rec, = sdk.get_tickers_normalize(0)
    assert rec['bidPrice'] == rec['askPrice'] == 0 and rec['lastPrice'] == 51000
    sdk.redis_cache = Mock()
    sdk.redis_cache.get_data.return_value = {'timestamp': datetime.now(), 'value': [dict(BTC, highestBid=bid, lowestAsk=ask)]}
    assert sdk.get_tickers_normalize(10) == [rec]
    assert sdk.scraping.get.call_count == 1


def test_no_retry_on_failure(sdk):
    sdk.scraping.get.side_effect = requests.Timeout()
    assert sdk.get_tickers_normalize(0) == [] and sdk.scraping.get.call_count == 1


def test_precision_and_quantity(sdk):
    feed(sdk, [BTC, dict(BTC, symbol='BAD-USDT', base='BAD', minSizeIncrement=0)])
    info = sdk.get_precision('btc_usdt')
    assert sdk.get_precision() == info and set(info) == {'BTCUSDT'}
    assert sdk.get_precision('ETHUSDT') == {}
    assert info['BTCUSDT']['mintradingQty'] == 0.00002
    assert info['BTCUSDT']['minStepQty'] == 0.00001
    assert info['BTCUSDT']['pricePrecision'] == 1 and info['BTCUSDT']['qtyPrecision'] == 5
    sdk.load_symbols()
    assert sdk.calculate_qty('BTCUSDT', 0.51, 50000) is None
    assert sdk.calculate_qty('BTCUSDT', 10.4, 50000)['orderQty'] == 0.0002


def test_depth_candles_and_trades(sdk):
    feed(sdk, {'symbol': 'BTC-USDT', 'buyQuote': [{'price': '1', 'size': 1}, {'price': 2, 'size': 3}],
               'sellQuote': [{'price': 5, 'size': 2}, {'price': 4, 'size': 3}]})
    assert sdk.get_orderbook_normalize('BTCUSDT', 1) == {'bids': [[2, 3]], 'asks': [[4, 3]]}
    assert sdk.get_bid_ask('BTCUSDT') == (2, 4)
    assert sdk.get_price('BTCUSDT', False) == 2
    feed(sdk, [[1798702020, 4, 5, 3, 4, 200], [1798701960, 3, 5, 2, 4, 100]])
    candles = sdk.get_kline_normalize('BTCUSDT', '1m', 1798701960)
    assert candles[0] == [1798701960000, 3, 5, 2, 4, 0, 100, 0]
    assert sdk.scraping.get.call_args.kwargs['params'] == {'symbol': 'BTC-USDT', 'resolution': '1', 'start': 1798701960000}
    feed(sdk, [None, {'symbol': 'BTC-USDT', 'side': 'SELL', 'price': 4, 'size': 0.1, 'timestamp': 1798701960123}])
    assert sdk.get_market_trades_normalize('BTCUSDT') == [
        {'price': 4, 'quantity': 0.1, 'timestamp': 1798701960123, 'is_buyer_maker': True}]


def pending(oid, side='BUY', price=10, client='mine'):
    return {'orderID': oid, 'symbol': 'BTC-USDT', 'orderState': 'STATUS_ACTIVE',
            'clOrderID': client, 'side': side, 'price': price}


def test_cancel_scope_and_prevalidation(sdk):
    api = sdk.session_auth
    for bad in ([], '', ['a', None], ['a', ' '], ['a', False], {'orderID': 'a'}):
        assert sdk.cancel_orders('BTCUSDT', bad) == sdk.skip_message
    assert sdk.cancel_order('BTCUSDT') == sdk.skip_message
    assert sdk.cancel_order('', 'a') == sdk.skip_message
    api.get_open_orders.return_value = [pending('a'), pending('b')]
    assert sdk.cancel_order('BTCUSDT', clientOid='mine') == sdk.skip_message
    api.cancel_order.assert_not_called()
    api.cancel_order.side_effect = lambda params: [dict(params, status=6)]
    rows = [pending('a'), pending('b'), pending('c', 'SELL'), pending('d', client='keep')]
    sdk.cancel_side_orders('BTCUSDT', 'BUY', 10, 'keep', rows)
    api.cancel_order.assert_called_once_with({'symbol': 'BTC-USDT', 'orderID': 'b'})


def test_skip_existing_and_ambiguous_writes(sdk):
    api = sdk.session_auth
    api.get_open_orders.return_value = [pending('a')]
    assert sdk.open_buy_skip_existing('BTCUSDT', 1, 1, 10.01) == sdk.skip_message
    api.create_order.assert_not_called()
    api.get_open_orders.return_value = []
    api.create_order.side_effect = requests.Timeout()
    assert sdk.open_buy_skip_existing('BTCUSDT', 1, 1, 10, 'my-id') == sdk.error_message
    assert api.create_order.call_count == 1
    assert api.create_order.call_args.args[0]['clOrderID'] == 'my-id'


def test_cancel_failure_blocks_replacement(sdk):
    api = sdk.session_auth
    api.get_open_orders.return_value = [pending('a'), pending('b')]
    api.cancel_order.return_value = [{'status': 17}]
    sdk.open_buy_skip_existing('BTCUSDT', 1, 1, 11)
    assert api.cancel_order.call_count == 1
    api.create_order.assert_not_called()


def test_order_query_and_units(sdk):
    api = sdk.session_auth
    row = dict(pending('abc'), status=2)
    api.create_order.return_value = [row]
    assert sdk.place_order('BTCUSDT', 0.02, 51000, 'BUY', client_oid='mine') == [row]
    order = api.create_order.call_args.args[0]
    assert order['symbol'] == 'BTC-USDT' and order['size'] == 0.02 and order['price'] == 51000
    assert sdk.place_order('BTCUSDT', 0.02, None, 'BUY', order_type='market') == sdk.skip_message
    assert api.create_order.call_count == 1
    api.get_order.return_value = row
    assert sdk.get_order('BTCUSDT', 'abc') == row
    assert sdk.get_order('ETHUSDT', 'abc') == sdk.error_message
    assert sdk.get_history_orders('BTCUSDT') == sdk.skip_message
    assert sdk.batch_place_orders('BTCUSDT', []) == sdk.skip_message


def test_stale_range_does_not_replace_last_or_book(sdk):
    feed(sdk, [dict(BTC, high24Hr=50000, low24Hr=50000, size=0, volume=0)])
    rec, = sdk.get_tickers_normalize()
    assert rec['lowPrice'] == rec['highPrice'] == 0
    assert rec['lastPrice'] == 51000 and rec['bidPrice'] == 50999


def test_wallet_cache_and_prefixed_valuation(sdk):
    sdk.redis_cache = Mock()
    sdk.api_key = 'dummy-key'
    sdk.session_auth.get_account_info.return_value = [
        {'currency': 'USDT', 'total': '10', 'available': 8},
        {'currency': 'HTX', 'total': 5000, 'available': 3000}]
    feed(sdk, [dict(BTC, base='HTX', symbol='K_HTX-USDT', highestBid=2, lowestAsk=3)])
    assert sdk.get_balance('usdt', 0) == (10, 8)
    assert sdk.redis_cache.save_data.call_args.args[2] == sdk._user_key()
    assert sdk.api_key not in repr(sdk.redis_cache.mock_calls)
    assert sdk.total_assets() == (20, 8, {'USDT': [10, 8, 2], 'HTX': [10, 3000, 2000]})
    assert sdk.scraping.get.call_count == 1


def test_private_trade_history_exact_market_and_window(sdk):
    api = sdk.session_auth
    api.get_trade_history.return_value = [{'symbol': 'BTC-USDT', 'tradeId': 't1'}]
    assert sdk.get_my_trades('BTCUSDT', 1798701960, 1798702020, limit=3) == api.get_trade_history.return_value
    api.get_trade_history.assert_called_once_with({'symbol': 'BTC-USDT', 'count': 3, 'isMatchSymbol': 'true',
                                                   'startTime': 1798701960000, 'endTime': 1798702020000})
    assert sdk.get_my_trades('BTCUSDT', 1798701960, 1799702020) == sdk.skip_message
    assert api.get_trade_history.call_count == 1


def test_reject_ambiguous_acknowledgements_and_missing_side(sdk):
    api = sdk.session_auth
    for ack in ([dict(pending('a'), status=17)], [dict(pending('a'), status=2, clOrderID='other')],
                [dict(pending('a'), status=2, side='SELL')], [], None):
        api.create_order.return_value = ack
        assert sdk.place_order('BTCUSDT', 0.01, 50000, 'BUY', client_oid='mine') == sdk.error_message
    assert api.create_order.call_count == 5


def test_stop_after_partial_fill(sdk):
    api = sdk.session_auth
    api.get_open_orders.return_value = [pending('a')]
    api.cancel_order.return_value = [dict(pending('a'), status=6, totalFilledBaseSize=0.2)]
    assert sdk.open_buy_skip_existing('BTCUSDT', 1, 1, 9.9) == sdk.skip_message
    api.create_order.assert_not_called()


def test_order_steps_checked_before_cancel(sdk):
    feed(sdk, [dict(BTC, minPriceIncrement=0.05)])
    sdk.load_symbols()
    assert sdk.open_buy_skip_existing('BTCUSDT', 1, 2, 10.03) == sdk.skip_message
    assert sdk.place_order('BTCUSDT', 0.00001, 10, 'BUY') == sdk.skip_message
    assert sdk.place_order('BTCUSDT', 101, 10, 'SELL') == sdk.skip_message
    assert sdk.place_order('BTCUSDT', None, 100, 'BUY', order_type='market') == sdk.skip_message
    assert not sdk.session_auth.mock_calls
    sell = dict(pending('a', 'SELL'), status=4)
    sdk.session_auth.create_order.return_value = [sell]
    assert sdk.place_order('BTCUSDT', 1, None, 'sell', 'market', client_oid='mine') == [sell]
    assert 'price' not in sdk.session_auth.create_order.call_args.args[0]
