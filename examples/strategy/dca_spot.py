"""
DCA (Dollar Cost Averaging) Filler

Buys a fixed USDT amount of a token when price drops below a threshold.
Cancels existing buy orders first to avoid duplicate exposure.

Strategy:
1. Monitor token price across multiple exchanges
2. When price drops below threshold, trigger DCA buy
3. Cancel all existing buy orders on each exchange
4. Place new buy order with specified USDT amount
5. Wait for specified interval before next check

Requirements:
- BOT_ACCOUNT env var with credentials
- Sufficient USDT balance on exchanges
"""

import nexrade
import time
from typing import Optional


class StrategyTrading:
    def __init__(
        self,
        exchanges: list,
        symbol: str,
        buy_amount_usdt: float,
        price_threshold: float,
        check_interval: int = 3600,
        scraping_key: str = None,
    ):
        """
        Initialize DCA filler bot

        Args:
            exchanges: List of exchange names (e.g. ['mexc', 'bybit', 'gate'])
            symbol: Symbol to buy (e.g. 'ETHUSDT')
            buy_amount_usdt: USDT amount to buy per exchange
            price_threshold: Buy when price drops below this value
            check_interval: Seconds between price checks (default 3600 = 1 hour)
            scraping_key: nexrade_req API key for rate-limit bypass
        """
        self.symbol = symbol
        self.buy_amount_usdt = buy_amount_usdt
        self.price_threshold = price_threshold
        self.check_interval = check_interval

        # Initialize spot aggregator
        config = {
            'exchanges': exchanges,
            'account_map': {'prefix': '_MAIN'},
        }
        if scraping_key:
            config['scraping'] = nexrade.http(scraping_key)

        self.spot = nexrade.Spot(config)
        self.precisions = {}

        self._load_precisions()

        print(f"[OK] DCA filler initialized")
        print(f"  Exchanges: {self.spot.list_auth()}")
        print(f"  Symbol: {symbol}")
        print(f"  Buy amount: ${buy_amount_usdt} per exchange")
        print(f"  Price threshold: ${price_threshold}")
        print(f"  Check interval: {check_interval}s ({check_interval // 60} min)")
        print()

    def _load_precisions(self):
        """Load precision data for all exchanges"""
        for exchange_name in self.spot.list_auth():
            exchange = self.spot[exchange_name]
            try:
                self.precisions[exchange_name] = exchange.get_precision(delay=10000)
            except Exception as e:
                print(f"  [X] {exchange_name} precision: {e}")
                self.precisions[exchange_name] = {}

    def get_precision(self, exchange_name: str) -> Optional[dict]:
        """Get precision data for symbol on an exchange"""
        return self.precisions.get(exchange_name, {}).get(self.symbol)

    def fill_token(self, exchange_name: str) -> bool:
        """
        Execute DCA buy on a single exchange

        Args:
            exchange_name: Exchange to buy on

        Returns:
            True if successful, False otherwise
        """
        exchange = self.spot[exchange_name]

        # Get precision
        precision = self.get_precision(exchange_name)
        if not precision:
            print(f"  [X] {exchange_name}: Missing precision data")
            return False

        price_precision = precision.get('pricePrecision', 2)
        qty_precision = precision.get('qtyPrecision', 8)

        # Get current price
        token_price = exchange.get_price(self.symbol, is_ask=False)
        if token_price == 0:
            print(f"  [X] {exchange_name}: Failed to get price")
            return False

        # Cancel existing buy orders
        exchange.cancel_side_orders(self.symbol, 'buy')

        # Calculate quantity
        qty = self.buy_amount_usdt / token_price
        qty = round(qty, qty_precision)

        print(f"  {exchange_name}: Buying {qty} @ ${token_price:.2f}")

        result = exchange.open_buy(
            symbol=self.symbol,
            qty=qty,
            price_precision=price_precision,
            bid_price=token_price,
        )
    
        if exchange.is_success(result):
            print(f"    [OK] Order placed")
            return True
        else:
            print(f"    [X] Order failed: {result}")
            return False

    def check_and_fill(self):
        """Check price and fill if below threshold"""
        # Get best bid price across all exchanges
        _, best_price = self.spot.best_bid(self.symbol)

        if best_price == 0:
            print(f"[{time.strftime('%H:%M:%S')}] Failed to get price")
            return

        print(f"[{time.strftime('%H:%M:%S')}] {self.symbol} price: ${best_price:.2f} (threshold: ${self.price_threshold:.2f})")

        if best_price <= self.price_threshold:
            print(f"  >>> Price below threshold! Executing DCA buy...")
            success_count = 0

            for exchange_name in self.spot.list_auth():
                if self.fill_token(exchange_name):
                    success_count += 1
                time.sleep(1)  # Small delay between exchanges

            print(f"  [OK] DCA executed on {success_count}/{len(self.spot.list_auth())} exchanges\n")
        else:
            print(f"  Price above threshold, waiting...\n")

    def main(self):
        """Main entry point - continuously monitor and execute DCA"""
        print(f"Starting DCA monitor...")
        print(f"Press Ctrl+C to stop\n")

        try:
            while True:
                self.check_and_fill()
                time.sleep(self.check_interval)

        except KeyboardInterrupt:
            print("\n[OK] DCA monitor stopped")


def main():
    """Example usage"""

    EXCHANGES = ['mexc', 'bybit', 'gate']
    SYMBOL = 'ETHUSDT'
    BUY_AMOUNT_USDT = 5  # Buy $5 worth per exchange
    PRICE_THRESHOLD = 2100  # Buy when ETH drops below $2100
    CHECK_INTERVAL = 3600  # Check every hour
    SCRAPING_KEY = None

    bot = StrategyTrading(
        exchanges=EXCHANGES,
        symbol=SYMBOL,
        buy_amount_usdt=BUY_AMOUNT_USDT,
        price_threshold=PRICE_THRESHOLD,
        check_interval=CHECK_INTERVAL,
        scraping_key=SCRAPING_KEY,
    )

    bot.main()


if __name__ == '__main__':
    main()
