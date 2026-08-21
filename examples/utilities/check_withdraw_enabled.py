"""
Check whether withdrawals are enabled for a coin on an exchange.

Uses each spot SDK's get_currencies endpoint.

Supported exchanges
-------------------
- htx      : public -> data[].chains[].withdrawStatus == 'allowed'
- bybit    : AUTH   -> result.rows[].chains[].withdrawable == true
- binance  : AUTH   -> networkList[].withdrawEnable == true
- mexc     : AUTH   -> networkList[].withdrawEnable == true (Binance-style)
- okx      : AUTH   -> data[].chains[].canWithdraw == true (chain 'USDT-ERC20')
- bitget   : public -> data[].chains[].withdrawable == 'true'
- kucoin   : public -> data[].chains[].isWithdrawEnabled == true
- coinex   : public -> data[].chains[].withdraw_enabled == true
- gate     : public -> list[].chains[].withdraw_disabled == false (inverted flags)
- bitfinex : public -> get_currencies joins tx:method + tx:status maps;
                       withdraw_enabled per method (note USDT is 'UST';
                       chains are method names like 'TETHERUSDTSOL')
- coinbase : public -> list[].supported_networks[].status == 'online'
                       (currency-level status must also be 'online')
- bitrue   : public -> coins[].chainDetail[].enableWithdraw == true
- lbank    : public -> withdrawConfigs data[].canWithDraw == true (flat per-chain list)
- bingx    : public -> no withdraw-status API exists; listing check only
                       (coin listed as base/quote in a symbol -> True)
- poloniex : public -> walletWithdrawalState == 'ENABLED' (currency-level, no chains)
- xt       : public -> withdrawStatus == 1 (currency-level, chain ids only)
- cryptocom: AUTH   -> result.data[].networkList[].withdrawalEnabled == true

Usage
-----
    python examples/utilities/check_withdraw_enabled.py htx USDT
    python examples/utilities/check_withdraw_enabled.py bybit USDT trc20
    python examples/utilities/check_withdraw_enabled.py kucoin USDT TRC20 --verbose

Behavior
--------
- network=None  -> True if ANY chain has withdrawal enabled
- network given -> True only if that specific chain has withdrawal enabled
- Coin not found in the response (or API error) -> True (fail-open default)
- Coin found but the requested network has no chain entry -> False
- Bitfinex: coin absent from the tx-method map -> False (no way to withdraw it)

Exit code: 0 = withdrawal enabled, 1 = disabled.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import nexrade

# Exchanges whose currency endpoint requires API credentials
AUTH_REQUIRED = {'binance', 'bybit', 'mexc', 'okx', 'cryptocom'}

# Extra network-name variants tried in addition to the raw name
# (Binance/MEXC say 'TRX'/'ETH'/'BSC', Crypto.com says 'TRON', ...)
_NETWORK_ALIASES = {
    'trc20': ['trx', 'tron'],
    'erc20': ['eth'],
    'bep20': ['bsc'],
    'polygon': ['matic'],
}

# Bitfinex internal currency names (USDT is listed as 'UST')
_BITFINEX_ALIASES = {'usdt': 'ust'}


def _resolve_sdk(exchange):
    """Build a spot SDK instance from an exchange name."""
    spot = nexrade.Spot({'exchanges': [exchange], 'is_show_error': False})
    sdk = spot.get(exchange)
    if sdk is None:
        raise ValueError(f"exchange '{exchange}' could not be loaded")
    return sdk


def _truthy(value):
    """Bybit/KuCoin return booleans, Bitget 'true' strings; tolerate both."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ('true', '1', 'allowed')


