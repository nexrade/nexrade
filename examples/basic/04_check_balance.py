"""
Check Your Balance - Simple Account Check

The simplest authenticated example - just check your balance on an exchange.

Requirements:
- BOT_ACCOUNT env var with exchange credentials
- See examples/env.py for setup
"""

import nexrade


def main():
    print("=== Check Your Balance ===\n")

    # Option 1: Single exchange
    print("Option 1: Check balance on one exchange")

    binance = nexrade.Binance({
        'api_key': 'your_api_key',
        'secret': 'your_api_secret',
    })

    # Check USDT balance
    total, available = binance.get_balance("USDT")

    if total > 0:
        print(f"   USDT Balance: ${total:,.2f}")
        print(f"   Available: ${available:,.2f}")
    else:
        print("   [!] No balance or authentication failed")
        print("   [!] Make sure to set up BOT_ACCOUNT in env.py")

    print()

    # Option 2: Check balance on multiple exchanges
    print("Option 2: Check balance across all exchanges")

    spot = nexrade.Spot({
        'exchanges': ['binance', 'bybit', 'gate'],
        'account_map': {'prefix': '_MAIN'}  # Loads BINANCE_MAIN, BYBIT_MAIN, GATE_MAIN
    })

    # Get USDT balance from all authenticated exchanges
    balances = spot.all_balances("USDT")

    print("   USDT balances:")
    for exchange, balance in balances.items():
        total = balance.get('total', 0)
        available = balance.get('available', 0)
        if total > 0:
            print(f"   {exchange:10s}: ${total:>10,.2f} (available: ${available:>10,.2f})")

    print("\n[OK] Done!")


if __name__ == "__main__":
    main()
