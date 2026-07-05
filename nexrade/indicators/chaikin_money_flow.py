"""
CMF (Chaikin Money Flow) indicator

Combines price location within the candle's range with volume to estimate
buying/selling pressure. Developed by Marc Chaikin.

Money Flow Multiplier (MFM) = ((Close - Low) - (High - Close)) / (High - Low)
    range = -1 (close = low, pure sell pressure) to +1 (close = high, pure buy)
    when high == low, MFM defaults to 0.

Money Flow Volume (MFV) = MFM * Volume

CMF = Σ MFV (over period) / Σ Volume (over period)
    range: -1 (all selling) to +1 (all buying)

Interpretation:
    CMF > 0.05  → buying pressure (bullish)
    CMF > 0.20  → strong accumulation
    CMF < -0.05 → selling pressure (bearish)
    CMF < -0.20 → strong distribution
    Divergences between CMF and price are powerful reversal signals.
"""


class ChaikinMoneyFlow:
    """
    Calculate Chaikin Money Flow from kline data.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        cmf = ChaikinMoneyFlow(period=20)
        result = cmf.calculate_single(klines)
        # {'cmf': 0.12, 'mfm': 0.08, 'mfv': 9.6,
        #  'volume': 120.0, 'signal': 'bullish'}
    """

    def __init__(self, period=20):
        """
        Args:
            period: Number of periods for the CMF rolling sum (default 20).
        """
        self.period = period

    # ----------------------------------------------------------------- internals

    def _money_flow_multiplier(self, high, low, close):
        """MFM in [-1, 1]. Returns 0 when range is zero."""
        hl_range = high - low
        if hl_range <= 0:
            return 0.0
        return ((close - low) - (high - close)) / hl_range

    @staticmethod
    def _classify(value):
        """Map a CMF value to a human-readable regime label."""
        if value > 0.20:
            return 'strong_buying'
        if value > 0.05:
            return 'buying'
        if value < -0.20:
            return 'strong_selling'
        if value < -0.05:
            return 'selling'
        return 'neutral'

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate CMF history.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, cmf, mfm, mfv, volume] or empty list if
            insufficient data (< period + 1 candles).
        """
        if not klines or len(klines) < self.period + 1:
            return []

        # Pre-compute per-bar MFM and MFV
        per_bar = []
        for k in klines:
            try:
                ts = int(k[0])
                high = float(k[2])
                low = float(k[3])
                close = float(k[4])
                volume = float(k[5])
            except (TypeError, ValueError, IndexError):
                continue

            mfm = self._money_flow_multiplier(high, low, close)
            mfv = mfm * volume
            per_bar.append((ts, mfm, mfv, volume))

        if len(per_bar) < self.period + 1:
            return []

        result = []
        # Initial window covers bars [0 .. period-1]; the first CMF output
        # is labelled with bar `period`'s timestamp (window = bars that
        # precede it). Then we slide the window forward by one bar at a time.
        sum_mfv = sum(bar[2] for bar in per_bar[:self.period])
        sum_vol = sum(bar[3] for bar in per_bar[:self.period])

        for i in range(self.period, len(per_bar)):
            ts, mfm, mfv, vol = per_bar[i]
            if sum_vol <= 0:
                cmf = 0.0
            else:
                cmf = sum_mfv / sum_vol
            result.append([ts, cmf, mfm, mfv, vol])

            # Slide the window: drop per_bar[i - period], add per_bar[i].
            leaving_mfv = per_bar[i - self.period][2]
            leaving_vol = per_bar[i - self.period][3]
            sum_mfv = sum_mfv - leaving_mfv + mfv
            sum_vol = sum_vol - leaving_vol + vol

        return result

    def calculate_single(self, klines):
        """
        Return only the latest CMF values.

        Returns:
            dict with keys:
              - cmf: float in [-1, 1] (0 if insufficient data)
              - mfm: float in [-1, 1] (latest money flow multiplier)
              - mfv: float (latest money flow volume)
              - volume: float (latest candle volume)
              - signal: str ('strong_buying' | 'buying' | 'neutral'
                              | 'selling' | 'strong_selling')
            Safe defaults (all 0, 'neutral') when insufficient data.
        """
        empty = {
            'cmf': 0, 'mfm': 0, 'mfv': 0, 'volume': 0,
            'signal': 'neutral',
        }
        history = self.calculate(klines)
        if not history:
            return empty

        ts, cmf, mfm, mfv, volume = history[-1]
        return {
            'cmf': cmf,
            'mfm': mfm,
            'mfv': mfv,
            'volume': volume,
            'signal': self._classify(cmf),
        }

    # ----------------------------------------------------------------- helpers

    def detect_divergence(self, klines, lookback=20):
        """
        Detect simple price-vs-CMF divergence over the last `lookback` bars.

        Returns:
            dict with keys:
              - divergence: 'bullish' | 'bearish' | 'none'
              - price_trend: 'up' | 'down'
              - cmf_trend: 'up' | 'down'
            Bullish divergence: price making lower lows, CMF making higher lows.
            Bearish divergence: price making higher highs, CMF making lower highs.
        """
        empty_div = {
            'divergence': 'none',
            'price_trend': 'none',
            'cmf_trend': 'none',
        }
        if not klines or len(klines) < lookback + 1:
            return empty_div

        history = self.calculate(klines)
        if len(history) < lookback:
            return empty_div

        # Compare first half vs second half of the lookback window
        mid = lookback // 2
        recent_close = float(klines[-1][4])
        mid_close = float(klines[-1 - mid][4])
        recent_cmf = history[-1][1]
        mid_cmf = history[-1 - mid][1] if len(history) > mid else history[0][1]

        if recent_close > mid_close and recent_cmf < mid_cmf:
            return {
                'divergence': 'bearish',
                'price_trend': 'up',
                'cmf_trend': 'down',
            }
        if recent_close < mid_close and recent_cmf > mid_cmf:
            return {
                'divergence': 'bullish',
                'price_trend': 'down',
                'cmf_trend': 'up',
            }
        return empty_div