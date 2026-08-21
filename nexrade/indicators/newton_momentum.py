"""
Newton's Laws of Motion — market momentum as physics.

Treat price like a moving object and volume like its mass:

* **Velocity**     = rate of price change (1st derivative).
* **Acceleration** = rate of change of velocity (2nd derivative).
* **Mass**         = volume (participation / "weight" behind the move).
* **Momentum**     = mass x velocity  (Newton's p = m*v).
* **Force**        = mass x acceleration (Newton's F = m*a).
* **Inertia**      = Newton's 1st law: a trend in motion tends to stay in
  motion. Measured as how consistently recent velocity keeps the same sign.

Reading them together:
    velocity > 0, acceleration > 0  → accelerating uptrend (strongest)
    velocity > 0, acceleration < 0  → uptrend still rising but losing thrust
    velocity < 0, acceleration < 0  → accelerating downtrend
    velocity < 0, acceleration > 0  → downtrend braking (possible bottom)
High inertia means the current direction tends to persist.

Input contract (from get_kline_normalize):
    klines = [[timestamp, open, high, low, close, volume,
               quote_volume, trades_count], ...]
"""


class NewtonMomentum:
    """
    Physics-style momentum: velocity, acceleration, momentum, force, inertia.

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        nm = NewtonMomentum(period=10)
        result = nm.calculate(klines)
        # {
        #   'velocity':     0.0042,   # smoothed % change per bar
        #   'acceleration': 0.0007,   # change of velocity
        #   'momentum':     1234.5,   # volume-weighted velocity
        #   'force':        210.3,    # volume-weighted acceleration
        #   'inertia':      0.9,      # 0..1 direction persistence
        #   'trend':        'up',
        #   'signal':       'accelerating_up',
        # }
    """

    def __init__(self, period=10):
        """
        Args:
            period: smoothing window (SMA) for velocity/acceleration/momentum
                    and the lookback for inertia (default 10).
        """
        self.period = max(2, int(period))

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _series(klines):
        closes, volumes = [], []
        for k in klines:
            try:
                closes.append(float(k[4]))
                volumes.append(float(k[5]))
            except (TypeError, ValueError, IndexError):
                continue
        return closes, volumes

    @staticmethod
    def _sma(values, n):
        if not values or n <= 0:
            return 0.0
        tail = values[-n:]
        return sum(tail) / len(tail)

    # --------------------------------------------------------------- calculate

    def calculate(self, klines):
        """
        Compute the physics momentum readings from klines.

        Returns:
            dict — see class docstring. Zeroed with ``signal='insufficient_data'``
            when there are too few candles.
        """
        empty = {
            'velocity': 0.0,
            'acceleration': 0.0,
            'momentum': 0.0,
            'force': 0.0,
            'inertia': 0.0,
            'trend': 'flat',
            'signal': 'insufficient_data',
        }
        closes, volumes = self._series(klines or [])
        if len(closes) < self.period + 2 or len(volumes) < len(closes):
            return empty

        # Velocity: per-bar percentage change (scale-independent).
        velocity = []
        for i in range(1, len(closes)):
            if closes[i - 1] > 0:
                velocity.append(closes[i] / closes[i - 1] - 1.0)
            else:
                velocity.append(0.0)

        # Acceleration: change of velocity.
        acceleration = [velocity[i] - velocity[i - 1]
                        for i in range(1, len(velocity))]

        # Momentum = volume * velocity; Force = volume * acceleration.
        # (volumes[i+1] aligns with velocity[i], which spans bar i -> i+1.)
        momentum = []
        for i in range(len(velocity)):
            vol = volumes[i + 1] if i + 1 < len(volumes) else 0.0
            momentum.append(vol * velocity[i])
        force = []
        for i in range(len(acceleration)):
            vol = volumes[i + 2] if i + 2 < len(volumes) else 0.0
            force.append(vol * acceleration[i])

        v = self._sma(velocity, self.period)
        a = self._sma(acceleration, self.period)
        p = self._sma(momentum, self.period)
        f = self._sma(force, self.period)

        # Inertia: fraction of recent velocities sharing the trend's sign.
        recent = velocity[-self.period:]
        if v > 0:
            trend = 'up'
            same = sum(1 for x in recent if x > 0)
        elif v < 0:
            trend = 'down'
            same = sum(1 for x in recent if x < 0)
        else:
            trend = 'flat'
            same = 0
        inertia = same / len(recent) if recent else 0.0

        if v > 0 and a > 0:
            signal = 'accelerating_up'
        elif v > 0 and a <= 0:
            signal = 'decelerating_up'
        elif v < 0 and a < 0:
            signal = 'accelerating_down'
        elif v < 0 and a >= 0:
            signal = 'decelerating_down'
        else:
            signal = 'neutral'

        return {
            'velocity': v,
            'acceleration': a,
            'momentum': p,
            'force': f,
            'inertia': inertia,
            'trend': trend,
            'signal': signal,
        }

    def calculate_single(self, klines):
        """Alias for ``calculate(klines)`` for symmetry with other indicators."""
        return self.calculate(klines)
