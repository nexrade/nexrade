"""
Order Flow Imbalance - orderbook-based indicator
"""


class OrderFlowImbalance:
    """
    Calculate Order Flow Imbalance from orderbook data
    Measures buy vs sell pressure in the orderbook

    Usage:
        orderbook = exchange.get_orderbook('BTCUSDT', limit=20)
        ofi = OrderFlowImbalance(depth=10)
        imbalance = ofi.calculate(orderbook)
        # imbalance > 0 = buying pressure, < 0 = selling pressure
    """

    def __init__(self, depth=10):
        """
        Args:
            depth: Number of price levels to analyze (default 10)
        """
        self.depth = depth

    def calculate(self, orderbook):
        """
        Calculate order flow imbalance from orderbook data

        Args:
            orderbook: Dict with 'bids' and 'asks' arrays
                       Format from get_orderbook_normalize():
                           {'bids': [[price, quantity], ...],
                            'asks': [[price, quantity], ...]}
                       bids are sorted highest-first, asks lowest-first.

        Returns:
            dict with keys:
                - imbalance: float (-1 to 1, positive = buy pressure)
                - bid_volume: total bid volume
                - ask_volume: total ask volume
                - ratio: bid/ask ratio
        """
        if not orderbook or not isinstance(orderbook, dict) \
                or 'bids' not in orderbook or 'asks' not in orderbook:
            return {'imbalance': 0, 'bid_volume': 0, 'ask_volume': 0, 'ratio': 1}

        bids = orderbook.get('bids') or []
        asks = orderbook.get('asks') or []
        bids = bids[:self.depth]
        asks = asks[:self.depth]

        if not bids or not asks:
            return {'imbalance': 0, 'bid_volume': 0, 'ask_volume': 0, 'ratio': 1}

        # Sum volumes — defensive against malformed levels (None, missing fields)
        bid_volume = 0.0
        for bid in bids:
            try:
                if bid is None:
                    continue
                bid_volume += float(bid[1])
            except (TypeError, ValueError, IndexError):
                continue

        ask_volume = 0.0
        for ask in asks:
            try:
                if ask is None:
                    continue
                ask_volume += float(ask[1])
            except (TypeError, ValueError, IndexError):
                continue

        # Calculate imbalance (-1 to 1)
        total_volume = bid_volume + ask_volume
        if total_volume == 0:
            imbalance = 0
        else:
            imbalance = (bid_volume - ask_volume) / total_volume

        # Calculate ratio
        if ask_volume == 0:
            ratio = float('inf') if bid_volume > 0 else 1
        else:
            ratio = bid_volume / ask_volume

        return {
            'imbalance': imbalance,
            'bid_volume': bid_volume,
            'ask_volume': ask_volume,
            'ratio': ratio
        }

    def calculate_weighted(self, orderbook):
        """
        Calculate weighted order flow imbalance (closer levels weighted higher)

        Returns:
            dict with keys: imbalance, weighted_bid, weighted_ask
        """
        if not orderbook or 'bids' not in orderbook or 'asks' not in orderbook:
            return {'imbalance': 0, 'weighted_bid': 0, 'weighted_ask': 0}

        bids = orderbook.get('bids') or []
        asks = orderbook.get('asks') or []
        bids = bids[:self.depth]
        asks = asks[:self.depth]

        if not bids or not asks:
            return {'imbalance': 0, 'weighted_bid': 0, 'weighted_ask': 0}

        # Validate top-of-book before computing mid; malformed entries return zeros
        try:
            top_bid_price = float(bids[0][0])
            top_ask_price = float(asks[0][0])
        except (TypeError, ValueError, IndexError):
            return {'imbalance': 0, 'weighted_bid': 0, 'weighted_ask': 0}

        if top_bid_price <= 0 or top_ask_price <= 0:
            return {'imbalance': 0, 'weighted_bid': 0, 'weighted_ask': 0}

        mid_price = (top_bid_price + top_ask_price) / 2

        weighted_bid = 0.0
        weighted_ask = 0.0

        for bid in bids:
            try:
                if bid is None:
                    continue
                price = float(bid[0])
                volume = float(bid[1])
            except (TypeError, ValueError, IndexError):
                continue
            distance = abs(mid_price - price) / mid_price
            weight = 1 / (1 + distance * 10)  # Exponential decay
            weighted_bid += volume * weight

        for ask in asks:
            try:
                if ask is None:
                    continue
                price = float(ask[0])
                volume = float(ask[1])
            except (TypeError, ValueError, IndexError):
                continue
            distance = abs(price - mid_price) / mid_price
            weight = 1 / (1 + distance * 10)
            weighted_ask += volume * weight

        total = weighted_bid + weighted_ask
        if total == 0:
            imbalance = 0
        else:
            imbalance = (weighted_bid - weighted_ask) / total

        return {
            'imbalance': imbalance,
            'weighted_bid': weighted_bid,
            'weighted_ask': weighted_ask
        }
