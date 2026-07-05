"""
Spot Arbitrage Trading Bot

Monitors price differences across multiple exchanges and executes arbitrage trades
when profitable opportunities are detected.

Strategy:
1. Continuously monitor prices across all authenticated exchanges
2. Find exchange pairs with significant spread (buy low, sell high)
3. Check balances and calculate potential profit after fees
4. Execute simultaneous buy/sell orders when opportunity exists

Requirements:
- BOT_ACCOUNT env var with credentials for multiple exchanges
- Sufficient balance on both exchanges (USDT for buying, token for selling)
"""

import nexrade
import time
from typing import Dict, Tuple, Optional
from dataclasses import dataclass


@dataclass
class ArbitrageOpportunity:
    """Represents a detected arbitrage opportunity"""
    symbol: str
    buy_exchange: str
    sell_exchange: str
    buy_price: float
    sell_price: float
    spread_percent: float
    potential_profit_usdt: float
    trade_size_usdt: float


class StrategyTrading:
    def __init__(
        self,
        exchanges: list,
        symbols: list,
        trade_size_usdt: float = 100,
        min_spread_percent: float = 0.5,
        trading_fee_percent: float = 0.1,
        scraping_key: str = None,
        scan_interval: int = 5,
        dry_run: bool = True,
    ):
        """
        Initialize arbitrage bot

        Args:
            exchanges: List of exchange names (e.g. ['mexc', 'bybit', 'gate'])
            symbols: List of symbols (e.g. ['BTCUSDT', 'ETHUSDT'])
            trade_size_usdt: USDT amount per trade
            min_spread_percent: Minimum spread required to execute (includes fees)
            trading_fee_percent: Trading fee per side (default 0.1% = maker fee)
            scraping_key: nexrade_req API key for rate-limit bypass
            scan_interval: Seconds between price scans
            dry_run: If True, only simulate (no actual orders)
        """
        self.symbols = symbols
        self.trade_size_usdt = trade_size_usdt
        self.min_spread_percent = min_spread_percent
        self.trading_fee_percent = trading_fee_percent
        self.scan_interval = scan_interval
        self.dry_run = dry_run

        # Initialize spot aggregator
        config = {
            'exchanges': exchanges,
            'account_map': {'prefix': '_MAIN'},
        }
        if scraping_key:
            config['scraping'] = nexrade.http(scraping_key)

        self.spot = nexrade.Spot(config)
        self.precisions: Dict[str, Dict] = {}

        # Stats
        self.iteration = 0
        self.opportunities_found = 0
        self.trades_executed = 0

        self._load_precisions()

        print(f"[OK] Arbitrage bot initialized")
        print(f"  Exchanges (auth): {self.spot.list_auth()}")
        print(f"  Exchanges (public): {self.spot.list_public()}")
        print(f"  Symbols: {symbols}")
        print(f"  Trade size: ${trade_size_usdt}")
        print(f"  Min spread: {min_spread_percent}%")
        print(f"  Scan interval: {scan_interval}s")
        print(f"  Mode: {'DRY RUN' if dry_run else 'LIVE TRADING'}")
        print()

    def _load_precisions(self):
        """Load precision data for all symbols on all exchanges"""
        print("Loading precision data...")
        for exchange_name in self.spot.list_auth():
            exchange = self.spot[exchange_name]
            try:
                self.precisions[exchange_name] = exchange.get_precision(delay=10000)
                print(f"  [OK] {exchange_name}: {len(self.precisions[exchange_name])} symbols")
            except Exception as e:
                print(f"  [X] {exchange_name}: {e}")
                self.precisions[exchange_name] = {}

    def get_precision(self, exchange_name: str, symbol: str) -> Optional[dict]:
        """Get precision data for a symbol on an exchange"""
        return self.precisions.get(exchange_name, {}).get(symbol)

    def find_arbitrage_opportunity(self, symbol: str) -> Optional[ArbitrageOpportunity]:
        """Find arbitrage opportunity for a symbol across all exchanges"""
        auth_exchanges = self.spot.list_auth()
        if len(auth_exchanges) < 2:
            return None

        # Get prices from all authenticated exchanges
        prices = {}
        for exchange_name in auth_exchanges:
            exchange = self.spot[exchange_name]
            bid, ask = exchange.get_bid_ask(symbol, delay=1)
            if bid > 0 and ask > 0:
                prices[exchange_name] = {'bid': bid, 'ask': ask}

        if len(prices) < 2:
            return None

        # Find best buy (lowest ask) and best sell (highest bid)
        best_buy_exchange = min(prices.keys(), key=lambda e: prices[e]['ask'])
        best_sell_exchange = max(prices.keys(), key=lambda e: prices[e]['bid'])

        if best_buy_exchange == best_sell_exchange:
            return None

        buy_price = prices[best_buy_exchange]['ask']
        sell_price = prices[best_sell_exchange]['bid']

        # Calculate spread and profit
        spread_percent = ((sell_price - buy_price) / buy_price) * 100
        total_fee_percent = self.trading_fee_percent * 2
        net_spread_percent = spread_percent - total_fee_percent

        if net_spread_percent < self.min_spread_percent:
            return None

        # Calculate potential profit
        trade_qty = self.trade_size_usdt / buy_price
        buy_cost = self.trade_size_usdt * (1 + self.trading_fee_percent / 100)
        sell_revenue = (trade_qty * sell_price) * (1 - self.trading_fee_percent / 100)
        potential_profit = sell_revenue - buy_cost

        return ArbitrageOpportunity(
            symbol=symbol,
            buy_exchange=best_buy_exchange,
            sell_exchange=best_sell_exchange,
            buy_price=buy_price,
            sell_price=sell_price,
            spread_percent=net_spread_percent,
            potential_profit_usdt=potential_profit,
            trade_size_usdt=self.trade_size_usdt,
        )

    def check_balances(self, opp: ArbitrageOpportunity) -> Tuple[bool, str]:
        """Check if we have sufficient balance to execute arbitrage"""
        buy_exchange = self.spot[opp.buy_exchange]
        sell_exchange = self.spot[opp.sell_exchange]

        # Extract base token from symbol (e.g. BTC from BTCUSDT)
        base_token = opp.symbol.replace('USDT', '').replace('USDC', '').replace('USD', '')

        # Check USDT balance on buy exchange
        usdt_total, usdt_available = buy_exchange.get_balance('USDT', delay=10)
        if usdt_available < opp.trade_size_usdt * 1.01:
            return False, f"Insufficient USDT on {opp.buy_exchange}: {usdt_available:.2f} < {opp.trade_size_usdt:.2f}"

        # Check token balance on sell exchange
        required_qty = opp.trade_size_usdt / opp.buy_price
        token_total, token_available = sell_exchange.get_balance(base_token, delay=10)
        if token_available < required_qty:
            return False, f"Insufficient {base_token} on {opp.sell_exchange}: {token_available:.6f} < {required_qty:.6f}"

        return True, "OK"

    def execute_arbitrage(self, opp: ArbitrageOpportunity) -> bool:
        """Execute arbitrage trade"""
        print(f"\n{'[DRY RUN] ' if self.dry_run else ''}Executing arbitrage:")
        print(f"  {opp.symbol}: Buy {opp.buy_exchange} @ {opp.buy_price:.6f}, Sell {opp.sell_exchange} @ {opp.sell_price:.6f}")
        print(f"  Spread: {opp.spread_percent:.3f}% | Profit: ${opp.potential_profit_usdt:.2f}")

        if self.dry_run:
            return True

        # Check balances
        can_execute, reason = self.check_balances(opp)
        if not can_execute:
            print(f"  [X] {reason}")
            return False

        # Get precision
        buy_precision = self.get_precision(opp.buy_exchange, opp.symbol)
        sell_precision = self.get_precision(opp.sell_exchange, opp.symbol)
        if not buy_precision or not sell_precision:
            print(f"  [X] Missing precision data")
            return False

        # Calculate order quantities with proper precision
        buy_qty = opp.trade_size_usdt / opp.buy_price
        buy_qty_rounded = round(buy_qty, buy_precision['qtyPrecision'])
        sell_qty_rounded = round(buy_qty, sell_precision['qtyPrecision'])
        buy_price_rounded = round(opp.buy_price, buy_precision['pricePrecision'])
        sell_price_rounded = round(opp.sell_price, sell_precision['pricePrecision'])

        # Place buy order
        buy_exchange = self.spot[opp.buy_exchange]
        buy_result = buy_exchange.place_order(
            symbol=opp.symbol,
            size=buy_qty_rounded,
            price=buy_price_rounded,
            side='buy',
            order_type='limit',
            force='GTC',
        )

        if not buy_exchange.is_success(buy_result):
            print(f"  [X] Buy order failed: {buy_result}")
            return False

        print(f"  [OK] Buy order placed on {opp.buy_exchange}: {buy_qty_rounded} @ {buy_price_rounded}")

        # Place sell order
        sell_exchange = self.spot[opp.sell_exchange]
        sell_result = sell_exchange.place_order(
            symbol=opp.symbol,
            size=sell_qty_rounded,
            price=sell_price_rounded,
            side='sell',
            order_type='limit',
            force='GTC',
        )

        if not sell_exchange.is_success(sell_result):
            print(f"  [X] Sell order failed: {sell_result}")
            print(f"  ⚠ WARNING: Buy order placed but sell failed - manual intervention needed")
            return False

        print(f"  [OK] Sell order placed on {opp.sell_exchange}: {sell_qty_rounded} @ {sell_price_rounded}")
        return True

    def monitor_and_execute(self):
        """Main execution loop"""
        print(f"{'[DRY RUN]' if self.dry_run else '[LIVE TRADING]'} Starting arbitrage monitor...")
        print(f"Press Ctrl+C to stop\n")

        try:
            while True:
                self.iteration += 1
                print(f"[{time.strftime('%H:%M:%S')}] Scan #{self.iteration}")

                for symbol in self.symbols:
                    opp = self.find_arbitrage_opportunity(symbol)

                    if opp:
                        self.opportunities_found += 1
                        print(f"  >>> {opp.symbol}: Buy {opp.buy_exchange} @ {opp.buy_price:.6f}, Sell {opp.sell_exchange} @ {opp.sell_price:.6f}")
                        print(f"     Spread: {opp.spread_percent:.3f}% | Profit: ${opp.potential_profit_usdt:.2f}")

                        if self.execute_arbitrage(opp):
                            self.trades_executed += 1
                    else:
                        best_bid = self.spot.best_bid(symbol)
                        best_ask = self.spot.best_ask(symbol)
                        if best_bid[1] > 0 and best_ask[1] > 0:
                            spread = ((best_bid[1] - best_ask[1]) / best_ask[1]) * 100
                            print(f"  {symbol}: spread {spread:.3f}% (below threshold)")

                print(f"  Opportunities found: {self.opportunities_found}\n")
                time.sleep(self.scan_interval)

        except KeyboardInterrupt:
            print("\n[OK] Arbitrage monitor stopped")
            print(f"  Scans: {self.iteration} | Opportunities: {self.opportunities_found} | Executed: {self.trades_executed}")

    def show_portfolio(self):
        """Display current portfolio across all exchanges"""
        print("\n" + "="*60)
        print("PORTFOLIO SUMMARY")
        print("="*60)

        for exchange_name in self.spot.list_auth():
            exchange = self.spot[exchange_name]
            total_usdt, usdt_free, token_values = exchange.total_assets()

            print(f"\n{exchange_name.upper()}")
            print(f"  Total: ${total_usdt:.2f} | USDT: ${usdt_free:.2f}")

            if token_values:
                tokens_sorted = sorted(token_values.items(), key=lambda x: x[1], reverse=True)
                tokens_display = [f"{t}: ${v:.2f}" for t, v in tokens_sorted if v > 1]
                if tokens_display:
                    print(f"  Tokens: {', '.join(tokens_display[:5])}")

        print(f"\n{'='*60}\n")

    def main(self):
        """Main entry point"""
        self.show_portfolio()
        self.monitor_and_execute()


def main():
    """Example usage"""

    EXCHANGES = ['mexc', 'bybit', 'gate']
    SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']
    TRADE_SIZE_USDT = 50
    MIN_SPREAD = 0.3
    SCAN_INTERVAL = 5
    DRY_RUN = True
    SCRAPING_KEY = None

    bot = StrategyTrading(
        exchanges=EXCHANGES,
        symbols=SYMBOLS,
        trade_size_usdt=TRADE_SIZE_USDT,
        min_spread_percent=MIN_SPREAD,
        trading_fee_percent=0.1,
        scraping_key=SCRAPING_KEY,
        scan_interval=SCAN_INTERVAL,
        dry_run=DRY_RUN,
    )

    bot.main()


if __name__ == '__main__':
    main()
