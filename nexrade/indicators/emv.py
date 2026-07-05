"""
Ease of Movement (EMV) indicator

EMV relates price change to volume, identifying how easily price moves up or
down. High positive values indicate price is rising easily (low volume needed
for the move), while negative values indicate selling pressure. Near-zero
values suggest price is moving with difficulty (high volume, little movement).

Formula:
    Distance Moved = ((High + Low) / 2) - ((Prior High + Prior Low) / 2)
    Box Ratio = (Volume / scale) / (High - Low)
    EMV = Distance Moved / Box Ratio

The scale factor normalizes volume to match price magnitude. A 14-period SMA
is typically applied to smooth the raw EMV values.

Use case: Divergences between EMV and price can signal reversals. Rising price
on falling EMV suggests the move is running out of steam. Rising EMV confirms
trend strength.
"""


class EMV:
    """
    Calculate Ease of Movement (EMV) indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        emv = EMV(period=14, scale=1000000)
        values = emv.calculate(klines)
        # [[timestamp, emv_value, emv_sma], ...]

        # Or get just the latest value
        signal = emv.calculate_single(klines)
        # {'emv': 0.45, 'emv_sma': 0.38, 'signal': 'bullish'}
    """

    def __init__(self, period=14, scale=1000000):
        """
        Args:
            period: Number of periods for EMV smoothing (default 14)
            scale: Volume scaling factor to normalize box ratio (default 1,000,000).
                   Adjust based on typical volume levels of your market:
                   - Crypto: 100,000 to 10,000,000
                   - Stocks: 1,000,000
                   Higher scale = larger EMV values
        """
        self.period = period
        self.scale = scale

    def calculate(self, klines):
        """
        Calculate EMV from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, emv_raw, emv_sma] or empty list if insufficient data.
            emv_raw is the single-period EMV, emv_sma is the smoothed signal line.
        """
        if not klines or len(klines) < 2:
            return []

        # Calculate raw EMV values
        raw_emv = []

        for i in range(1, len(klines)):
            try:
                # Current candle
                high = float(klines[i][2])
                low = float(klines[i][3])
                volume = float(klines[i][5])
                ts = klines[i][0]

                # Prior candle
                prior_high = float(klines[i-1][2])
                prior_low = float(klines[i-1][3])
            except (TypeError, ValueError, IndexError):
                continue

            # Distance moved (midpoint difference)
            mid = (high + low) / 2.0
            prior_mid = (prior_high + prior_low) / 2.0
            distance_moved = mid - prior_mid

            # Box ratio (volume scaled by price range)
            range_val = high - low

            if range_val == 0 or volume == 0:
                # Avoid division by zero - no movement or no volume
                emv_val = 0.0
            else:
                box_ratio = (volume / self.scale) / range_val
                if box_ratio == 0:
                    emv_val = 0.0
                else:
                    emv_val = distance_moved / box_ratio

            raw_emv.append([ts, emv_val])

        if not raw_emv:
            return []

        # Apply SMA smoothing to raw EMV
        result = []

        if len(raw_emv) < self.period:
            # Not enough data for full SMA, return raw values with 0 for SMA
            for ts, emv_val in raw_emv:
                result.append([ts, emv_val, 0])
        else:
            # Calculate SMA over the raw EMV values
            for i in range(len(raw_emv)):
                ts, emv_val = raw_emv[i]

                if i < self.period - 1:
                    # Not enough history for SMA yet
                    result.append([ts, emv_val, 0])
                else:
                    # Calculate SMA of last 'period' EMV values
                    window = raw_emv[i - self.period + 1:i + 1]
                    sma = sum(val for _, val in window) / self.period
                    result.append([ts, emv_val, sma])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest EMV value with signal interpretation

        Returns:
            dict with keys:
              - emv: float (latest raw EMV value)
              - emv_sma: float (smoothed EMV signal line)
              - signal: str ('bullish', 'bearish', 'neutral')
                   'bullish' = emv_sma > 0 and emv > emv_sma (accelerating up)
                   'bearish' = emv_sma < 0 and emv < emv_sma (accelerating down)
                   'neutral' = otherwise
              - strength: str ('strong', 'weak', 'none') based on |emv_sma|
            Safe defaults when insufficient data
        """
        empty = {
            'emv': 0,
            'emv_sma': 0,
            'signal': 'none',
            'strength': 'none',
        }

        if not klines or len(klines) < 2:
            return empty

        result = self.calculate(klines)
        if not result:
            return empty

        ts, emv, emv_sma = result[-1]

        # Determine signal
        if emv_sma > 0 and emv > emv_sma:
            signal = 'bullish'
        elif emv_sma < 0 and emv < emv_sma:
            signal = 'bearish'
        else:
            signal = 'neutral'

        # Determine strength based on absolute SMA value
        # Threshold is subjective - adjust based on your market
        abs_sma = abs(emv_sma)
        if abs_sma > 1.0:
            strength = 'strong'
        elif abs_sma > 0.1:
            strength = 'weak'
        else:
            strength = 'none'

        return {
            'emv': emv,
            'emv_sma': emv_sma,
            'signal': signal,
            'strength': strength,
        }
