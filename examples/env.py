"""
Credential configuration template for nexrade.

This file is read by nexrade's Spot and Futures aggregators via the
``BOT_ACCOUNT`` environment variable. Each key in ``config_account`` is an
account identifier that the aggregator resolves via the ``account_map``
config (e.g. ``account_map={"prefix": "_MAIN"}`` maps the
``EXCHANGE.upper() + "_MAIN"`` env key to the named exchange).

SECURITY:
    The values in this file MUST be empty strings or ``None``. The
    pre-commit hook (``.git/hooks/pre-commit``) blocks any commit that
    contains non-empty ``API_KEY`` or ``API_SECRET`` values. This is a
    safety net so users do not accidentally commit real exchange
    credentials to a public repository.

    To use nexrade with real credentials:
        1. Copy this file to a location outside the repo (e.g.
           ``~/.config/nexrade/env.py``)
        2. Fill in your real keys there
        3. Either source the file (``exec(open(env_path).read())``) or
           set the ``BOT_ACCOUNT`` environment variable manually
"""

import os
import json

# Credential configuration for nexrade
# Each key is an account identifier, referenced via account_map in Spot/Futures config
config_account = {
    'BYBIT_MAIN': {
        'API_KEY': '',
        'API_SECRET': '',
    },
    'BINANCE_MAIN': {
        'API_KEY': '',
        'API_SECRET': '',
    },
    # Add more exchanges as needed:
    # 'BINANCE_2':    {'API_KEY': '', 'API_SECRET': ''},
    # 'GATE_MAIN':    {'API_KEY': '', 'API_SECRET': ''},
    # 'OKX_MAIN':     {'API_KEY': '', 'API_SECRET': '', 'PASSPHRASE': ''},
    # 'KUCOIN_MAIN':  {'API_KEY': '', 'API_SECRET': '', 'PASSPHRASE': ''},
}

# Set BOT_ACCOUNT environment variable (used by nexrade.Spot and nexrade.Futures)
os.environ['BOT_ACCOUNT'] = json.dumps(config_account)