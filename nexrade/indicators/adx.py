"""
ADX (Average Directional Index) indicator
"""


class ADX:
    """
    Calculate ADX - measures trend strength (0-100)

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        adx = ADX(period=14)
        values = adx.calculate(klines)
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for ADX calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate ADX from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, adx, +DI, -DI] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period * 2 + 1:
            return []

        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]

        # Calculate True Range, +DM, -DM
        tr_list = []
        plus_dm_list = []
        minus_dm_list = []

        for i in range(1, len(klines)):
            high = highs[i]
            low = lows[i]
            prev_high = highs[i - 1]
            prev_low = lows[i - 1]
            prev_close = closes[i - 1]

            # True Range
            tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close)
            )
            tr_list.append(tr)

            # Directional Movement
            up_move = high - prev_high
            down_move = prev_low - low

            plus_dm = up_move if up_move > down_move and up_move > 0 else 0
            minus_dm = down_move if down_move > up_move and down_move > 0 else 0

            plus_dm_list.append(plus_dm)
            minus_dm_list.append(minus_dm)

        if len(tr_list) < self.period:
            return []

        # Smooth TR, +DM, -DM
        smoothed_tr = sum(tr_list[:self.period])
        smoothed_plus_dm = sum(plus_dm_list[:self.period])
        smoothed_minus_dm = sum(minus_dm_list[:self.period])

        plus_di_list = []
        minus_di_list = []
        dx_list = []

        # First smoothed values
        plus_di = (smoothed_plus_dm / smoothed_tr * 100) if smoothed_tr != 0 else 0
        minus_di = (smoothed_minus_dm / smoothed_tr * 100) if smoothed_tr != 0 else 0
        plus_di_list.append(plus_di)
        minus_di_list.append(minus_di)

        di_sum = plus_di + minus_di
        dx = (abs(plus_di - minus_di) / di_sum * 100) if di_sum != 0 else 0
        dx_list.append(dx)

        # Calculate smoothed values for remaining periods
        for i in range(self.period, len(tr_list)):
            smoothed_tr = smoothed_tr - (smoothed_tr / self.period) + tr_list[i]
            smoothed_plus_dm = smoothed_plus_dm - (smoothed_plus_dm / self.period) + plus_dm_list[i]
            smoothed_minus_dm = smoothed_minus_dm - (smoothed_minus_dm / self.period) + minus_dm_list[i]

            plus_di = (smoothed_plus_dm / smoothed_tr * 100) if smoothed_tr != 0 else 0
            minus_di = (smoothed_minus_dm / smoothed_tr * 100) if smoothed_tr != 0 else 0
            plus_di_list.append(plus_di)
            minus_di_list.append(minus_di)

            di_sum = plus_di + minus_di
            dx = (abs(plus_di - minus_di) / di_sum * 100) if di_sum != 0 else 0
            dx_list.append(dx)

        if len(dx_list) < self.period:
            return []

        # Calculate ADX (smoothed DX)
        result = []
        adx = sum(dx_list[:self.period]) / self.period
        idx = self.period * 2 - 1
        result.append([klines[idx][0], adx, plus_di_list[self.period - 1], minus_di_list[self.period - 1]])

        for i in range(self.period, len(dx_list)):
            adx = ((adx * (self.period - 1)) + dx_list[i]) / self.period
            idx = self.period + i
            result.append([klines[idx][0], adx, plus_di_list[i], minus_di_list[i]])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest ADX values

        Returns:
            dict with keys: adx, plus_di, minus_di (or all 0 if insufficient data)
        """
        result = self.calculate(klines)
        if not result:
            return {'adx': 0, 'plus_di': 0, 'minus_di': 0}

        latest = result[-1]
        return {
            'adx': latest[1],
            'plus_di': latest[2],
            'minus_di': latest[3]
        }
