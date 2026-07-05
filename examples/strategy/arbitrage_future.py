"""
Futures Arbitrage Trading Bot

Monitors price differences across multiple futures exchanges and executes arbitrage trades
when profitable opportunities are detected.

Strategy:
1. Continuously monitor prices across all authenticated futures exchanges
2. Find exchange pairs with significant spread (buy low, sell high)
3. Check margin and positions before execution
4. Execute simultaneous long/short positions when opportunity exists
5. Optional: monitor funding rate arbitrage (long on negative funding, short on positive funding)

Requirements:
- BOT_ACCOUNT env var with credentials for multiple futures exchanges
- Sufficient margin on both exchanges
- Understanding of futures trading risks (liquidation, funding fees)

Risks:
- Liquidation risk if price moves against both positions
- Funding fee costs can erode profits
- Execution slippage between exchanges
- API latency causing missed opportunities
"""

import nexrade
import time
from typing import Dict, Tuple, Optional
from dataclasses import dataclass


@dataclass
class FutureArbitrageOpportunity:
    """Represents a detected futures arbitrage opportunity"""
    symbol: str
    buy_exchange: str  # Exchange to open long position
    sell_exchange: str  # Exchange to open short position
    buy_price: float
    sell_price: float
    spread_percent: float
    potential_profit_usdt: float
    position_size_usdt: float


