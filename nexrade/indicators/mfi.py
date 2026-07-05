"""
MFI (Money Flow Index) indicator
"""


class MFI:
    """
    Calculate Money Flow Index - volume-weighted RSI

    Usage:
        klines = exchange.get_kline_normalize('BTCUSDT', '1h', limit=100)
        mfi = MFI(period=14)
        values = mfi.calculate(klines)
        # values = [timestamp, mfi_value]
    """

    def __init__(self, period=14):
        """
        Args:
            period: Number of periods for MFI calculation (default 14)
        """
        self.period = period

    def calculate(self, klines):
        """
        Calculate MFI from kline data

        Args:
            klines: List of [timestamp, open, high, low, close, volume, quote_volume, trades_count]

        Returns:
            List of [timestamp, mfi_value] or empty list if insufficient data
        """
        if not klines or len(klines) < self.period + 1:
            return []

        # Calculate typical price and raw money flow
        typical_prices = []
        raw_money_flows = []

        for k in klines:
            high = float(k[2])
            low = float(k[3])
            close = float(k[4])
            volume = float(k[5])

            typical_price = (high + low + close) / 3
            raw_money_flow = typical_price * volume

            typical_prices.append(typical_price)
            raw_money_flows.append(raw_money_flow)

        result = []

        # Calculate MFI for each period
        for i in range(self.period, len(typical_prices)):
            positive_flow = 0
            negative_flow = 0

            # Compare typical prices and sum money flows
            for j in range(i - self.period + 1, i + 1):
                if typical_prices[j] > typical_prices[j - 1]:
                    positive_flow += raw_money_flows[j]
                elif typical_prices[j] < typical_prices[j - 1]:
                    negative_flow += raw_money_flows[j]
                # If equal, neither positive nor negative

            # Calculate MFI
            if negative_flow == 0:
                mfi_value = 100
            else:
                money_flow_ratio = positive_flow / negative_flow
                mfi_value = 100 - (100 / (1 + money_flow_ratio))

            result.append([klines[i][0], mfi_value])

        return result

    def calculate_single(self, klines):
        """
        Calculate only the latest MFI value

        Returns:
            float or 0 if insufficient data
        """
        result = self.calculate(klines)
        return result[-1][1] if result else 0
