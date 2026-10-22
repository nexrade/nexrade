from nexrade.sdk.base import Base
class BaseSpot(Base):
    REQUIRED_METHODS = [
        'is_success', 'log','_default_handle_error',
        'get_bid_ask','get_orderbook','get_orderbook_normalize','get_price',
        'place_order','get_my_trades','get_market_trades','get_klines','get_kline_normalize',
        'get_symbol_details','get_precision','get_tickers','get_tickers_normalize',
        'get_account_wallet','get_balance','cancel_order','cancel_orders','get_order',
        'get_open_orders','get_history_orders','batch_place_orders','create_client_oid',
        'open_buy','open_sell','open_sell_skip_existing','open_buy_skip_existing',
        'cancel_side_orders','total_assets'
    ]

    def __init__(self):
        super().__init__()
        self.validate_interface()

    def validate_interface(self):
        missing_methods = []
        for method in self.REQUIRED_METHODS:
            if not hasattr(self, method):
                missing_methods.append(method)

        if missing_methods:
            raise NotImplementedError(
                f"missing required methods: {missing_methods}"
            )

    @classmethod
    def check_subclass(cls, subclass_cls):
        """Static helper for SDK authors writing a new spot exchange.

        Usage from a new spot SDK's ``__init__``::

            def __init__(self, config):
                super().__init__()
                BaseSpot.check_subclass(type(self))

        Surfaces the same ``NotImplementedError`` as ``validate_interface``
        but can be called before ``__init__`` runs (e.g. for class-level
        checks during module import). Returns ``subclass_cls`` so it can be
        chained if desired.
        """
        missing = [m for m in cls.REQUIRED_METHODS if not hasattr(subclass_cls, m)]
        if missing:
            raise NotImplementedError(
                f"{subclass_cls.__name__} missing required methods: {missing}"
            )
        return subclass_cls