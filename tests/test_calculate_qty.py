"""Offline regressions for ``Base.calculate_qty``.

The helper turns a USD notional into the quantity a venue's ``place_order``
expects. Every case here is hand-built metadata — no SDK is constructed and
no network call is made. The point of the file is the two things a naive
one-formula implementation gets wrong:

* unit venues want base coins, contract venues want venue contracts, and the
  face value lives under a different key per venue;
* the quantity must be floored, never rounded up, or the order overspends
  the requested budget.
"""

from __future__ import annotations

import pytest

from nexrade.sdk.base import Base


class DummySdk(Base):
    """A Base subclass with all the metadata a sizing call needs."""

    EXCHANGE_INFO = {'quantity_type': 'unit', 'contract_size_field': None}

    def __init__(self):
        super().__init__()
        self._price = 0.0

    def get_price(self, symbol):
        return self._price

    def reformat_symbol(self, symbol):
        return symbol


class LazySdk(DummySdk):
    """No precision cached yet; ``load_symbols`` fetches it on demand."""

    def __init__(self, details):
        super().__init__()
        self._details = details

    def get_precision(self, *args, **kwargs):
        return dict(self._details)


def make_sdk(details, *, quantity_type='unit', face_field=None, price=0.0):
    sdk = DummySdk()
    sdk.symbol_details = details
    sdk.EXCHANGE_INFO = {'quantity_type': quantity_type,
                         'contract_size_field': face_field}
    sdk._price = price
    return sdk


def make_contract(details, *, face_field, price=0.0):
    return make_sdk(details, quantity_type='contract',
                    face_field=face_field, price=price)


def make_price_per_contract(details, *, face_field='contractSize', price=0.0):
    """A contract venue whose quote is already dollars per contract."""
    sdk = make_contract(details, face_field=face_field, price=price)
    sdk.EXCHANGE_INFO = {'quantity_type': 'contract',
                         'contract_size_field': face_field,
                         'price_per_contract': True}
    return sdk


# ── unit-sized venues ─────────────────────────────────────────────────────

def test_unit_quantity_is_base_coins():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, 'minQty': 0.001,
                                'minTradeUSDT': 5.0}}, price=100.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['quantityType'] == 'unit'
    assert got['orderQty'] == pytest.approx(0.1)
    assert got['baseQty'] == pytest.approx(0.1)
    assert got['notional'] == pytest.approx(10.0)
    assert got['qtyStep'] == pytest.approx(0.001)
    assert got['contractSize'] is None


def test_quantity_is_floored_never_rounded_up():
    """$10 at a 0.3 step is 33 steps (9.9), never 34 (10.2)."""
    sdk = make_sdk({'ABCUSDT': {'qtyStep': 0.3, 'minQty': 0.3}}, price=1.0)
    got = sdk.calculate_qty('ABCUSDT', 10.0)
    assert got['orderQty'] == pytest.approx(9.9)
    assert got['notional'] <= 10.0


def test_exact_budget_boundary_is_allowed_and_never_exceeded():
    sdk = make_sdk({'ABCUSDT': {'qtyStep': 0.1, 'minQty': 0.1}}, price=0.1)
    got = sdk.calculate_qty('ABCUSDT', 1.0)
    assert got['orderQty'] == pytest.approx(10.0)
    assert got['notional'] <= 1.0


@pytest.mark.parametrize('entry,kind,price,budget,expected_qty', [
    # 3 * 1.1 == 3.3000000000000003 in float arithmetic while the exact
    # product IS the budget: three steps fit and must not drop to two.
    ({'qtyStep': 1.0}, 'unit', 1.1, 3.3, 3.0),
    ({'qtyStep': 0.1}, 'unit', 1.0, 0.3, 0.3),
    # One contract costs 6.4 exactly (0.0001 BTC at 64,000); three are the
    # 19.2 budget exactly, and 0.0003 * 64000 == 19.200000000000003 in float.
    ({'ctVal': 0.0001, 'minStepQty': 1.0}, 'contract', 64000.0, 19.2, 3.0),
])
def test_exact_boundary_survives_float_representation(entry, kind, price,
                                                      budget, expected_qty):
    """A budget that is an exact multiple of one step keeps its last step.

    The result used to be shaped in float after the exact floor, so the
    last step's notional came back a few ulps above the budget and the
    overspend guard dropped it -- a third of the order, or ``None`` when
    the budget was exactly one step.
    """
    sdk = make_sdk({'ABCUSDT': entry}, quantity_type=kind,
                   face_field='ctVal' if kind == 'contract' else None,
                   price=price)
    got = sdk.calculate_qty('ABCUSDT', budget)
    assert got is not None
    assert got['orderQty'] == pytest.approx(expected_qty)
    assert got['notional'] <= budget
    assert got['notional'] == pytest.approx(budget)


