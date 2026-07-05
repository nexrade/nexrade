"""
VWAP (Volume-Weighted Average Price) indicator

Provides session VWAP that resets each day plus optional standard-deviation
bands around it. VWAP is the institutional reference price — it represents
the average price paid per unit of volume over the session, and is widely
used as a magnet for mean reversion and a benchmark for execution quality.
"""


class VWAP:
    """
    Calculate VWAP (Volume-Weighted Average Price) and optional VWAP bands.

    The session is anchored to a chosen period ('D' = daily, 'W' = weekly,
    'M' = monthly). When the anchor boundary changes, the cumulative values
    reset — that is the standard "session VWAP" behaviour used by most
    charting platforms and prop-trading desks.

    Typical Price (TP) = (High + Low + Close) / 3
    VWAP_t = Σ(TP_i * Volume_i) / Σ(Volume_i)  within the current session

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=200)
        vwap = VWAP(anchor='D', bands=True, num_std=2.0)
        result = vwap.calculate_single(klines)
        # {'vwap': 67890.12, 'upper': 68100.5, 'lower': 67679.7,
        #  'tp': 67850.0, 'volume': 123.4, 'is_above': True}
    """

    def __init__(self, anchor='D', bands=False, num_std=2.0):
        """
        Args:
            anchor: Session reset period.
                    'D' = daily (default), 'W' = weekly, 'M' = monthly,
                    'all' = single running cumulative (anchored to first candle).
            bands:  If True, also return ±num_std*stdev bands around VWAP.
                    Standard deviation is computed on the typical price within
                    the current session and weighted by volume (population stdev).
            num_std: Number of standard deviations for the bands (default 2.0).
        """
        self.anchor = anchor
        self.bands = bands
        self.num_std = num_std

    # ------------------------------------------------------------------ helpers

    def _session_key(self, timestamp_ms):
        """
        Reduce a millisecond timestamp to its session key, used to detect
        session rollovers.
        """
        if self.anchor == 'all':
            return 0
        ts = int(timestamp_ms) // 1000  # to seconds
        # UTC day / week / month boundaries — exchange klines are usually UTC.
        import time as _time
        try:
            t = _time.gmtime(ts)
        except Exception:
            return 0
        if self.anchor == 'D':
            return t.tm_year * 10000 + t.tm_mon * 100 + t.tm_mday
        if self.anchor == 'W':
            # ISO week-of-year for a UTC timestamp.
            from datetime import datetime, timezone
            try:
                iso = datetime.fromtimestamp(ts, tz=timezone.utc).isocalendar()
                iso_year, iso_week = iso[0], iso[1]
            except Exception:
                iso_year, iso_week = t.tm_year, 0
            return iso_year * 100 + iso_week
        if self.anchor == 'M':
            return t.tm_year * 100 + t.tm_mon
        return 0

    # ----------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Calculate VWAP (and optional bands) for every kline.

        Args:
            klines: List of [timestamp, open, high, low, close, volume,
                              quote_volume, trades_count]

        Returns:
            List of [timestamp, vwap, upper, lower, typical_price, volume]
            where upper/lower are 0 when bands=False. Empty list if klines
            is empty or missing required fields.
        """
        if not klines:
            return []

        result = []
        cum_pv = 0.0       # Σ (TP * Volume) — numerator of VWAP, also reused as Σ TP*Volume for variance
        cum_vol = 0.0      # Σ Volume        — denominator
        cum_tp_sq_v = 0.0  # Σ (TP^2 * Volume) — for weighted variance
        last_key = None

        for k in klines:
            try:
                ts = int(k[0])
                high = float(k[2])
                low = float(k[3])
                close = float(k[4])
                volume = float(k[5])
            except (TypeError, ValueError, IndexError):
                continue

            tp = (high + low + close) / 3.0

            key = self._session_key(ts)
            if last_key is None:
                last_key = key
            elif key != last_key:
                # New session — reset cumulative accumulators.
                cum_pv = 0.0
                cum_vol = 0.0
                cum_tp_sq_v = 0.0
                last_key = key

            cum_pv += tp * volume
            cum_vol += volume
            cum_tp_sq_v += (tp * tp) * volume

            if cum_vol <= 0:
                vwap = close
                upper = 0.0
                lower = 0.0
            else:
                vwap = cum_pv / cum_vol
                if self.bands and len(result) >= 1:
                    # Weighted population variance: Var = E[X^2] - (E[X])^2
                    mean = cum_pv / cum_vol
                    mean_sq = cum_tp_sq_v / cum_vol
                    var = mean_sq - mean * mean
                    if var < 0:
                        var = 0.0
                    std = var ** 0.5
                    upper = vwap + self.num_std * std
                    lower = vwap - self.num_std * std
                else:
                    upper = 0.0
                    lower = 0.0

            result.append([ts, vwap, upper, lower, tp, volume])

        return result

    def calculate_single(self, klines):
        """
        Return the latest VWAP values only.

        Returns:
            dict with keys:
              - vwap: float (latest VWAP value)
              - upper: float (upper band, 0 if bands disabled)
              - lower: float (lower band, 0 if bands disabled)
              - tp: float (latest typical price)
              - volume: float (latest candle volume)
              - is_above: bool (True if close >= vwap)
              - distance_pct: float ((close - vwap) / vwap * 100)
            Safe defaults (all 0) when no klines are provided.
        """
        empty = {
            'vwap': 0, 'upper': 0, 'lower': 0,
            'tp': 0, 'volume': 0,
            'is_above': False, 'distance_pct': 0,
        }
        if not klines:
            return empty

        history = self.calculate(klines)
        if not history:
            return empty

        ts, vwap, upper, lower, tp, volume = history[-1]

        try:
            close = float(klines[-1][4])
        except (TypeError, ValueError, IndexError):
            return {**empty, 'vwap': vwap, 'upper': upper, 'lower': lower,
                    'tp': tp, 'volume': volume}

        if vwap == 0:
            distance_pct = 0.0
            is_above = close >= 0
        else:
            distance_pct = (close - vwap) / vwap * 100.0
            is_above = close >= vwap

        return {
            'vwap': vwap,
            'upper': upper,
            'lower': lower,
            'tp': tp,
            'volume': volume,
            'is_above': is_above,
            'distance_pct': distance_pct,
        }

    # ----------------------------------------------------------------- helpers

    def get_session_vwap(self, klines, anchor_timestamp_ms=None):
        """
        Convenience: compute VWAP over a contiguous session containing the
        given timestamp. Returns just the vwap float, or 0 if not found.

        Args:
            klines: same format as calculate()
            anchor_timestamp_ms: timestamp to anchor the session. If None,
                                 uses the last kline's timestamp.

        Returns:
            float
        """
        if not klines:
            return 0
        if anchor_timestamp_ms is None:
            anchor_timestamp_ms = int(klines[-1][0])

        key = self._session_key(anchor_timestamp_ms)

        cum_pv = 0.0
        cum_vol = 0.0
        for k in klines:
            try:
                ts = int(k[0])
                high = float(k[2])
                low = float(k[3])
                close = float(k[4])
                volume = float(k[5])
            except (TypeError, ValueError, IndexError):
                continue
            if self._session_key(ts) != key:
                continue
            tp = (high + low + close) / 3.0
            cum_pv += tp * volume
            cum_vol += volume

        if cum_vol <= 0:
            return 0
        return cum_pv / cum_vol