from nexrade.sdk.base import Base


class BaseFuture(Base):
    """Base class for futures exchange SDKs.

    Inherits from ``Base`` so futures SDKs pick up the shared infrastructure
    (cache-key helpers, sensitive-data redaction, ``log``/``log_error``,
    ``sleep_custom``, ``is_show_error``, etc.) the same way spot SDKs do.
    This used to be a free-standing class, which silently diverged future
    SDKs from any bugfix or new helper added to ``Base``.
    """

    # Required interface for a futures SDK. Aligned to the actual shape
    # implemented across all 14 futures SDKs in the project:
    #   * `place_order(symbol, size, price, side, ...)` is the single entry
    #     point for both buy and sell — `side='buy'|'sell'` selects direction.
    #     (No separate `buy`/`sell` methods.)
    #   * `my_position(symbol)` is the position query (not a generic
    #     `get_balance`).
    #   * `get_account_wallet()` is the wallet snapshot (not `get_balance`).
    #   * `get_order(symbol, orderId=..., clientOid=...)` returns order state.
    #   * `cancel_orders(symbol)` cancels all orders on a symbol (singular
    #     `cancel_order` is also provided on most SDKs).
    #   * No `withdraw`/`deposit` — withdrawals are intentionally out of
    #     scope for the futures trading surface (see nexrade docs/future.md).
    #   * No `get_trading_pairs` — equivalent is `get_symbol_details()` /
    #     `get_precision()` per-exchange.
    #   * No `get_bid_ask` — futures SDKs expose `get_price(symbol, is_ask=...)`
    #     and orderbook methods; `get_bid_ask` is a spot-specific aggregator
    #     helper, not a futures SDK method.
    #   * No `create_client_oid` (singular) — the SDKs either generate the
    #     client order id inline inside `place_order` or don't use one.
    REQUIRED_METHODS = [
        # Core infra
        'is_success', 'log', '_default_handle_error',
        # Market data
        'get_price', 'get_orderbook_normalize', 'get_orderbook',
        'get_market_trades', 'get_market_trades_normalize',
        'get_klines', 'get_kline_normalize', 'get_tickers', 'get_tickers_normalize',
        'get_symbol_details', 'get_precision',
        # Account & positions
        'get_account_wallet', 'my_position',
        # Orders
        'place_order', 'cancel_orders', 'cancel_all_orders', 'get_order',
        'get_pending_orders', 'get_historical_position',
        # Position lifecycle
        'set_leverage', 'open_position_limit', 'open_position_fill',
        'close_position_limit', 'close_position_fill',
        'loop_order_limit', 'loop_order_fill', 'loop_cancel',
        'cancel_side_orders', 'modify_order',
    ]


    def __init__(self, name):
        super().__init__()
        self.name = name
        self.validate_interface()

    def validate_interface(self):
        missing_methods = []
        for method in self.REQUIRED_METHODS:
            if not hasattr(self, method):
                missing_methods.append(method)

        if missing_methods:
            raise NotImplementedError(
                f"{self.name} missing required methods: {missing_methods}"
            )

    @classmethod
    def check_subclass(cls, subclass_cls, name=None):
        """Static helper for SDK authors writing a new future exchange.

        Usage from a new futures SDK's ``__init__``::

            def __init__(self, config):
                super().__init__()
                BaseFuture.check_subclass(type(self), name='myexchange')

        Surfaces the same ``NotImplementedError`` as ``validate_interface``
        but can be called before ``__init__`` runs (e.g. for class-level
        checks during module import). Returns ``subclass_cls`` so it can be
        chained if desired.
        """
        label = name or subclass_cls.__name__
        missing = [m for m in cls.REQUIRED_METHODS if not hasattr(subclass_cls, m)]
        if missing:
            raise NotImplementedError(
                f"{label} missing required methods: {missing}"
            )
        return subclass_cls