class StrategyTrading:
    def __init__(
        self,
        exchanges: list,
        symbols: list,
        position_size_usdt: float = 100,
        leverage: int = 1,
        min_spread_percent: float = 0.5,
        trading_fee_percent: float = 0.05,
        scraping_key: str = None,
        scan_interval: int = 5,
        dry_run: bool = True,
    ):
        """
        Initialize futures arbitrage bot

        Args:
            exchanges: List of futures exchange names (e.g. ['gate', 'bybit', 'bitget'])
            symbols: List of symbols to monitor (e.g. ['BTC_USDT', 'ETH_USDT'])
            position_size_usdt: USDT value per position (will be multiplied by leverage)
            leverage: Leverage to use (1-100, default 1 = no leverage)
            min_spread_percent: Minimum spread required to execute (includes fees)
            trading_fee_percent: Trading fee per side (default 0.05% = taker fee)
            scraping_key: nexrade_req API key for rate-limit bypass
            scan_interval: Seconds between price scans
            dry_run: If True, only simulate (no actual orders)
        """
        self.symbols = symbols
        self.position_size_usdt = position_size_usdt
        self.leverage = leverage
        self.min_spread_percent = min_spread_percent
        self.trading_fee_percent = trading_fee_percent
        self.scan_interval = scan_interval
        self.dry_run = dry_run

        # Initialize futures aggregator
        config = {
            'exchanges': exchanges,
            'account_map': {'prefix': '_MAIN'},
        }
        if scraping_key:
            config['scraping'] = nexrade.http(scraping_key)

        self.futures = nexrade.Futures(config)
        self.precisions: Dict[str, Dict] = {}

        # Stats
        self.iteration = 0
        self.opportunities_found = 0
        self.trades_executed = 0

        self._load_precisions()

        print(f"[OK] Futures arbitrage bot initialized")
        print(f"  Exchanges (auth): {self.futures.list_auth()}")
        print(f"  Exchanges (public): {self.futures.list_public()}")
        print(f"  Symbols: {symbols}")
        print(f"  Position size: ${position_size_usdt} × {leverage}x leverage")
        print(f"  Min spread: {min_spread_percent}%")
        print(f"  Scan interval: {scan_interval}s")
        print(f"  Mode: {'DRY RUN' if dry_run else 'LIVE TRADING'}")
        print()

    def _load_precisions(self):
        """Load precision data for all symbols on all exchanges"""
        print("Loading precision data...")
        for exchange_name in self.futures.list_auth():
            exchange = self.futures[exchange_name]
            try:
                self.precisions[exchange_name] = exchange.get_precision(delay=10000)
                print(f"  [OK] {exchange_name}: {len(self.precisions[exchange_name])} symbols")
            except Exception as e:
                print(f"  [X] {exchange_name}: {e}")
                self.precisions[exchange_name] = {}

    def get_precision(self, exchange_name: str, symbol: str) -> Optional[dict]:
        """Get precision data for a symbol on an exchange"""
        return self.precisions.get(exchange_name, {}).get(symbol)

    def find_arbitrage_opportunity(self, symbol: str) -> Optional[FutureArbitrageOpportunity]:
        """Find arbitrage opportunity for a futures symbol across all exchanges"""
        auth_exchanges = self.futures.list_auth()
        if len(auth_exchanges) < 2:
            return None

        # Get prices from all authenticated exchanges
        prices = {}
        for exchange_name in auth_exchanges:
            exchange = self.futures[exchange_name]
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
        position_value = self.position_size_usdt * self.leverage
        contracts = position_value / buy_price
        gross_profit = (sell_price - buy_price) * contracts
        fees = position_value * (self.trading_fee_percent / 100) * 2
        net_profit = gross_profit - fees

        return FutureArbitrageOpportunity(
            symbol=symbol,
            buy_exchange=best_buy_exchange,
            sell_exchange=best_sell_exchange,
            buy_price=buy_price,
            sell_price=sell_price,
            spread_percent=net_spread_percent,
            potential_profit_usdt=net_profit,
            position_size_usdt=self.position_size_usdt,
        )

    def check_margin(self, opp: FutureArbitrageOpportunity) -> Tuple[bool, str]:
        """Check if we have sufficient margin to execute arbitrage"""
        buy_exchange = self.futures[opp.buy_exchange]
        sell_exchange = self.futures[opp.sell_exchange]

        required_margin = opp.position_size_usdt * 1.2  # 20% buffer

        try:
            buy_total, buy_available = buy_exchange.get_balance('USDT', delay=10)
            if buy_available < required_margin:
                return False, f"Insufficient margin on {opp.buy_exchange}: {buy_available:.2f} < {required_margin:.2f}"

            sell_total, sell_available = sell_exchange.get_balance('USDT', delay=10)
            if sell_available < required_margin:
                return False, f"Insufficient margin on {opp.sell_exchange}: {sell_available:.2f} < {required_margin:.2f}"

        except Exception as e:
            return False, f"Error checking margin: {e}"

        return True, "OK"

    def execute_arbitrage(self, opp: FutureArbitrageOpportunity) -> bool:
        """Execute futures arbitrage trade"""
        print(f"\n{'[DRY RUN] ' if self.dry_run else ''}Executing arbitrage:")
        print(f"  {opp.symbol}: Long {opp.buy_exchange} @ {opp.buy_price:.6f}, Short {opp.sell_exchange} @ {opp.sell_price:.6f}")
        print(f"  Spread: {opp.spread_percent:.3f}% | Profit: ${opp.potential_profit_usdt:.2f}")

        if self.dry_run:
            return True

        # Check margin
        can_execute, reason = self.check_margin(opp)
        if not can_execute:
            print(f"  [X] {reason}")
            return False

        # Get precision
        buy_precision = self.get_precision(opp.buy_exchange, opp.symbol)
        sell_precision = self.get_precision(opp.sell_exchange, opp.symbol)
        if not buy_precision or not sell_precision:
            print(f"  [X] Missing precision data")
            return False

        # Calculate position size in contracts
        position_value = opp.position_size_usdt * self.leverage
        contracts = position_value / opp.buy_price
        contracts_buy = round(contracts, buy_precision.get('qtyPrecision', 3))
        contracts_sell = round(contracts, sell_precision.get('qtyPrecision', 3))

        buy_exchange = self.futures[opp.buy_exchange]
        sell_exchange = self.futures[opp.sell_exchange]

        # Set leverage (if supported)
        try:
            if hasattr(buy_exchange, 'set_leverage'):
                buy_exchange.set_leverage(opp.symbol, self.leverage)
            if hasattr(sell_exchange, 'set_leverage'):
                sell_exchange.set_leverage(opp.symbol, self.leverage)
        except Exception as e:
            print(f"  ⚠ Leverage setting: {e}")

        # Open long position
        if hasattr(buy_exchange, 'open_position_limit'):
            buy_result = buy_exchange.open_position_limit(
                symbol=opp.symbol,
                qty=contracts_buy,
                price_precision=buy_precision.get('pricePrecision', 2),
                price=opp.buy_price,
                is_long=True,
            )
        else:
            buy_result = buy_exchange.place_order(
                symbol=opp.symbol,
                size=contracts_buy,
                price=opp.buy_price,
                side='buy',
                order_type='limit',
                force='GTC',
            )

        if not buy_exchange.is_success(buy_result):
            print(f"  [X] Long order failed: {buy_result}")
            return False

        print(f"  [OK] Long opened on {opp.buy_exchange}: {contracts_buy} contracts @ {opp.buy_price}")

        # Open short position
        if hasattr(sell_exchange, 'open_position_limit'):
            sell_result = sell_exchange.open_position_limit(
                symbol=opp.symbol,
                qty=contracts_sell,
                price_precision=sell_precision.get('pricePrecision', 2),
                price=opp.sell_price,
                is_long=False,
            )
        else:
            sell_result = sell_exchange.place_order(
                symbol=opp.symbol,
                size=contracts_sell,
                price=opp.sell_price,
                side='sell',
                order_type='limit',
                force='GTC',
            )

        if not sell_exchange.is_success(sell_result):
            print(f"  [X] Short order failed: {sell_result}")
            print(f"  ⚠ WARNING: Long opened but short failed - manual intervention needed")
            return False

        print(f"  [OK] Short opened on {opp.sell_exchange}: {contracts_sell} contracts @ {opp.sell_price}")
        return True

    def monitor_and_execute(self):
        """Main execution loop"""
        print(f"{'[DRY RUN]' if self.dry_run else '[LIVE TRADING]'} Starting futures arbitrage monitor...")
        print(f"Press Ctrl+C to stop\n")

        try:
            while True:
                self.iteration += 1
                print(f"[{time.strftime('%H:%M:%S')}] Scan #{self.iteration}")

                for symbol in self.symbols:
                    opp = self.find_arbitrage_opportunity(symbol)

                    if opp:
                        self.opportunities_found += 1
                        print(f"  >>> {opp.symbol}: Long {opp.buy_exchange} @ {opp.buy_price:.6f}, Short {opp.sell_exchange} @ {opp.sell_price:.6f}")
                        print(f"     Spread: {opp.spread_percent:.3f}% | Profit: ${opp.potential_profit_usdt:.2f}")

                        if self.execute_arbitrage(opp):
                            self.trades_executed += 1
                    else:
                        best_bid = self.futures.best_bid(symbol)
                        best_ask = self.futures.best_ask(symbol)
                        if best_bid[1] > 0 and best_ask[1] > 0:
                            spread = ((best_bid[1] - best_ask[1]) / best_ask[1]) * 100
                            print(f"  {symbol}: spread {spread:.3f}% (below threshold)")

                print(f"  Opportunities found: {self.opportunities_found}\n")
                time.sleep(self.scan_interval)

        except KeyboardInterrupt:
            print("\n[OK] Futures arbitrage monitor stopped")
            print(f"  Scans: {self.iteration} | Opportunities: {self.opportunities_found} | Executed: {self.trades_executed}")

    def show_positions(self):
        """Display current positions across all exchanges"""
        print("\n" + "="*60)
        print("POSITIONS SUMMARY")
        print("="*60)

        all_positions = self.futures.all_positions()

        for exchange_name, positions in all_positions.items():
            print(f"\n{exchange_name.upper()}")
            if not positions or len(positions) == 0:
                print("  No open positions")
                continue

            for pos in positions:
                if isinstance(pos, dict):
                    symbol = pos.get('contract', pos.get('symbol', 'UNKNOWN'))
                    size = pos.get('size', pos.get('contracts', 0))
                    entry_price = pos.get('entry_price', pos.get('avgPrice', 0))
                    unrealized_pnl = pos.get('unrealized_pnl', pos.get('unrealisedPnl', 0))
                    print(f"  {symbol}: {size} contracts @ {entry_price} | PnL: ${unrealized_pnl:.2f}")

        print(f"\n{'='*60}\n")

    def close_all_positions(self, dry_run: bool = True):
        """Close all open positions across all exchanges"""
        print(f"\n{'[DRY RUN] ' if dry_run else ''}Closing all positions...")

        if dry_run:
            print("  (Dry run - no orders placed)")
            return

        all_positions = self.futures.all_positions()

        for exchange_name, positions in all_positions.items():
            exchange = self.futures[exchange_name]

            if not positions or len(positions) == 0:
                print(f"  {exchange_name}: No positions")
                continue

            for pos in positions:
                if not isinstance(pos, dict):
                    continue

                symbol = pos.get('contract', pos.get('symbol'))
                size = abs(float(pos.get('size', pos.get('contracts', 0))))

                if size == 0:
                    continue

                is_long = float(pos.get('size', 0)) > 0
                precision = self.get_precision(exchange_name, symbol)
                if not precision:
                    print(f"  [X] {exchange_name} {symbol}: Missing precision")
                    continue

                current_price = exchange.get_price(symbol, is_ask=(not is_long))

                print(f"  Closing {exchange_name} {symbol}: {size} contracts ({'LONG' if is_long else 'SHORT'})")

                if hasattr(exchange, 'close_position_limit'):
                    result = exchange.close_position_limit(
                        symbol=symbol,
                        qty=size,
                        price_precision=precision.get('pricePrecision', 2),
                        ask_price=current_price,
                        is_long=is_long,
                    )
                else:
                    side = 'sell' if is_long else 'buy'
                    result = exchange.place_order(
                        symbol=symbol,
                        size=size,
                        price=current_price,
                        side=side,
                        order_type='limit',
                        force='GTC',
                        reduce=True,
                    )

                if exchange.is_success(result):
                    print(f"    [OK] Closed")
                else:
                    print(f"    [X] Failed: {result}")

        print(f"\n[OK] Done\n")

    def main(self):
        """Main entry point"""
        self.show_positions()
        # Uncomment to close all positions before starting:
        # self.close_all_positions(dry_run=False)
        self.monitor_and_execute()


def main():
    """Example usage"""

    EXCHANGES = ['gate', 'bybit', 'bitget']
    SYMBOLS = ['BTC_USDT', 'ETH_USDT', 'SOL_USDT']
    POSITION_SIZE_USDT = 50
    LEVERAGE = 1
    MIN_SPREAD = 0.3
    SCAN_INTERVAL = 5
    DRY_RUN = True
    SCRAPING_KEY = None

    bot = StrategyTrading(
        exchanges=EXCHANGES,
        symbols=SYMBOLS,
        position_size_usdt=POSITION_SIZE_USDT,
        leverage=LEVERAGE,
        min_spread_percent=MIN_SPREAD,
        trading_fee_percent=0.05,
        scraping_key=SCRAPING_KEY,
        scan_interval=SCAN_INTERVAL,
        dry_run=DRY_RUN,
    )

    bot.main()

    # To close all positions manually:
    # bot.close_all_positions(dry_run=False)


if __name__ == '__main__':
    main()
