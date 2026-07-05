"""
OBV (On-Balance Volume) indicator
"""


class OBV:
    """
    Calculate On-Balance Volume - cumulative volume indicator

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        obv = OBV()
        values = obv.calculate(klines)
        # values = [timestamp, obv_value]
    """

    def __init__(self):
        """
        OBV has no configurable parameters
        """
        pass

    def calculate(self, klines):
        """
        Calculate OBV from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, obv_value] or empty list if insufficient data
        """
        if not klines or len(klines) < 2:
            return []

        result = []
        # Granville's definition: OBV starts at 0 for the first bar (there
        # is no prior close to compare), and accumulates from bar 1 onward.
        obv_value = 0.0
        result.append([klines[0][0], obv_value])

        # Calculate OBV for subsequent candles
        for i in range(1, len(klines)):
            current_close = float(klines[i][4])
            prev_close = float(klines[i - 1][4])
            volume = float(klines[i][5])

            if current_close > prev_close:
                # Price up - add volume
                obv_value += volume
            elif current_close < prev_close:
                # Price down - subtract volume
                obv_value -= volume
            # If price unchanged, OBV stays same

            result.append([klines[i][0], obv_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest OBV value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