def test_order_qty_is_the_clean_decimal_not_an_ulp_neighbour():
    """``0.1 * 3`` is ``0.30000000000000004`` in float; the exact product
    is ``0.3``. A caller that stringifies ``orderQty`` must not send the
    ulp neighbour to a venue that rejects excess precision."""
    sdk = make_sdk({'ABCUSDT': {'qtyStep': 0.1}}, price=1.0)
    got = sdk.calculate_qty('ABCUSDT', 0.31)
    assert got is not None
    assert str(got['orderQty']) == '0.3'
    assert str(got['notional']) == '0.3'


def test_qty_step_wins_over_missing_min_step():
    """Bybit publishes `qtyStep` and no `minStepQty` at all."""
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, 'minQty': 0.001,
                                'qtyPrecision': 3}}, price=50.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['orderQty'] == pytest.approx(0.2)


def test_precision_count_is_the_last_resort_step():
    sdk = make_sdk({'BTCUSDT': {'qtyPrecision': 3, 'minQty': 0.001}},
                   price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0)['orderQty'] == pytest.approx(0.1)


def test_minimum_base_quantity_is_enforced():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, 'minQty': 1.0}},
                   price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_minimum_notional_is_enforced():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, 'minTradeUSDT': 100.0}},
                   price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


@pytest.mark.parametrize('key,value', [
    ('minTradeUSDT', 0.0001),
    ('mintradeUSDT', 0.0001),   # Binance spot's field is base quantity
])
def test_small_usdt_named_floor_is_not_treated_as_dollars(key, value):
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, key: value}}, price=100.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got is not None and got['notional'] == pytest.approx(10.0)


def test_spot_sdk_without_quantity_type_is_unit_sized():
    sdk = DummySdk()
    sdk.symbol_details = {'BTCUSDT': {'qtyStep': 0.00001, 'minQty': 0.00001}}
    sdk.EXCHANGE_INFO = {}
    got = sdk.calculate_qty('BTCUSDT', 10.0, price=100.0)
    assert got['quantityType'] == 'unit'
    assert got['orderQty'] == pytest.approx(0.1)


# ── contract-sized venues ────────────────────────────────────────────────