def _iter_chains(sdk, coin):
    """Return [(chain_name, withdraw_enabled, deposit_label), ...] for the coin.

    Returns None when the coin is missing from the response or the API call
    failed — callers treat that as fail-open.
    """
    exchange = getattr(sdk, 'exchange', '').lower()
    coin = coin.lower()

    response = sdk.get_currencies(9999)

    # Binance-style list of {coin, networkList[]} (binance, mexc)
    if exchange in ('binance', 'mexc'):
        if not isinstance(response, list):
            return None  # error sentinel
        for item in response:
            if str(item.get('coin', '')).lower() == coin:
                return [
                    (
                        n.get('network', '?'),
                        _truthy(n.get('withdrawEnable')),
                        'allowed' if _truthy(n.get('depositEnable')) else 'prohibited',
                    )
                    for n in item.get('networkList', [])
                ]
        return None

    # Poloniex: list of single-key dicts {CODE: {...}} — currency-level state,
    # no per-chain entries ('blockchain' is the only network-ish field)
    if exchange == 'poloniex':
        if not isinstance(response, list):
            return None
        for item in response:
            info = item.get(coin.upper()) if isinstance(item, dict) else None
            if info is None:
                continue
            return [
                (
                    info.get('blockchain') or '?',
                    info.get('walletWithdrawalState') == 'ENABLED',
                    'allowed' if info.get('walletDepositState') == 'ENABLED' else 'prohibited',
                )
            ]
        return None

    # Gate: list of currency entries with inverted flags (withdraw_disabled)
    if exchange == 'gate':
        if not isinstance(response, list):
            return None
        for item in response:
            if str(item.get('currency', '')).lower() != coin:
                continue
            chains = item.get('chains') or []
            if not chains:  # fall back to the currency-level flag
                return [
                    (
                        '*',
                        not item.get('withdraw_disabled', False),
                        'allowed' if not item.get('deposit_disabled', False) else 'prohibited',
                    )
                ]
            return [
                (
                    c.get('name', '?'),
                    not c.get('withdraw_disabled', False),
                    'allowed' if not c.get('deposit_disabled', False) else 'prohibited',
                )
                for c in chains
            ]
        return None

    # Coinbase: list of {id, status, supported_networks: [{id, name, status}]}.
    # No separate deposit data — deposit column shows '?'.
    if exchange == 'coinbase':
        if not isinstance(response, list):
            return None
        for item in response:
            if str(item.get('id', '')).lower() != coin:
                continue
            currency_online = item.get('status') == 'online'
            return [
                (
                    n.get('id', '?'),
                    currency_online and n.get('status') == 'online',
                    '?',
                )
                for n in item.get('supported_networks', [])
            ]
        return None

    if not isinstance(response, dict):
        return None

    if exchange == 'bitfinex':
        # SDK joins pub:map:tx:method + pub:info:tx:status into
        # {CURRENCY: [{'method', 'deposit_enabled', 'withdraw_enabled'}, ...]}.
        # Coin absent from the map -> [] (caller turns that into False).
        if not response or 'msg' in response:
            return None  # error sentinel / empty -> fail open
        entries = (
            response.get(coin.upper())
            or response.get(_BITFINEX_ALIASES.get(coin, '').upper())
            or []
        )
        return [
            (
                e.get('method', '?'),
                _truthy(e.get('withdraw_enabled')),
                'allowed' if _truthy(e.get('deposit_enabled')) else 'prohibited',
            )
            for e in entries
        ]

    if exchange == 'bitrue':
        # exchangeInfo: coins[].coin + chainDetail[].enableWithdraw/enableDeposit
        for item in response.get('coins', []):
            if str(item.get('coin', '')).lower() == coin:
                return [
                    (
                        c.get('chain', '?'),
                        _truthy(c.get('enableWithdraw')),
                        'allowed' if _truthy(c.get('enableDeposit')) else 'prohibited',
                    )
                    for c in item.get('chainDetail', [])
                ]
        return None

    if exchange == 'bingx':
        # No public withdraw-status API — listing check only: coin present as
        # base or quote in data.symbols[] -> [('*', True, '?')], absent -> [].
        symbols = (response.get('data') or {}).get('symbols')
        if not isinstance(symbols, list):
            return None  # error sentinel / unexpected shape -> fail open
        upper = coin.upper()
        for item in symbols:
            if upper in str(item.get('symbol', '')).upper().split('-'):
                return [('*', True, '?')]
        return []

    if exchange == 'lbank':
        # Flat list of per-chain withdraw configs ({assetCode, chain, canWithDraw}).
        # Coin absent from the list -> [] (no way to withdraw it).
        data = response.get('data')
        if not isinstance(data, list):
            return None  # error sentinel -> fail open
        return [
            (
                e.get('chain', '?'),
                _truthy(e.get('canWithDraw')),
                '?',
            )
            for e in data
            if str(e.get('assetCode', '')).lower() == coin
        ]

    if exchange == 'bybit':
        for item in (response.get('result') or {}).get('rows', []):
            if str(item.get('coin', '')).lower() == coin:
                return [
                    (
                        c.get('chain', '?'),
                        _truthy(c.get('withdrawable')),
                        'allowed' if _truthy(c.get('depositable')) else 'prohibited',
                    )
                    for c in item.get('chains', [])
                ]
        return None

    if exchange == 'okx':
        for item in response.get('data', []):
            if str(item.get('ccy', '')).lower() == coin:
                return [
                    (
                        c.get('chain', '?'),  # 'USDT-ERC20' style
                        _truthy(c.get('canWithdraw')),
                        'allowed' if _truthy(c.get('canDep')) else 'prohibited',
                    )
                    for c in item.get('chains', [])
                ]
        return None

    if exchange == 'bitget':
        for item in response.get('data', []):
            if str(item.get('coin', '')).lower() == coin:
                return [
                    (
                        c.get('chain', '?'),
                        _truthy(c.get('withdrawable')),
                        'allowed' if _truthy(c.get('rechargeable')) else 'prohibited',
                    )
                    for c in item.get('chains', [])
                ]
        return None

    if exchange == 'kucoin':
        for item in response.get('data', []):
            if str(item.get('currency', '')).lower() == coin:
                return [
                    (
                        c.get('chainName', '?'),
                        _truthy(c.get('isWithdrawEnabled')),
                        'allowed' if _truthy(c.get('isDepositEnabled')) else 'prohibited',
                    )
                    for c in item.get('chains', [])
                ]
        return None

    if exchange == 'coinex':
        # data[] of {asset: {ccy, ...}, chains: [...]}
        for item in response.get('data', []):
            if str((item.get('asset') or {}).get('ccy', '')).lower() == coin:
                return [
                    (
                        c.get('chain', '?'),
                        _truthy(c.get('withdraw_enabled')),
                        'allowed' if _truthy(c.get('deposit_enabled')) else 'prohibited',
                    )
                    for c in item.get('chains', [])
                ]
        return None

    if exchange == 'xt':
        # result.currencies[] — currency-level withdrawStatus (1/0); the public
        # endpoint exposes only numeric chain ids, so one '*' entry is returned
        # that matches any network.
        for item in (response.get('result') or {}).get('currencies', []):
            if str(item.get('currency', '')).lower() == coin:
                return [
                    (
                        '*',
                        item.get('withdrawStatus') == 1,
                        'allowed' if item.get('depositStatus') == 1 else 'prohibited',
                    )
                ]
        return None

    if exchange == 'cryptocom':
        # result.data[].coin + networkList[] (private/get-currency-networks)
        for item in (response.get('result') or {}).get('data', []):
            if str(item.get('coin', '')).lower() == coin:
                return [
                    (
                        n.get('network', '?'),
                        _truthy(n.get('withdrawalEnabled', n.get('withdrawEnable'))),
                        'allowed'
                        if _truthy(n.get('depositEnabled', n.get('depositEnable')))
                        else 'prohibited',
                    )
                    for n in item.get('networkList', [])
                ]
        return None

    # HTX-style response (default)
    for item in response.get('data', []):
        if item.get('currency') == coin:
            return [
                (
                    c.get('chain', '?'),
                    c.get('withdrawStatus') == 'allowed',
                    c.get('depositStatus', '?'),
                )
                for c in item.get('chains', [])
            ]
    return None


