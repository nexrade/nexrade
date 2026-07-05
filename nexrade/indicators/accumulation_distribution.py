"""
Accumulation/Distribution Line (A/D Line)

Classic volume indicator introduced by Marc Chaikin. Different from
ChaikinMoneyFlow (CMF) and OBV: A/D Line is the *running cumulative* of
MFM × Volume, while CMF is a *bounded* [-1, +1] ratio over a window.

    MFM_t = ((Close - Low) - (High - Close)) / (High - Low)
    A/D_t = A/D_{t-1} + MFM_t * Volume_t

Interpretation:
    Rising A/D with rising price  → trend confirmed by real buying.
    Rising A/D with falling price → bullish divergence (accumulation).
    Falling A/D with rising price → bearish divergence (distribution).
"""


class AccumulationDistribution:
    """
    Calculate the Accumulation/Distribution Line.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        ad = AccumulationDistribution()
        latest = ad.calculate_single(klines)
    """

    def __init__(self):
        """No configurable parameters."""
        pass

    def calculate(self, klines):
        """
        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, ad_value] or [] if insufficient data.
            A candle where high == low contributes 0 (MFM undefined);
            the A/D line is preserved (additive zero) and not seeded with
            raw volume, since MFM has no defined value in that case.
        """
        if not klines or len(klines) < 1:
            return []

        result = []
        ad_value = 0.0
        for k in klines:
            try:
                high = float(k[2])
                low = float(k[3])
                close = float(k[4])
                volume = float(k[5])
            except (TypeError, ValueError, IndexError):
                result.append([k[0], ad_value])
                continue

            if high > low and volume > 0:
                mfm = ((close - low) - (high - close)) / (high - low)
                ad_value += mfm * volume

            result.append([k[0], ad_value])

        return result

    def calculate_single(self, klines):
        """Returns the latest A/D value (0.0 if no data)."""
        history = self.calculate(klines)
        return history[-1][1] if history else 0.0
