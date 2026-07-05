"""
Bid-Ask Spread Analysis indicator
"""


class BidAskSpread:
    """
    Analyze bid-ask spread from orderbook data
    Measures market liquidity and volatility

    Input contract (from get_orderbook_normalize):
        orderbook = {'bids': [[price, quantity], ...],
                     'asks': [[price, quantity], ...]}
        bids sorted highest-first, asks sorted lowest-first.

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=20)
        spread = BidAskSpread()
        analysis = spread.calculate(orderbook)
    """

    def __init__(self):
        """
        No configurable parameters
        """
        pass

    def calculate(self, orderbook):
        """
        Calculate bid-ask spread metrics from orderbook

        Args:
            orderbook: Dict with 'bids' and 'asks' arrays
                      Format: {'bids': [[price, quantity], ...], 'asks': [[price, quantity], ...]}

        Returns:
            dict with keys:
                - spread_absolute: absolute spread (ask - bid)
                - spread_percentage: percentage spread
                - mid_price: mid price
                - best_bid: best bid price
                - best_ask: best ask price
        """
        if not orderbook or 'bids' not in orderbook or 'asks' not in orderbook:
            return {
                'spread_absolute': 0,
                'spread_percentage': 0,
                'mid_price': 0,
                'best_bid': 0,
                'best_ask': 0
            }

        bids = orderbook['bids']
        asks = orderbook['asks']

        if not bids or not asks:
            return {
                'spread_absolute': 0,
                'spread_percentage': 0,
                'mid_price': 0,
                'best_bid': 0,
                'best_ask': 0
            }

        best_bid = float(bids[0][0])
        best_ask = float(asks[0][0])

        spread_absolute = best_ask - best_bid
        mid_price = (best_bid + best_ask) / 2

        if mid_price == 0:
            spread_percentage = 0
        else:
            spread_percentage = (spread_absolute / mid_price) * 100

        return {
            'spread_absolute': spread_absolute,
            'spread_percentage': spread_percentage,
            'mid_price': mid_price,
            'best_bid': best_bid,
            'best_ask': best_ask
        }

    def calculate_depth_spread(self, orderbook, volume_threshold):
        """
        Calculate spread at specific volume threshold

        Args:
            orderbook: orderbook dict
            volume_threshold: volume to fill (e.g., 1.0 BTC)

        Returns:
            dict with execution prices for buy/sell at threshold
        """
        if not orderbook or 'bids' not in orderbook or 'asks' not in orderbook:
            return {'buy_price': 0, 'sell_price': 0, 'spread': 0}

        # Calculate average execution price for buying volume_threshold
        asks = orderbook['asks']
        buy_cost = 0
        buy_volume = 0
        for ask in asks:
            price = float(ask[0])
            volume = float(ask[1])

            if buy_volume + volume >= volume_threshold:
                remaining = volume_threshold - buy_volume
                buy_cost += remaining * price
                buy_volume = volume_threshold
                break
            else:
                buy_cost += volume * price
                buy_volume += volume

        if buy_volume == 0:
            avg_buy_price = 0
        else:
            avg_buy_price = buy_cost / buy_volume

        # Calculate average execution price for selling volume_threshold
        bids = orderbook['bids']
        sell_revenue = 0
        sell_volume = 0
        for bid in bids:
            price = float(bid[0])
            volume = float(bid[1])

            if sell_volume + volume >= volume_threshold:
                remaining = volume_threshold - sell_volume
                sell_revenue += remaining * price
                sell_volume = volume_threshold
                break
            else:
                sell_revenue += volume * price
                sell_volume += volume

        if sell_volume == 0:
            avg_sell_price = 0
        else:
            avg_sell_price = sell_revenue / sell_volume

        spread = avg_buy_price - avg_sell_price if avg_buy_price and avg_sell_price else 0

        return {
            'buy_price': avg_buy_price,
            'sell_price': avg_sell_price,
            'spread': spread
        }