def _match_chain(chain_name, network, coin):
    """Case-insensitive chain match: exact, network+coin (HTX 'trc20usdt'), or substring."""
    if chain_name == '*':  # currency-level exchange (xt) — matches any network
        return True
    chain_name = chain_name.lower()
    if chain_name == network or chain_name == f'{network}{coin}':
        return True
    return network in chain_name  # e.g. 'bsc' matches bybit 'BSC(BEP20)', 'erc20' matches okx 'USDT-ERC20'


def check_withdraw_enabled(exchange, coin, network=None):
    """Check if ANY chain has withdrawal enabled for the coin.

    exchange : spot SDK instance or an exchange name string
               ('htx', 'bybit', 'binance', 'mexc', 'okx', 'bitget', 'kucoin',
                'coinex', 'gate', 'bitfinex', 'coinbase', 'bitrue', 'lbank',
                'bingx', 'poloniex', 'xt', 'cryptocom')
    coin     : coin symbol, case-insensitive, e.g. 'USDT'
    network  : None -> True if ANY chain has withdrawal enabled
               str  -> True only if that chain has withdrawal enabled

    Returns True by default when the coin is not in the response or the API
    call fails (fail-open). Coin found but the requested network has no chain
    entry -> False (that network is not available for this coin).
    """
    sdk = _resolve_sdk(exchange) if isinstance(exchange, str) else exchange
    coin = coin.lower()

    variants = None
    if network:
        network = network.lower()
        variants = {network}
        variants.update(_NETWORK_ALIASES.get(network, []))  # try 'trc20', 'trx', 'tron', ...

    chains = _iter_chains(sdk, coin)
    if chains is None:
        return True  # no data / API error -> default True
    if not chains:
        return False  # coin explicitly absent from a valid listing (bitfinex)

    for chain_name, withdraw_ok, _deposit in chains:
        if variants is not None and not any(
            _match_chain(chain_name, v, coin) for v in variants
        ):
            continue
        if withdraw_ok:
            return True
    return False


