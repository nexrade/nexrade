"""
Volume Profile - orderbook-based indicator
"""


class VolumeProfile:
    """
    Calculate Volume Profile from orderbook data
    Shows distribution of volume at different price levels

    Input contract (from get_orderbook_normalize):
        orderbook = {'bids': [[price, quantity], ...],
                     'asks': [[price, quantity], ...]}

    Usage:
        orderbook = exchange.get_orderbook_normalize('BTCUSDT', limit=50)
        vp = VolumeProfile(levels=20)
        profile = vp.calculate(orderbook)
    """

    def __init__(self, levels=20):
        """
        Args:
            levels: Number of price levels to group into (default 20)
        """
        self.levels = levels

    def calculate(self, orderbook):
        """
        Calculate volume profile from orderbook

        Args:
            orderbook: Dict with 'bids' and 'asks' arrays

        Returns:
            dict with keys:
                - profile: list of [price_level, bid_volume, ask_volume, total_volume]
                - poc: Price of Control (highest volume level)
                - value_area_high: High of value area (70% of volume)
                - value_area_low: Low of value area (70% of volume)
        """
        if not orderbook or 'bids' not in orderbook or 'asks' not in orderbook:
            return {
                'profile': [],
                'poc': 0,
                'value_area_high': 0,
                'value_area_low': 0
            }

        bids = orderbook['bids']
        asks = orderbook['asks']

        if not bids or not asks:
            return {
                'profile': [],
                'poc': 0,
                'value_area_high': 0,
                'value_area_low': 0
            }

        # Get price range
        highest_ask = float(asks[-1][0]) if len(asks) > 0 else float(asks[0][0])
        lowest_bid = float(bids[-1][0]) if len(bids) > 0 else float(bids[0][0])
        price_range = highest_ask - lowest_bid

        if price_range == 0:
            return {
                'profile': [],
                'poc': 0,
                'value_area_high': 0,
                'value_area_low': 0
            }

        level_size = price_range / self.levels

        # Initialize levels
        volume_levels = []
        for i in range(self.levels):
            level_price = lowest_bid + (level_size * i) + (level_size / 2)
            volume_levels.append({
                'price': level_price,
                'bid_volume': 0,
                'ask_volume': 0,
                'total_volume': 0
            })

        # Aggregate bid volumes
        for bid in bids:
            price = float(bid[0])
            volume = float(bid[1])
            level_idx = int((price - lowest_bid) / level_size)
            # Clamp the top boundary: a bid sitting exactly at highest_ask
            # produces level_idx == self.levels, which would silently drop
            # that level's volume before the fix.
            if level_idx >= self.levels:
                level_idx = self.levels - 1
            if level_idx >= 0:
                volume_levels[level_idx]['bid_volume'] += volume

        # Aggregate ask volumes
        for ask in asks:
            price = float(ask[0])
            volume = float(ask[1])
            level_idx = int((price - lowest_bid) / level_size)
            if level_idx >= self.levels:
                level_idx = self.levels - 1
            if level_idx >= 0:
                volume_levels[level_idx]['ask_volume'] += volume

        # Calculate total volume per level
        for level in volume_levels:
            level['total_volume'] = level['bid_volume'] + level['ask_volume']

        # Find POC (Point of Control - highest volume)
        poc_level = max(volume_levels, key=lambda x: x['total_volume'])
        poc = poc_level['price']

        # Calculate value area (70% of total volume)
        total_volume = sum(level['total_volume'] for level in volume_levels)
        target_volume = total_volume * 0.7

        # Sort by volume descending
        sorted_levels = sorted(volume_levels, key=lambda x: x['total_volume'], reverse=True)

        # Find levels that make up 70% of volume
        value_area_volume = 0
        value_area_levels = []
        for level in sorted_levels:
            value_area_levels.append(level)
            value_area_volume += level['total_volume']
            if value_area_volume >= target_volume:
                break

        # Get high and low of value area
        if value_area_levels:
            value_area_high = max(level['price'] for level in value_area_levels)
            value_area_low = min(level['price'] for level in value_area_levels)
        else:
            value_area_high = 0
            value_area_low = 0

        # Build profile output
        profile = [
            [level['price'], level['bid_volume'], level['ask_volume'], level['total_volume']]
            for level in volume_levels
        ]

        return {
            'profile': profile,
            'poc': poc,
            'value_area_high': value_area_high,
            'value_area_low': value_area_low
        }
