# nexrade Strategy Examples

Real-world trading bot examples using nexrade's multi-exchange SDK. These are production-ready implementations demonstrating common cryptocurrency trading strategies.

## Overview

| Example | Type | Description | Complexity |
|---------|------|-------------|------------|
| [arbitrage_spot.py](arbitrage_spot.py) | Spot | Cross-exchange arbitrage with balance checks | Intermediate |
| [arbitrage_future.py](arbitrage_future.py) | Futures | Cross-exchange futures arbitrage with margin management | Advanced |
| [dca_spot.py](dca_spot.py) | Spot | Price threshold-based DCA across multiple exchanges | Beginner |

> **Note on grid trading.** `grid_trade_spot_gate.py` ships in this folder as a Gate.io-specific grid reference implementation. It uses private helpers (`smart_object.manager_spread`, `mrequest`) that are not part of the public SDK, so treat it as a porting example rather than a drop-in template. PRs welcome to add public-API grid examples.

---

## arbitrage_future.py

**Futures arbitrage trading bot** that monitors price differences across multiple futures exchanges and executes long/short pairs when profitable spreads are detected.

### Strategy

1. Continuously monitor bid/ask prices across all authenticated futures exchanges
2. Find exchange pairs with significant spread (buy low on A, sell high on B)
3. Check margin availability on both exchanges
4. Execute simultaneous long/short positions when spread exceeds minimum threshold
5. Includes position closing utilities for manual exit

### Features

- **Multi-exchange futures aggregation** — uses `Futures` class to manage 3+ exchanges
- **Cross-exchange helpers** — `best_bid()`, `best_ask()`, `all_positions()` for parallel data fetching
- **Margin validation** — checks available margin with 20% buffer before opening positions
- **Leverage support** — configurable leverage (1-100x) with automatic leverage setting
- **Precision handling** — respects exchange-specific contract size precision
- **Position tracking** — `show_positions()` displays open positions with PnL across all exchanges
- **Close utilities** — `close_all_positions()` for manual exit strategy
- **Dry-run mode** — test strategy without placing real orders

### Usage

```bash
# 1. Set credentials
export BOT_ACCOUNT='{
  "GATE_MAIN":   {"API_KEY": "...", "API_SECRET": "..."},
  "BYBIT_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
  "BITGET_MAIN": {"API_KEY": "...", "API_SECRET": "..."}
}'

# 2. Run in dry-run mode (recommended first)
python examples/strategy/arbitrage_future.py
```

### Configuration

Edit `main()` function:

```python
EXCHANGES = ['gate', 'bybit', 'bitget']  # Futures exchanges
SYMBOLS = ['BTC_USDT', 'ETH_USDT', 'SOL_USDT']  # Contract symbols
POSITION_SIZE_USDT = 50  # Position size in USDT (before leverage)
LEVERAGE = 1  # Leverage multiplier (1 = no leverage, max varies by exchange)
MIN_SPREAD = 0.3  # Minimum spread % after fees (0.3% = 30 basis points)
SCAN_INTERVAL = 5  # Seconds between scans
DRY_RUN = True  # Set to False for live trading
SCRAPING_KEY = None  # Optional: nexrade_req API key for rate-limit bypass
```

### Example Output

```
✓ Futures arbitrage bot initialized
  Exchanges (auth): ['gate', 'bybit', 'bitget']
  Exchanges (public): []
  Symbols: ['BTC_USDT', 'ETH_USDT', 'SOL_USDT']
  Position size: $50 × 1x leverage
  Min spread: 0.3%
  Scan interval: 5s
  Mode: DRY RUN

============================================================
POSITIONS SUMMARY
============================================================

GATE
  No open positions

BYBIT
  No open positions

BITGET
  No open positions

============================================================

[DRY RUN] Starting futures arbitrage monitor...
Press Ctrl+C to stop

[14:23:15] Scan #1
  🎯 BTC_USDT: Long gate @ 71105.50, Short bybit @ 71210.30
     Spread: 0.347% | Profit: $0.52
  ETH_USDT: spread 0.12% (below threshold)
  SOL_USDT: spread 0.08% (below threshold)
  Opportunities found: 1
```

