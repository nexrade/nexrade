"""
Data Providers - CoinGecko and CoinMarketCap

nexrade includes built-in data provider SDKs for market research and analysis.
These are always available through the Spot aggregator or as standalone clients.

No trading credentials needed - only data provider API keys.
"""

import nexrade


def coingecko_examples():
    """CoinGecko - Free tier available, no API key required"""
    print("=== CoinGecko Examples ===\n")

    # Can use standalone or through Spot
    cg = nexrade.Coingecko({})

    # 1. Get trending coins
    print("1. Trending coins right now:")
    trending = cg.get_trending()
    if cg.is_success(trending):
        for i, coin in enumerate(trending[:5], 1):
            name = coin.get('name', 'Unknown')
            symbol = coin.get('symbol', '').upper()
            print(f"   {i}. {name} ({symbol})")
    print()

    # 2. Get price for a specific coin
    print("2. Current BTC price:")
    btc_price = cg.get_price("bitcoin")
    if btc_price > 0:
        print(f"   Bitcoin: ${btc_price:,.2f}")
    print()

    # 3. Market data for multiple coins
    print("3. Top 5 coins by market cap:")
    markets = cg.get_markets(limit=5, page=1)
    if cg.is_success(markets) and isinstance(markets, list):
        for coin in markets:
            # Encode to ASCII to avoid Windows encoding issues
            name = coin.get('name', 'Unknown').encode('ascii', 'ignore').decode('ascii')
            symbol = coin.get('symbol', '').upper().encode('ascii', 'ignore').decode('ascii')
            price = coin.get('price', 0)
            mcap = coin.get('market_cap', 0)
            rank = coin.get('rank', 0)
            print(f"   #{rank} {name:15s} ({symbol:5s}): ${price:>12,.2f}  |  MCap: ${mcap:>15,.0f}")
    print()


def coinmarketcap_examples():
    """CoinMarketCap - Requires API key (free tier available)"""
    print("=== CoinMarketCap Examples ===\n")

    # NOTE: Requires CMC_MAIN credentials in BOT_ACCOUNT env var
    # Example: {"CMC_MAIN": {"API_KEY": "your-coinmarketcap-api-key"}}

    try:
        # Access through Spot aggregator
        spot = nexrade.Spot({
            "exchanges": [],  # No trading exchanges needed
        })

        cmc = spot.coinmarketcap

        # 1. Global market metrics
        print("1. Global cryptocurrency market:")
        global_data = cmc.get_global_market()
        if cmc.is_success(global_data):
            data = global_data.get('data', {})
            total_mcap = data.get('total_market_cap', {}).get('usd', 0)
            btc_dominance = data.get('btc_dominance', 0)
            active_cryptos = data.get('active_cryptocurrencies', 0)

            print(f"   Total Market Cap: ${total_mcap:,.0f}")
            print(f"   Bitcoin Dominance: {btc_dominance:.2f}%")
            print(f"   Active Cryptocurrencies: {active_cryptos:,}")
        print()

        # 2. Latest listings
        print("2. Latest cryptocurrency listings:")
        latest = cmc.get_listings_latest(limit=5)
        if cmc.is_success(latest):
            for coin in latest.get('data', []):
                name = coin.get('name', 'Unknown')
                symbol = coin.get('symbol', '')
                price = coin.get('quote', {}).get('USD', {}).get('price', 0)
                print(f"   {name:20s} ({symbol:5s}): ${price:>12,.6f}")
        print()

    except Exception as e:
        print(f"   [!] CoinMarketCap requires API key in BOT_ACCOUNT")
        print(f"   [!] Add to env.py: {{'CMC_MAIN': {{'API_KEY': 'your-api-key'}}}}")
        print()


def main():
    print("=== nexrade Data Providers Demo ===\n")

    # CoinGecko examples (no auth required)
    coingecko_examples()

    # CoinMarketCap examples (auth required)
    coinmarketcap_examples()

    print("[OK] Done! Check the provider APIs for more methods.")


if __name__ == "__main__":
    main()
