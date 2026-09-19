"""
Data Providers - CoinGecko, CoinMarketCap, DexScreener and CoinPaprika

nexrade includes built-in data provider SDKs for market research and analysis.
These are always available through the Spot aggregator or as standalone clients.

No trading credentials needed - only data provider API keys (DexScreener and
CoinPaprika need not even that: their public routes are unauthenticated).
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


def dexscreener_examples():
    """DexScreener - on-chain/DEX pairs, no API key required"""
    print("=== DexScreener Examples ===\n")

    dex = nexrade.DexScreener({})

    # 1. Top boosted pools by 24h volume (DEX-scoped - not market-cap ranked)
    print("1. Hottest DEX pools right now:")
    markets = dex.get_markets(limit=5)
    if dex.is_success(markets):
        for pool in markets:
            symbol = pool['symbol'].encode('ascii', 'ignore').decode('ascii')
            name = pool['name'].encode('ascii', 'ignore').decode('ascii')
            print(f"   {symbol:10s} {name:22s} ${pool['price']:>12,.6f}"
                  f"  vol24h=${pool['volume_24h']:>14,.0f}"
                  f"  liq=${pool['liquidity_usd']:>13,.0f}  {pool['chain']}")
    print()

    # 2. Symbol -> biggest live pool (heuristic; pass chain= to pin the network)
    print("2. Price lookup by symbol:")
    for symbol in ("PEPE", "BONK"):
        print(f"   {symbol}: ${dex.get_price(symbol):,.8f}")
    print()

    # 3. Address-based lookup - the authoritative way to query a DEX
    print("3. Pool by chain + address:")
    pool = dex.get_pair("solana", "FCEnSxyJfRSKsz6tASUENCsfGwKgkH6YuRn1AMmyHhZn")
    if pool:
        print(f"   {pool['chain']}/{pool['dex']}: {pool['base_token']}/"
              f"{pool['quote_token']} at ${pool['price']:,.8f}"
              f"  (liquidity ${pool['liquidity_usd']:,.0f})")
    print()

    # 4. Trending meta categories - the closest thing to global market stats
    print("4. Trending meta categories:")
    for category in (dex.get_categories() or [])[:3]:
        name = category['name'].encode('ascii', 'ignore').decode('ascii')
        print(f"   {name:20s} mcap=${category['market_cap']:>16,.0f}"
              f"  tokens={category['token_count']:>4}"
              f"  chg24h={category['change_24h']:+.2f}%")
    print()


def coinpaprika_examples():
    """CoinPaprika - CEX market data, no API key required on the free host"""
    print("=== CoinPaprika Examples ===\n")

    cp = nexrade.CoinPaprika({})

    # 1. Top coins by market-cap rank (genuinely ranked, unlike the DEX provider)
    print("1. Top 5 coins by market cap:")
    markets = cp.get_markets(limit=5)
    if cp.is_success(markets):
        for coin in markets:
            symbol = coin['symbol'].encode('ascii', 'ignore').decode('ascii')
            name = coin['name'].encode('ascii', 'ignore').decode('ascii')
            print(f"   #{coin['rank']:<3} {name:15s} ({symbol:6s}): "
                  f"${coin['price']:>12,.2f}  |  MCap: ${coin['market_cap']:>15,.0f}")
    print()

    # 2. Global market overview
    print("2. Global cryptocurrency market:")
    g = cp.get_global_market()
    if cp.is_success(g):
        print(f"   Total Market Cap: ${g['total_market_cap']:,.0f}")
        print(f"   24h Volume:       ${g['total_volume_24h']:,.0f}")
        print(f"   BTC Dominance:    {g['btc_dominance']:.2f}%")
        print(f"   Active Coins:     {g['active_coins']:,}")
    print()

    # 3. Biggest 24h movers (synthesized - CoinPaprika has no trending feed)
    print("3. Biggest 24h gainers:")
    for coin in (cp.get_trending(limit=3) or []):
        symbol = coin['symbol'].encode('ascii', 'ignore').decode('ascii')
        print(f"   {symbol:8s} {coin['change_24h']:+.2f}%  (${coin['price']:,.6f})")
    print()

    # 4. OHLC candles - last full day (free tier serves 24h granularity only)
    print("4. BTC last-day OHLC:")
    candles = cp.get_klines("BTC", interval="24h")
    if candles:
        ts, o, h, l, c, vol = candles[-1][:6]
        print(f"   O={o:,.2f} H={h:,.2f} L={l:,.2f} C={c:,.2f}  vol=${vol:,.0f}")
    print()


def main():
    print("=== nexrade Data Providers Demo ===\n")

    # CoinGecko examples (no auth required)
    coingecko_examples()

    # CoinMarketCap examples (auth required)
    coinmarketcap_examples()

    # DexScreener examples (no auth required, on-chain/DEX data)
    dexscreener_examples()

    # CoinPaprika examples (no auth required, CEX market data)
    coinpaprika_examples()

    print("[OK] Done! Check the provider APIs for more methods.")


if __name__ == "__main__":
    main()