### Risk Warnings

⚠️ **FUTURES TRADING IS HIGHLY RISKY**

- **Liquidation risk** — if price moves against both positions simultaneously, you can be liquidated on both exchanges
- **Funding fees** — perpetual futures charge funding fees every 8 hours; can erode profits if held long-term
- **Basis risk** — spot-futures basis can change unpredictably
- **Execution risk** — one side may fill while the other doesn't, leaving you exposed
- **Leverage amplifies losses** — even small adverse moves can wipe out your margin
- **Exchange insolvency** — funds are at risk if an exchange fails

**Recommended setup:**
- Start with **LEVERAGE = 1** (no leverage) until you understand the risks
- Use **small position sizes** ($10-50) for testing
- Always use **dry-run mode first** to verify the bot works
- Monitor **funding rates** — avoid holding positions through funding if rates are unfavorable
- Set **stop-losses** manually on both exchanges (not automated by this bot)
- Keep 50%+ of margin as buffer to avoid liquidation
- This bot does NOT automatically close positions — implement your own exit strategy

---

## arbitrage_spot.py

**Spot arbitrage trading bot** that monitors price differences across multiple exchanges and executes trades when profitable opportunities are detected.

### Strategy

1. Continuously monitor bid/ask prices across all authenticated exchanges
2. Find exchange pairs with significant spread (buy low on exchange A, sell high on exchange B)
3. Check balances on both exchanges (USDT for buying, token for selling)
4. Calculate potential profit after fees
5. Execute simultaneous buy/sell orders when opportunity exists

### Features

- **Multi-exchange aggregation** — uses `Spot` class to manage 3+ exchanges simultaneously
- **Cross-exchange helpers** — `best_bid()`, `best_ask()`, `all_prices()` for parallel price fetching
- **Balance validation** — checks USDT and token balances before execution
- **Precision handling** — respects exchange-specific quantity and price precision
- **Dry-run mode** — test strategy without placing real orders
- **Portfolio summary** — `show_portfolio()` displays holdings and total value across all exchanges
- **Stats tracking** — tracks scans, opportunities found, and trades executed

### Usage

```bash
# 1. Set credentials
export BOT_ACCOUNT='{
  "MEXC_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
  "BYBIT_MAIN": {"API_KEY": "...", "API_SECRET": "..."},
  "GATE_MAIN":  {"API_KEY": "...", "API_SECRET": "..."}
}'

# 2. Run in dry-run mode (recommended first)
python examples/strategy/arbitrage_spot.py
```

### Configuration

Edit `main()` function:

```python
EXCHANGES = ['mexc', 'bybit', 'gate']  # Exchanges to monitor
SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']  # Symbols to track
TRADE_SIZE_USDT = 50  # Trade size in USDT
MIN_SPREAD = 0.3  # Minimum spread % after fees (0.3% = 30 basis points)
SCAN_INTERVAL = 5  # Seconds between scans
DRY_RUN = True  # Set to False for live trading
SCRAPING_KEY = None  # Optional: nexrade_req API key for rate-limit bypass
```

### Example Output

```
✓ Arbitrage bot initialized
  Exchanges (auth): ['mexc', 'bybit', 'gate']
  Exchanges (public): []
  Symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']
  Trade size: $50
  Min spread: 0.3%
  Scan interval: 5s
  Mode: DRY RUN

============================================================
PORTFOLIO SUMMARY
============================================================

MEXC
  Total: $1205.40 | USDT: $800.00
  Tokens: BTC: $250.00, ETH: $155.40

BYBIT
  Total: $950.30 | USDT: $600.00
  Tokens: BTC: $200.00, ETH: $150.30

GATE
  Total: $1100.50 | USDT: $700.00
  Tokens: BTC: $300.00, ETH: $100.50

============================================================

[DRY RUN] Starting arbitrage monitor...
Press Ctrl+C to stop

[14:23:15] Scan #1
  🎯 BTCUSDT: Buy mexc @ 71105.50, Sell bybit @ 71210.30
     Spread: 0.347% | Profit: $0.17
  ETHUSDT: spread 0.12% (below threshold)
  SOLUSDT: spread 0.08% (below threshold)
  Opportunities found: 1

[DRY RUN] Executing arbitrage:
  BTCUSDT: Buy mexc @ 71105.500000, Sell bybit @ 71210.300000
  Spread: 0.147% | Profit: $0.17
```

