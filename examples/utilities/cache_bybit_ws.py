import json
import os
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nexrade.sdk.base import Base
from nexrade.sdk.spot.bybit import BybitSpotSdk
from nexrade.utils.websocket_wrapper import WebSocketStream, build_subscribe_frames
from private import builder
import env
from datetime import datetime, timedelta

EXCHANGE = "BYBIT"
WS_URL = "wss://stream.bybit.com/v5/public/spot"
# Bybit caps subscribe args per frame at 10 — chunk accordingly.
SUBSCRIBE_CHUNK = 10
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"]


class Utility(Base):
    def __init__(self, title: str, env_account, **kwargs):
        super().__init__()
        self.logger = kwargs.get('logger', None)
        self.title = f'CACHE WS {EXCHANGE}'
        self.scraping = kwargs.get('singletons', {}).get('scraping') or builder.create_scraping()
        self.env_account = env_account
        self.account_api = json.loads(os.environ['BOT_ACCOUNT'])[env_account]
        self.spot_client = BybitSpotSdk({
            'api_key': self.account_api['API_KEY'],
            'secret': self.account_api['API_SECRET'],
            'logger': self.logger,
            'scraping': self.scraping
        })
        # Stream is configured once; reconnect/subscribe/threading are hidden.
        self._stream = WebSocketStream(
            url=WS_URL,
            on_message=self.handle_ticker,
            on_error=lambda e: self.log(f"WS error: {e}"),
            subscribe_factory=self._build_subscribe_frames,
            auto_reconnect=True,
            reconnect_delay=5,
        )

    def update_balance(self):
        result = self.spot_client.get_account_wallet(0)
        is_save = False
        if result != self.spot_client.error_message:
            self.log("UPDATE TOKENS")
            if self.spot_client.is_success((result)):
                arrays = []
                for item in result['result']['list'][0]['coin']:
                    arrays.append(
                        {"data_type": self.spot_client.redis_cache.BALANCE, "exchange": f"{self.spot_client.exchange}-{self.spot_client.market_type}-{self.spot_client.api_key}", "pair": f"{item['coin']}", "value": {"balance":float(item['walletBalance']), "available":float(item['walletBalance'])-float(item['locked'])}, "expire": 60}
                    )
                is_save = self.spot_client.redis_cache.save_multiple_data(arrays)
        self.log(f'STATUS SAVE BALANCE {is_save}')

    def handle_ticker(self, raw_message: str) -> None:
        # print (raw_message)
        try:
            data = json.loads(raw_message)
        except (TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if 'op' in data or 'success' in data:
            return
        topic = data.get('topic') or ''
        if not topic.startswith('tickers.'):
            return
        ticker = data.get('data') or {}
        symbol = (ticker.get('symbol') or '').replace('_', '')
        if not symbol:
            return
        try:
            bid = float(ticker.get('bid1Price') or 0)
            ask = float(ticker.get('ask1Price') or 0)
        except (TypeError, ValueError):
            return
        if bid <= 0 or ask <= 0 or bid > ask:
            return
        self.spot_client.redis_cache.save_multiple_data([{
            "data_type": self.spot_client.redis_cache.BEST_PRICE,
            "exchange": f"{self.spot_client.exchange}-{self.spot_client.market_type}",
            "pair": symbol,
            "value": {"bid": bid, "ask": ask},
            "expire": 60,
        }])

    def _fetch_symbol_list(self):
        """Return available spot symbols from Bybit, falling back to defaults on failure."""
        result = self.spot_client.get_symbol_details(0)
        if self.spot_client.is_success(result):
            try:
                items = result.get('result', {}).get('list', [])
                symbols = [item['symbol'] for item in items if item.get('symbol')]
                if symbols:
                    return symbols
            except (AttributeError, TypeError, KeyError) as e:
                self.log(f"WS parse symbols failed: {e}")
        self.log(f"WS using default symbol list: {DEFAULT_SYMBOLS}")
        return list(DEFAULT_SYMBOLS)

    def _build_subscribe_frames(self):
        """Build chunked subscribe frames for the live symbol list.

        Called by ``WebSocketStream`` on every (re)connect, so the symbol
        list can change between reconnects without restarting the bot.
        """
        symbols = self._fetch_symbol_list()
        topics = [f"tickers.{s}" for s in symbols]
        return build_subscribe_frames(topics, chunk_size=SUBSCRIBE_CHUNK)

    def main(self):
        self._stream.start()
        try:
            last_time_update_balance = datetime.now() - timedelta(minutes=31)
            last_time_update_details = datetime.now() - timedelta(minutes=31)
            while True:
                self.log("update at " + str(datetime.now()))
                if last_time_update_balance + timedelta(seconds=20) < datetime.now():
                    # self.update_balance()
                    last_time_update_balance = datetime.now()
                if last_time_update_details + timedelta(minutes=10) < datetime.now():
                    self.spot_client.get_symbol_details(0)
                    # self.spot_client.get_currencies(0)
                self.sleep_custom(0.3)
        finally:
            self._stream.stop()


if __name__ == "__main__":
    utility = Utility("CACHE BYBIT WS", "BYBIT_MAIN")
    utility.main()