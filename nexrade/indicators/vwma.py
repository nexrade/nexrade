"""
Volume Weighted Moving Average (VWMA) indicator

VWMA weights each price by its volume, giving more importance to periods with
higher trading activity. Unlike VWAP which resets per session, VWMA is a
rolling window calculation similar to SMA/EMA.

Formula:
    VWMA = Σ(Close_i × Volume_i) / Σ(Volume_i)  over the last N periods

Use case: Identifies institutional accumulation/distribution zones better than
simple price averages. When price > VWMA and volume is rising, institutions
are buying. When price < VWMA on high volume, distribution is occurring.
"""


class VWMA:
    """
    Calculate Volume Weighted Moving Average

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        vwma = VWMA(period=20)
        values = vwma.calculate(klines)
        # [[timestamp, vwma_value], ...]

        # Or get just the latest value with signal info
        signal = vwma.calculate_single(klines)
        # {'vwma': 67890.12, 'close': 68000.0, 'is_above': True,
        #  'distance_pct': 0.16, 'volume': 123.4}
    """

    def __init__(self, period=20):
        """
        Args:
            period: Number of periods for VWMA calculation (default 20)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate VWMA from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, vwma_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period:
            return []

        result = []

        for i in range(self.period - 1, len(klines)):
            # Get window of the last 'period' candles
            window = klines[i - self.period + 1:i + 1]

            sum_pv = 0.0  # price × volume
            sum_vol = 0.0

            for k in window:
                try:
                    close = float(k[4])
                    volume = float(k[5])
                except (TypeError, ValueError, IndexError):
                    continue

                sum_pv += close * volume
                sum_vol += volume

            # Calculate VWMA, fallback to close if zero volume
            if sum_vol > 0:
                vwma = sum_pv / sum_vol
            else:
                try:
                    vwma = float(klines[i][4])  # fallback to close
                except (TypeError, ValueError, IndexError):
                    vwma = 0

            result.append([klines[i][0], vwma])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest VWMA value with additional signal info

        Returns:
            dict with keys:
              - vwma: float (latest VWMA value)
              - close: float (latest close price)
              - volume: float (latest candle volume)
              - is_above: bool (True if close >= vwma)
              - distance_pct: float ((close - vwma) / vwma * 100)
            Safe defaults (all 0) when insufficient data
        """
        empty = {
            'vwma': 0,
            'close': 0,
            'volume': 0,
            'is_above': False,
            'distance_pct': 0,
        }

        if not klines:
            return empty

        result = self.calculate(klines)
        if not result:
            return empty

        vwma = result[-1][1]

        try:
            close = float(klines[-1][4])
            volume = float(klines[-1][5])
        except (TypeError, ValueError, IndexError):
            return {**empty, 'vwma': vwma}

        if vwma == 0:
            distance_pct = 0.0
            is_above = close >= 0
        else:
            distance_pct = (close - vwma) / vwma * 100.0
            is_above = close >= vwma

        return {
            'vwma': vwma,
            'close': close,
            'volume': volume,
            'is_above': is_above,
            'distance_pct': distance_pct,
        }