### Risk Warnings

- **Execution risk** — prices can move between detection and order execution
- **Partial fills** — one side may fill while the other doesn't (use market orders or tight limits)
- **Withdrawal delays** — profits are locked on the sell exchange until you withdraw/rebalance
- **Network lag** — latency between exchanges can cause missed opportunities
- **Fees** — trading fees (0.1-0.2% per side) + withdrawal fees reduce profitability
- **Balance management** — requires maintaining inventory on all exchanges

**Recommended setup:**
- Start with dry-run mode to understand opportunity frequency
- Maintain balanced inventory on all exchanges (both USDT and tokens)
- Use small trade sizes ($10-50) initially
- Monitor for at least 24 hours before enabling live trading
- Account for withdrawal fees when rebalancing between exchanges
- Consider minimum spread of 0.5%+ to cover all costs

---

## dca_spot.py

**Dollar Cost Averaging (DCA) bot** that buys a fixed USDT amount of a token when price drops below a threshold. Cancels existing buy orders first to avoid duplicate exposure.

### Strategy

1. Monitor token price across multiple exchanges
2. When price drops below threshold, trigger DCA buy
3. Cancel all existing buy orders on each exchange first
4. Place new buy order with specified USDT amount
5. Wait for specified interval before next check

### Features

- **Multi-exchange execution** — buys on all configured exchanges when triggered
- **Smart order placement** — uses `open_buy()` for limit orders with price tracking
- **Duplicate prevention** — cancels existing buy orders via `cancel_side_orders()` before placing new ones
- **Threshold-based** — only buys when price drops below your specified level
- **Configurable interval** — check price every hour (or any interval)

### Usage

```bash
export BOT_ACCOUNT='{
  "MEXC_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
  "BYBIT_MAIN": {"API_KEY": "...", "API_SECRET": "..."},
  "GATE_MAIN":  {"API_KEY": "...", "API_SECRET": "..."}
}'

python examples/strategy/dca_spot.py
```

### Configuration

Edit `main()` function:

```python
EXCHANGES = ['mexc', 'bybit', 'gate']
SYMBOL = 'ETHUSDT'
BUY_AMOUNT_USDT = 5  # Buy $5 worth per exchange
PRICE_THRESHOLD = 2100  # Buy when ETH drops below $2100
CHECK_INTERVAL = 3600  # Check every hour (3600 seconds)
SCRAPING_KEY = None  # Optional: nexrade_req API key
```

### Example Output

```
✓ DCA filler initialized
  Exchanges: ['mexc', 'bybit', 'gate']
  Symbol: ETHUSDT
  Buy amount: $5 per exchange
  Price threshold: $2100
  Check interval: 3600s (60 min)

Starting DCA monitor...

[14:23:15] ETHUSDT price: $2085.50 (threshold: $2100.00)
  🎯 Price below threshold! Executing DCA buy...
  mexc: Buying 0.0024 @ $2085.50
    ✓ Order placed
  bybit: Buying 0.0024 @ $2085.50
    ✓ Order placed
  gate: Buying 0.0024 @ $2085.50
    ✓ Order placed
  ✓ DCA executed on 3/3 exchanges

[15:23:15] ETHUSDT price: $2120.30 (threshold: $2100.00)
  Price above threshold, waiting...
```

### Key Features

- `best_bid()` — get best price across exchanges
- `cancel_side_orders()` — cancel all existing buy orders
- `open_buy()` — place limit buy order (with fallback to `place_order()`)
- `get_precision()` — respect exchange quantity/price precision

### Use Cases

- **Accumulation strategy** — build positions during dips
- **Cost averaging** — buy fixed amounts at regular intervals when price is favorable
- **Multi-exchange diversification** — spread buys across multiple platforms
- **Set-and-forget** — runs continuously with configurable check interval

### Risk Warnings