def show_chain_status(sdk, coin):
    """Print the withdraw/deposit status of every chain for the coin."""
    chains = _iter_chains(sdk, coin)
    if chains is None:
        print(f"Coin {coin.upper()} not found "
              f"(or API error — {'/'.join(sorted(AUTH_REQUIRED))} need credentials)")
        return
    if not chains:
        print(f"Coin {coin.upper()} not listed on this exchange")
        return
    print(f"Chains for {coin.upper()}:")
    for chain_name, withdraw_ok, deposit in chains:
        label = '(currency-level)' if chain_name == '*' else chain_name
        print(
            f"  {label:20s} "
            f"withdraw={'allowed' if withdraw_ok else 'prohibited':10s} "
            f"deposit={deposit}"
        )


def main():
    parser = argparse.ArgumentParser(description="Check if withdrawals are enabled for a coin")
    parser.add_argument('exchange',
                        help="exchange name: htx, bybit, binance, mexc, okx, bitget, "
                             "kucoin, coinex, gate, bitfinex, coinbase, bitrue, lbank, "
                             "bingx, poloniex, xt, cryptocom")
    parser.add_argument('coin', help="coin symbol, e.g. USDT")
    parser.add_argument('network', nargs='?', default=None,
                        help="chain/network to check (default: any chain)")
    parser.add_argument('--verbose', '-v', action='store_true',
                        help="print status of every chain for the coin")
    args = parser.parse_args()

    name = args.exchange.lower().removesuffix('_spot')
    spot = nexrade.Spot({'exchanges': [name], 'is_show_error': False})
    sdk = spot.get(name)
    if sdk is None:
        print(f"exchange '{name}' could not be loaded")
        sys.exit(2)
    if name in AUTH_REQUIRED and not spot.is_auth(name):
        print(f"warning: {name} needs credentials in BOT_ACCOUNT "
              f"({name.upper()}_MAIN) — result will fail-open True")

    if args.verbose:
        show_chain_status(sdk, args.coin)
        print()

    enabled = check_withdraw_enabled(sdk, args.coin, args.network)
    scope = f"network {args.network}" if args.network else "any network"
    print(f"{name.upper()} {args.coin.upper()} withdraw enabled ({scope}): {enabled}")
    sys.exit(0 if enabled else 1)


if __name__ == "__main__":
    main()
