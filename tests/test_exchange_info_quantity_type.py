"""Every futures SDK declares the unit of its order-size parameter.

`place_order(symbol, size, ...)` means "send `size` base coins" on one venue
and "send `size` contracts" on another. The unit is not derivable from the
precision record (``sizeMultiplier`` is a step on some venues and base units
per contract on others), so each SDK states it in ``EXCHANGE_INFO``:

    'quantity_type': 'unit'      # 0.001 BTC
    'quantity_type': 'contract'  # 1 = one venue contract/lot

Offline: no exchange call is made; every futures SDK module is imported and
its EXCHANGE_INFO inspected.
"""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import nexrade.sdk.future as futures_pkg

# Venues whose `place_order` wire size is a contract/lot count. The rest of
# the futures SDKs are base-asset ('unit'). Pinned so a refactor that flips a
# venue's wire unit has to update this list deliberately.
CONTRACT_VENUES = {
    'aden', 'bitmart', 'bitrue', 'blofin', 'btse', 'coinw', 'cryptocom', 'deepcoin',
    'gate', 'gateperpdex', 'hotcoin', 'htx', 'kalshi', 'kraken', 'kucoin',
    'mexc', 'okx', 'poloniex', 'toobit', 'xt',
}

# symbol_details key holding base-asset units per contract, per contract
# venue.
CONTRACT_SIZE_FIELDS = {
    'aden': 'sizeMultiplier',
    'bitmart': 'contractSize',
    'bitrue': 'sizeMultiplier',
    'blofin': 'contractValue',
    'btse': 'contractSize',
    'coinw': 'oneLotSize',
    'cryptocom': 'sizeMultiplier',
    'deepcoin': 'ctVal',
    'gate': 'sizeMultiplier',
    'gateperpdex': 'sizeMultiplier',
    'hotcoin': 'unitAmount',
    'htx': 'sizeMultiplier',
    'kalshi': 'contractSize',
    'kraken': 'contractSize',
    'kucoin': 'sizeMultiplier',
    'mexc': 'sizeMultiplier',
    'okx': 'ctVal',
    'poloniex': 'sizeMultiplier',
    'toobit': 'contractMultiplier',
    'xt': 'sizeMultiplier',
}

# Aggregator, not a venue.
_SKIP = {'nexrade', '__init__'}


def quantity_types():
    out = {}
    for module_info in pkgutil.iter_modules(futures_pkg.__path__):
        name = module_info.name
        if name in _SKIP:
            continue
        module = importlib.import_module(f'nexrade.sdk.future.{name}')
        info = getattr(module, 'EXCHANGE_INFO', None)
        assert isinstance(info, dict), f'{name} has no EXCHANGE_INFO dict'
        assert 'quantity_type' in info, f'{name} does not declare quantity_type'
        out[name] = info
    return out


def test_every_future_sdk_declares_a_known_unit():
    infos = quantity_types()
    assert len(infos) > 30
    bad = {name: info.get('quantity_type') for name, info in infos.items()
           if info.get('quantity_type') not in ('unit', 'contract')}
    assert bad == {}, f'unknown quantity_type values: {bad}'


def test_contract_venues_are_the_pinned_set():
    infos = quantity_types()
    contracts = {name for name, info in infos.items()
                 if info['quantity_type'] == 'contract'}
    assert contracts == CONTRACT_VENUES
    units = {name for name, info in infos.items()
             if info['quantity_type'] == 'unit'}
    assert not (units & CONTRACT_VENUES)


def test_contract_size_field_is_declared():
    infos = quantity_types()
    for name, info in infos.items():
        assert 'contract_size_field' in info, f'{name} lacks contract_size_field'
        field = info['contract_size_field']
        if info['quantity_type'] == 'unit':
            assert field is None, f'{name} is unit-sized but names {field!r}'
        else:
            assert field == CONTRACT_SIZE_FIELDS[name], (
                f'{name} contract_size_field drifted: {field!r}')
    # Spot-check the venues that do not use sizeMultiplier for the face.
    assert infos['okx']['contract_size_field'] == 'ctVal'
    assert infos['kalshi']['contract_size_field'] == 'contractSize'
    assert infos['coinw']['contract_size_field'] == 'oneLotSize'
    assert infos['blofin']['contract_size_field'] == 'contractValue'
    # Kraken publishes `contractSize` per instrument and its order wire size
    # is a contract count, so the face value is a direct field.
    assert infos['kraken']['contract_size_field'] == 'contractSize'


def test_only_price_per_contract_venues_declare_the_flag():
    """Kalshi is the one venue whose quote is dollars per contract."""
    infos = quantity_types()
    flagged = {name for name, info in infos.items()
               if info.get('price_per_contract')}
    assert flagged == {'kalshi'}
    for name in flagged:
        assert infos[name]['quantity_type'] == 'contract', (
            f'{name} declares price_per_contract but is unit-sized')


def test_known_venues_match_the_order_wire():
    infos = quantity_types()
    # Spot-check one of each family that bots size against.
    assert infos['binance']['quantity_type'] == 'unit'
    assert infos['bybit']['quantity_type'] == 'unit'
    assert infos['bitget']['quantity_type'] == 'unit'
    assert infos['okx']['quantity_type'] == 'contract'
    assert infos['gate']['quantity_type'] == 'contract'
    assert infos['kucoin']['quantity_type'] == 'contract'
    assert infos['htx']['quantity_type'] == 'contract'
    assert infos['mexc']['quantity_type'] == 'contract'
    assert infos['hyperliquid']['quantity_type'] == 'unit'


def test_every_sdk_instance_carries_its_declaration():
    """``calculate_qty`` reads ``EXCHANGE_INFO`` off the *instance*.

    The declaration above is module-level; each SDK copies it onto the
    instance in ``__init__``. A new SDK that forgets that assignment would
    still pass every declaration test while ``calculate_qty`` silently
    sized it as ``'unit'`` -- off by the contract face on a contract venue.
    Constructing every SDK offline is cheap (no network in ``__init__``).
    """
    infos = quantity_types()
    checked = 0
    for name, info in infos.items():
        module = importlib.import_module(f'nexrade.sdk.future.{name}')
        cls = next(
            (attr for attr in vars(module).values()
             if isinstance(attr, type) and attr.__module__ == module.__name__
             and attr.__name__.endswith('FutureSdk')),
            None,
        )
        assert cls is not None, f'{name} exposes no *FutureSdk class'
        sdk = cls({'is_show_error': False, 'timeout': 15})
        assert sdk.EXCHANGE_INFO['quantity_type'] == info['quantity_type'], (
            f'{name} instance does not carry the declared quantity_type')
        assert sdk.EXCHANGE_INFO['contract_size_field'] == info['contract_size_field'], name
        checked += 1
    assert checked == len(infos)
