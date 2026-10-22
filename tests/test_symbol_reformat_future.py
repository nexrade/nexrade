"""
Symbol reformatting round-trip tests for futures SDKs.

Pure unit tests -- no network. Guards the exchange-native <-> canonical symbol
mapping, which is easy to break because a wrong mapping produces a *valid-looking
but non-existent* symbol: the exchange answers 200 with an empty payload rather
than an error, so the failure is silent.

Regression covered here: KuCoin lists Bitcoin as XBT, so canonical ``BTCUSDT``
must map to ``XBTUSDTM``. ``reformat_symbol`` used to only append the ``M``
suffix, yielding ``BTCUSDTM`` -- a contract that does not exist. Every public
BTC read (price, orderbook, trades, funding, klines) silently returned nothing.
The mapping has to be anchored to the base asset: ``AIXBTUSDT`` already contains
XBT, and in ``ETHBTCUSDT`` the BTC is the quote. Both are real contracts and
must pass through unchanged.
"""

import pytest

from nexrade.sdk.future.kucoin import KuCoinFutureSdk
from nexrade.sdk.future.kraken import KrakenFutureSdk
from nexrade.sdk.future.poloniex import PoloniexFutureSdk


@pytest.fixture(scope="module")
def kucoin():
    return KuCoinFutureSdk({'enable_cache': False})


@pytest.fixture(scope="module")
def kraken():
    return KrakenFutureSdk({'enable_cache': False})


@pytest.mark.parametrize("canonical,expected", [
    # Bitcoin is XBT on KuCoin.
    ('BTCUSDT',    'XBTUSDTM'),
    ('BTCUSDC',    'XBTUSDCM'),
    # Already exchange-native: idempotent.
    ('XBTUSDTM',   'XBTUSDTM'),
    ('XBTUSDCM',   'XBTUSDCM'),
    # Base already contains XBT -- must NOT be double-mapped.
    ('AIXBTUSDT',  'AIXBTUSDTM'),
    # BTC here is the QUOTE, not the base -- must NOT be mapped.
    ('ETHBTCUSDT', 'ETHBTCUSDTM'),
    # Unrelated symbols just get the M suffix.
    ('ETHUSDT',    'ETHUSDTM'),
    ('SOLUSDT',    'SOLUSDTM'),
])
def test_kucoin_reformat_symbol(kucoin, canonical, expected):
    assert kucoin.reformat_symbol(canonical) == expected


def test_kucoin_reformat_symbol_is_idempotent(kucoin):
    """Applying the mapping twice must not change the result."""
    for symbol in ('BTCUSDT', 'AIXBTUSDT', 'ETHBTCUSDT', 'ETHUSDT'):
        once = kucoin.reformat_symbol(symbol)
        assert kucoin.reformat_symbol(once) == once, symbol


def test_kucoin_reformat_symbol_empty(kucoin):
    assert kucoin.reformat_symbol('') == ''
    assert kucoin.reformat_symbol(None) is None


@pytest.mark.parametrize("canonical,expected", [
    ('BTCUSDT', 'PF_XBTUSD'),
    ('BTCUSD',  'PF_XBTUSD'),
    ('ETHUSDT', 'PF_ETHUSD'),
])
def test_kraken_reformat_symbol(kraken, canonical, expected):
    assert kraken.reformat_symbol(canonical) == expected


@pytest.mark.parametrize("native,expected", [
    ('PF_XBTUSD', 'BTCUSDT'),
    ('PF_ETHUSD', 'ETHUSDT'),
    ('PI_XBTUSD', 'BTCUSDT'),
    # /openpositions returns LOWERCASE symbols while tickers/instruments
    # return uppercase. An uppercase-anchored match silently passed these
    # through unconverted, so positions reported 'PFXBTUSD' instead of
    # 'BTCUSDT' and never matched anything cross-exchange.
    ('pf_xbtusd', 'BTCUSDT'),
    ('pi_xrpusd', 'XRPUSDT'),
    ('pf_ethusd', 'ETHUSDT'),
])
def test_kraken_unformat_symbol(kraken, native, expected):
    assert kraken.unformat_symbol(native) == expected


def test_kraken_symbol_round_trip(kraken):
    """canonical -> native -> canonical must be stable."""
    for canonical in ('BTCUSDT', 'ETHUSDT', 'SOLUSDT'):
        native = kraken.reformat_symbol(canonical)
        assert kraken.unformat_symbol(native) == canonical


@pytest.fixture(scope="module")
def poloniex():
    return PoloniexFutureSdk({'enable_cache': False})


@pytest.mark.parametrize("canonical,expected", [
    # Futures contracts carry the _PERP suffix.
    ('BTCUSDT',    'BTC_USDT_PERP'),
    ('ETHUSDC',    'ETH_USDC_PERP'),
    # Already-native: idempotent.
    ('BTC_USDT_PERP', 'BTC_USDT_PERP'),
    ('ETH_USDT_PERP', 'ETH_USDT_PERP'),
    ('1000PEPEUSDT', '1000PEPE_USDT_PERP'),
])
def test_poloniex_reformat_symbol(poloniex, canonical, expected):
    assert poloniex.reformat_symbol(canonical) == expected


def test_poloniex_reformat_symbol_is_idempotent(poloniex):
    """Applying the mapping twice must not change the result."""
    for symbol in ('BTCUSDT', 'ETHUSDT', '1000PEPEUSDT'):
        once = poloniex.reformat_symbol(symbol)
        assert poloniex.reformat_symbol(once) == once, symbol


def test_poloniex_reformat_symbol_empty(poloniex):
    assert poloniex.reformat_symbol('') == ''
    assert poloniex.reformat_symbol(None) is None


def test_poloniex_ticker_symbols_are_canonical(poloniex):
    """``clean_symbol`` alone would yield BTCUSDTPERP; unified schema wants
    BTCUSDT so cross-exchange lookups match. Live call — skips offline."""
    rows = poloniex.get_tickers_normalize()
    if not isinstance(rows, list) or not rows:
        import pytest
        pytest.skip("poloniex tickers unavailable")
    syms = {r['symbol'] for r in rows}
    for s in syms:
        assert '_PERP' not in s and '_' not in s, s
    assert 'BTCUSDT' in syms