def test_gate_style_face_is_also_the_min_step():
    """Gate/Aden publish `minStepQty == sizeMultiplier == face`.

    That makes the real step one whole contract, not the face value.
    """
    sdk = make_contract({'BTCUSDT': {
        'minStepQty': 0.0001, 'sizeMultiplier': 0.0001,
        'orderSizeMin': 1.0, 'qtyPrecision': 4,
    }}, face_field='sizeMultiplier', price=100000.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['quantityType'] == 'contract'
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['contractSize'] == pytest.approx(0.0001)
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['baseQty'] == pytest.approx(0.0001)
    assert got['notional'] == pytest.approx(10.0)


def test_okx_style_contract_step_and_face():
    """OKX: face `ctVal`, step `lotSz` in `minStepQty`, min `minSz`."""
    sdk = make_contract({'BTCUSDT': {
        'ctVal': 0.01, 'minStepQty': 0.1, 'minSz': 0.1,
        'qtyPrecision': 1,
    }}, face_field='ctVal', price=3000.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['orderQty'] == pytest.approx(0.3)
    assert got['baseQty'] == pytest.approx(0.003)
    assert got['notional'] == pytest.approx(9.0)


def test_kucoin_style_real_step_is_lot_size_not_min_step_qty():
    """KuCoin reuses `minStepQty` for the face; `lotSize` is the step."""
    sdk = make_contract({'BTCUSDT': {
        'minStepQty': 0.001, 'lotSize': 1.0, 'sizeMultiplier': 0.001,
        'qtyPrecision': 3,
    }}, face_field='sizeMultiplier', price=10000.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['notional'] == pytest.approx(10.0)


def test_kraken_style_qty_step_wins():
    sdk = make_contract({'XBTUSD': {
        'contractSize': 2.0, 'qtyStep': 0.5, 'minStepQty': 0.0001,
    }}, face_field='contractSize', price=10.0)
    got = sdk.calculate_qty('XBTUSD', 20.0)
    assert got['qtyStep'] == pytest.approx(0.5)
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['baseQty'] == pytest.approx(2.0)
    assert got['notional'] == pytest.approx(20.0)


def test_coinw_style_face_under_its_own_key():
    sdk = make_contract({'DOGEUSDT': {
        'oneLotSize': 1000.0, 'minStepQty': 1.0, 'minQty': 1.0,
        'qtyPrecision': 0,
    }}, face_field='oneLotSize', price=0.001)
    got = sdk.calculate_qty('DOGEUSDT', 10.0)
    assert got['orderQty'] == pytest.approx(10.0)
    assert got['baseQty'] == pytest.approx(10000.0)
    assert got['notional'] == pytest.approx(10.0)


def test_contract_minimum_is_read_in_contracts():
    sdk = make_contract({'BTCUSDT': {
        'ctVal': 0.01, 'minStepQty': 0.1, 'minSz': 5.0,
    }}, face_field='ctVal', price=3000.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_contract_minimum_defaults_to_the_step():
    """HTX/KuCoin publish no explicit minimum; one lot is the floor."""
    sdk = make_contract({'BTCUSDT': {
        'contractSize': 0.001, 'minStepQty': 1.0,
    }}, face_field='contractSize', price=100000.0)
    # One lot alone costs $100, above the $10 budget.
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_base_denominated_min_notional_does_not_reject_a_contract_order():
    """Blofin publishes `mintradeUSDT` as ctVal * minSize (base units).

    Comparing that number to a USD budget would reject a valid $10 order.
    """
    sdk = make_contract({'SHIBUSDT': {
        'ctVal': 1000000.0, 'minStepQty': 1.0, 'minSize': 1.0,
        'mintradeUSDT': 1000000.0,   # base units, not dollars
    }}, face_field='ctVal', price=0.00001)
    got = sdk.calculate_qty('SHIBUSDT', 10.0)
    assert got is not None
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['notional'] == pytest.approx(10.0)


def test_missing_contract_face_fails_closed():
    sdk = make_contract({'BTCUSDT': {'minStepQty': 1.0}},
                        face_field='ctVal', price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


# ── price-per-contract venues ────────────────────────────────────────────

def test_price_per_contract_venue_prices_each_contract_in_dollars():
    """Kalshi quotes $ per contract (``6.48`` for a 0.0001 BTC contract).

    A $10 budget buys ONE contract, not 15,570 of them, and the notional is
    the contract price. Multiplying the quote by the face again -- the
    base-quote convention every other contract venue uses -- would size the
    order 10,000x too large.
    """
    sdk = make_price_per_contract({'BTCUSDT': {
        'contractSize': 0.0001, 'minStepQty': 1.0, 'qtyPrecision': 0,
    }}, price=6.4802)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['quantityType'] == 'contract'
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['contractSize'] == pytest.approx(0.0001)
    assert got['orderQty'] == pytest.approx(1.0)
    assert got['baseQty'] == pytest.approx(0.0001)
    assert got['notional'] == pytest.approx(6.4802)


def test_price_per_contract_still_floors_to_the_budget():
    """$19 at $6.4802 is two contracts ($12.9604), never three ($19.4406)."""
    sdk = make_price_per_contract({'BTCUSDT': {
        'contractSize': 0.0001, 'minStepQty': 1.0,
    }}, price=6.4802)
    got = sdk.calculate_qty('BTCUSDT', 19.0)
    assert got['orderQty'] == pytest.approx(2.0)
    assert got['notional'] == pytest.approx(12.9604)
    assert got['notional'] <= 19.0


def test_price_per_contract_flag_is_ignored_on_a_unit_venue():
    """A stale flag must not turn base coins into contracts."""
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=100.0)
    sdk.EXCHANGE_INFO = {'quantity_type': 'unit',
                         'contract_size_field': None,
                         'price_per_contract': True}
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['quantityType'] == 'unit'
    assert got['orderQty'] == pytest.approx(0.1)
    assert got['notional'] == pytest.approx(10.0)


# ── base-unit floors and bare-asset lookup ───────────────────────────────

def test_mintrade_qty_floor_is_enforced_in_base_units():
    """Lighter publishes its base minimum under `mintradeQty`."""
    sdk = make_sdk({'ABCUSDT': {'qtyStep': 0.1, 'mintradeQty': 5.0}},
                   price=1.0)
    assert sdk.calculate_qty('ABCUSDT', 3.0) is None
    got = sdk.calculate_qty('ABCUSDT', 10.0)
    assert got is not None and got['baseQty'] == pytest.approx(10.0)


def test_unified_pair_resolves_a_bare_asset_precision_key():
    """Hyperliquid keys precision by asset (`BTC`); callers pass `BTCUSDT`."""
    sdk = make_sdk({'BTC': {'qtyStep': 0.00001}}, price=100000.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got is not None
    assert got['orderQty'] == pytest.approx(0.0001)
    assert got['notional'] <= 10.0


def test_bare_asset_symbol_is_not_stripped_further():
    sdk = make_sdk({'BTC': {'qtyStep': 0.001}}, price=100.0)
    assert sdk.calculate_qty('BTC', 10.0)['orderQty'] == pytest.approx(0.1)


# ── lookup, price and input guards ───────────────────────────────────────

def test_negative_precision_count_means_a_larger_step():
    """WeeX reports `quantityPrecision: -2` for DOGE: multiples of 100.

    The record also carries the derived `minStepQty`, but the signed count
    alone must be enough — that is the fallback the helper uses.
    """
    sdk = make_sdk({'DOGEUSDT': {'qtyPrecision': -2}}, price=0.1)
    got = sdk.calculate_qty('DOGEUSDT', 10.0)
    assert got['qtyPrecision'] == -2
    assert got['qtyStep'] == pytest.approx(100.0)
    assert got['orderQty'] == pytest.approx(100.0)


def test_toobit_style_face_and_step_are_separate_fields():
    """Toobit: face `contractMultiplier`, step `minStepQty` (contracts).

    `sizeMultiplier` mirrors the step here, so reading it as the face would
    divide by the wrong number.
    """
    sdk = make_contract({'BTCUSDT': {
        'contractMultiplier': 0.001, 'minStepQty': 1.0,
        'sizeMultiplier': 1.0, 'minQty': 1.0, 'qtyPrecision': 0,
    }}, face_field='contractMultiplier', price=1000.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got['qtyStep'] == pytest.approx(1.0)
    assert got['contractSize'] == pytest.approx(0.001)
    assert got['orderQty'] == pytest.approx(10.0)
    assert got['notional'] == pytest.approx(10.0)


def test_unknown_symbol_returns_none():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=100.0)
    assert sdk.calculate_qty('NOPEUSDT', 10.0) is None


def test_detail_keys_are_matched_without_separators():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=100.0)
    got = sdk.calculate_qty('btc_usdt', 10.0)
    assert got is not None and got['orderQty'] == pytest.approx(0.1)


def test_precision_is_loaded_lazily():
    sdk = LazySdk({'BTCUSDT': {'qtyStep': 0.001}})
    sdk._price = 100.0
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert got is not None and got['orderQty'] == pytest.approx(0.1)


def test_price_is_fetched_when_omitted():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0)['orderQty'] == pytest.approx(0.1)


def test_failed_price_fetch_returns_none():
    """`get_price`'s failure sentinel is 0, which must not become a price."""
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=0.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


@pytest.mark.parametrize('usd,price', [
    (0.0, 100.0), (-5.0, 100.0), (10.0, 0.0), (10.0, -1.0),
])
def test_non_positive_inputs_return_none(usd, price):
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=price)
    assert sdk.calculate_qty('BTCUSDT', usd) is None


def test_budget_below_one_step_returns_none():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001}}, price=100000.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_garbage_metadata_never_raises():
    sdk = make_sdk({'BTCUSDT': {
        'qtyStep': 'not-a-number', 'minStepQty': None,
        'qtyPrecision': 'x', 'minQty': {}, 'minTradeUSDT': [],
    }}, price=100.0)
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_missing_precision_map_never_raises():
    sdk = DummySdk()
    sdk._price = 100.0
    assert sdk.calculate_qty('BTCUSDT', 10.0) is None


def test_result_reports_the_full_sizing_context():
    sdk = make_sdk({'BTCUSDT': {'qtyStep': 0.001, 'pricePrecision': 2,
                                'qtyPrecision': 3}}, price=100.0)
    got = sdk.calculate_qty('BTCUSDT', 10.0)
    assert set(got) == {
        'symbol', 'price', 'orderQty', 'baseQty', 'notional',
        'quantityType', 'qtyStep', 'contractSize',
        'pricePrecision', 'qtyPrecision',
    }
    assert got['symbol'] == 'BTCUSDT'
    assert got['pricePrecision'] == 2
    assert got['qtyPrecision'] == 3