- **One-way strategy** — only buys, does not sell
- **Capital allocation** — ensure sufficient USDT on all exchanges
- **Price threshold** — static threshold may not adapt to market conditions
- **Order execution** — uses limit orders, may not fill if price moves quickly
- **Balance management** — tokens accumulate on exchanges, requires manual rebalancing

**Recommended setup:**
- Start with small amounts ($5-10 per exchange)
- Set threshold 5-10% below current market price
- Monitor first few executions to verify order placement
- Check interval of 1 hour (3600s) or more to avoid over-trading
- Combine with manual sell strategy or use alongside grid trading

## General Tips

### Credential Management

All examples use `BOT_ACCOUNT` env var for credentials:

```bash
export BOT_ACCOUNT='{
  "MEXC_MAIN":  {"API_KEY": "...", "API_SECRET": "..."},
  "BYBIT_BOT2": {"API_KEY": "...", "API_SECRET": "..."}
}'
```

`Spot` aggregator resolves exchange credentials automatically via `account_map`:

```python
spot = nexrade.Spot({
    'exchanges': ['mexc', 'bybit'],
    'account_map': {
        'prefix': '_MAIN',     # matches MEXC_MAIN, BYBIT_MAIN
        'bybit': 'BYBIT_BOT2'  # override for specific exchange
    }
})
```

### Rate-Limit Bypass

For high-frequency public data fetching, pass `scraping` config:

```python
spot = nexrade.Spot({
    'exchanges': ['mexc', 'bybit', 'gate'],
    'scraping': nexrade.http("YOUR_NEXRADE_REQ_KEY"),
})
```

Without `scraping`, nexrade uses plain `requests` — suitable for low-frequency bots but may hit exchange rate limits.

### Error Handling

All SDK methods return safe sentinel values on error:
- `get_price()` → `0`
- `get_balance()` → `(0, 0)`
- `place_order()` → `error_message` dict

Check success before using raw responses:

```python
orders = exchange.get_open_orders("BTCUSDT")
if exchange.is_success(orders):
    for order in orders:
        print(order)
```

### Redis Caching

Enable Redis caching for better performance:

```python
# Install redis-server first
# Ubuntu: sudo apt install redis-server
# Mac: brew install redis

spot = nexrade.Spot({
    'exchanges': ['mexc', 'bybit'],
    'delays': {
        'get_price': 1,        # cache prices for 1 second
        'get_orderbook': 1,
        'get_balance': 30,
        'get_precision': 10000,  # precision rarely changes
    }
})
```

Cache keys are namespaced per exchange and account, so multiple bots can share one Redis.

---

## Summary

### Beginner-Friendly Examples
- **dca_spot.py** — Simple price threshold buying strategy
- **arbitrage_spot.py** — Cross-exchange spot arbitrage (dry-run mode recommended)

### Intermediate Examples
*(none in this release — see Overview note above re: grid examples)*

### Advanced Examples (Requires Experience)
- **arbitrage_future.py** — Futures arbitrage with leverage

### Quick Start Checklist

1. **Set up credentials**
   ```bash
   export BOT_ACCOUNT='{"EXCHANGE_NAME": {"API_KEY": "...", "API_SECRET": "..."}}'
   ```

2. **Install Redis (optional, for caching)**
   ```bash
   # Ubuntu/Debian
   sudo apt install redis-server
   
   # macOS
   brew install redis
   ```

3. **Start with dry-run mode**
   ```bash
   python examples/strategy/dca_spot.py  # Simplest example
   ```

4. **Monitor first, trade later**
   - Run in dry-run mode for 24+ hours
   - Verify opportunity frequency and profitability
   - Test with small amounts first ($5-10)

5. **Enable live trading** (edit `DRY_RUN = False` in code)

### Common Pitfalls

- **Insufficient balance** — ensure you have enough USDT/tokens on all exchanges
- **Rate limits** — use `scraping` config for high-frequency bots
- **Funding fees** — futures positions held >8 hours incur funding fees
- **Precision errors** — nexrade handles this, but verify order amounts
- **Network latency** — arbitrage opportunities disappear quickly

---

## Contributing

Have a useful trading strategy example? Submit a PR with:
- Clear docstring explaining the strategy
- Configuration section in code
- Usage instructions in this README
- Dry-run mode for testing
