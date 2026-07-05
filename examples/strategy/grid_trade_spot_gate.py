import gc
import json
import os
import sys
import time
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nexrade.sdk.spot.gate import GateSpotSdk
from nexrade.sdk.base import Base
from nexrade.utils.redis_cache import RedisCacheManager
from nexrade.utils import common
from datetime import datetime

# Constants
SIDE_BUY = 'buy'
SIDE_SELL = 'sell'
QUOTE_USDT = 'USDT'
QUOTE_USDC = 'USDC'

class StrategyTrading(Base):
    def __init__(self, title: str, account, min_profit_percentage=0.5, grid_distance=0.3,
                 base_amount=10, time_sleep=30, enable=True, **kwargs):
        """
        Simple spot grid trading bot

        Args:
            title: Bot title
            account: Account name from env
            min_profit_percentage: Minimum profit % to sell (default 0.5%)
            grid_distance: Distance % between buy orders (default 0.3%)
            base_amount: USDT amount per order (default 10)
            time_sleep: Sleep time between cycles (default 30s)
            enable: Enable trading
        """
        self.title = title
        self.env_account = account

        # Define symbols here - edit this dict to change trading pairs
        self.symbols = {
            'BTCUSDT': (50000, 76000),
            'ETHUSDT': (2000, 2400),
            'SOLUSDT': (100, 101),
        }

        self.account_api = json.loads(os.environ['BOT_ACCOUNT'])[account]
        self.logger = kwargs.get('logger')
        self.time_sleep = time_sleep
        self.enable = enable
        self.min_profit_percentage = min_profit_percentage
        self.grid_distance = grid_distance
        self.base_amount = base_amount

        self.redis_cache = kwargs.get('singletons', {}).get('redis') or RedisCacheManager.get_instance(0)
        self.scraping = kwargs.get('singletons', {}).get('scraping')  or builder.create_scraping(False)

        self.api_key = self.account_api['API_KEY']
        self.api_secret = self.account_api['API_SECRET']

        self.spot_client = GateSpotSdk({
            'api_key': self.api_key,
            'secret': self.api_secret,
            'debug': True,
            'logger': self.logger,
            'scraping': self.scraping
        })

        self.should_stop = False

        # Initialize symbol details for all symbols
        self.symbol_details_cache = {}
        for symbol in self.symbols.keys():
            precision = self.spot_client.get_precision(symbol)
            if symbol in precision:
                self.symbol_details_cache[symbol] = {
                    'pricePrecision': precision[symbol]['pricePrecision'],
                    'qtyPrecision': precision[symbol]['qtyPrecision'],
                    'minStepPrice': precision[symbol]['minStepPrice'],
                    'minTradeQty': precision[symbol]['mintradingQty'],
                    'minTradeAmount': precision[symbol]['mintradeAmount'],
                    'baseCurrency': common.get_token_name(symbol)
                }

        self.log(f"Grid Spot Trading Bot initialized")
        self.log(f"Symbols: {list(self.symbols.keys())}")
        self.log(f"Min Profit: {min_profit_percentage}%, Grid Distance: {grid_distance}%, Base Amount: {base_amount} USDT")

    def get_spot_balance(self, currency='USDT'):
        """Get available spot balance"""
        total, available = self.spot_client.get_balance(currency)
        return available

    def get_open_orders(self, symbol):
        """Get open orders for a symbol"""
        orders = self.spot_client.get_open_orders(symbol)
        if self.spot_client.is_success(orders):
            return orders
        return []

    def cancel_all_orders_for_symbol(self, symbol):
        """Cancel all open orders for a symbol"""
        open_orders = self.get_open_orders(symbol)
        for order in open_orders:
            order_id = order.get('id')
            if order_id:
                self.spot_client.cancel_order(symbol, order_id)
                self.log(f"Cancelled order {order_id} for {symbol}")

    def place_order(self, symbol, side, price, qty, price_precision):
        """Place a limit order"""
        if side == SIDE_BUY:
            result = self.spot_client.open_buy_skip_existing(symbol, qty, price_precision, price)
        else:
            result = self.spot_client.open_sell(symbol, qty, price_precision, price)

        if self.spot_client.is_success(result):
            self.log(f"✅ {side.upper()} {symbol}: {qty} @ {price}")
            return result
        else:
            self.log(f"❌ {side.upper()} failed {symbol}: {result}")
            return None

    def get_symbol_balance(self, symbol):
        """Get balance of base currency for a symbol"""
        if symbol not in self.symbol_details_cache:
            return 0
        base_currency = self.symbol_details_cache[symbol]['baseCurrency']
        total, available = self.spot_client.get_balance(base_currency)
        return available

    def is_price_in_range(self, symbol, price):
        """Check if price is within configured range for symbol"""
        price_range = self.symbols.get(symbol)

        # No range specified = always trade
        if price_range is None:
            return True

        # Range specified as tuple (min, max)
        if isinstance(price_range, tuple) and len(price_range) == 2:
            min_price, max_price = price_range
            if min_price is not None and price < min_price:
                return False
            if max_price is not None and price > max_price:
                return False

        return True

    def process_symbol(self, symbol, usdt_balance):
        """Process one symbol: place buy orders and sell orders"""
        if symbol not in self.symbol_details_cache:
            return

        details = self.symbol_details_cache[symbol]
        price_precision = details['pricePrecision']
        qty_precision = details['qtyPrecision']
        min_trade_amount = details['minTradeAmount']

        if self.base_amount < min_trade_amount * 1.1:
            return

        current_price = self.spot_client.get_price(symbol)
        if current_price == 0:
            return

        if not self.is_price_in_range(symbol, current_price):
            return

        open_orders = self.get_open_orders(symbol)
        buy_orders = [o for o in open_orders if o.get('side') == SIDE_BUY]

        base_balance = self.get_symbol_balance(symbol)

        # Place buy orders if we have USDT and not too many buy orders
        if usdt_balance >= self.base_amount and len(buy_orders) < 3:
            qty = float(common.caculator_quantily(self.base_amount, current_price, qty_precision))
            if qty > 0:
                buy_price = common.add_percentage(current_price, -self.grid_distance)
                self.place_order(symbol, SIDE_BUY, buy_price, qty, price_precision)

        # Place sell orders with minimum amount if we have base currency
        base_value_usdt = base_balance * current_price
        if base_value_usdt >= min_trade_amount:
            sell_price = common.add_percentage(current_price, self.min_profit_percentage)
            # Use minimum amount for each sell order, not entire balance
            sell_qty = float(common.caculator_quantily(self.base_amount, current_price, qty_precision))
            if sell_qty > 0:
                self.place_order(symbol, SIDE_SELL, sell_price, sell_qty, price_precision)

    def main(self):
        self.log(f'Account: {self.env_account}')

        while True:
            try:
                start_time = datetime.now().timestamp()

                if not self.symbols:
                    self.log("No symbols configured, waiting...")
                    time.sleep(self.time_sleep)
                    continue

                self.log(f"Trading {len(self.symbols)} symbols")

                # Fetch USDT balance once per cycle
                usdt_balance = self.get_spot_balance(QUOTE_USDT)

                for symbol in self.symbols.keys():
                    if QUOTE_USDC in symbol:
                        continue

                    self.process_symbol(symbol, usdt_balance)

                end_time = datetime.now().timestamp()
                elapsed_time = end_time - start_time
                sleep_duration = max(0, self.time_sleep - elapsed_time)

                self.log(f"Cycle complete, sleeping {sleep_duration:.1f}s")
                gc.collect()

                if sleep_duration > 0:
                    self.sleep_custom(sleep_duration)

            except Exception as e:
                self.log(f"Error in main loop: {e}")
                time.sleep(self.time_sleep)

def main():
    title = "GATE_SPOT_GRID#"
    import env

    min_profit = 0.25
    grid_distance = 0.01
    base_amount = 4.5

    bot = StrategyTrading(
        title,
        'GATE_MAIN',
        min_profit_percentage=min_profit,
        grid_distance=grid_distance,
        base_amount=base_amount,
        time_sleep=120
    )
    bot.main()

if __name__ == "__main__":
    main()
