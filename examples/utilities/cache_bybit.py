import json
import random
import re
import os
import sys
import time
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from typing import TypeVar
from nexrade.sdk.base import Base
from nexrade.sdk.spot.bybit import BybitSpotSdk
from private import builder
import time
import env
from datetime import datetime, timedelta

EXCHANGE="BYBIT"

class Utility(Base):
    def __init__(self,title:str,env_account,**kwargs):
        super().__init__()
        self.logger = kwargs.get('logger',None)
        self.title = f'SCORE {EXCHANGE}'
        self.scraping  =kwargs.get('singletons', {}).get('scraping') or builder.create_scraping()
        self.env_account=env_account
        self.account_api = json.loads(os.environ['BOT_ACCOUNT'])[env_account]
        self.spot_client = BybitSpotSdk( {
                'api_key':  self.account_api['API_KEY'],
                'secret': self.account_api['API_SECRET'],
                'logger':self.logger,
                'scraping' : self.scraping
        })

    def update_balance(self):
        result=self.spot_client.get_account_wallet(0)
        is_save=False
        if result != self.spot_client.error_message:
            self.log("UPDATE TOKENS")
            if self.spot_client.is_success((result)):
                arrays=[]
                for item in result['result']['list'][0]['coin']:
                    arrays.append(
                        {"data_type": self.spot_client.redis_cache.BALANCE, "exchange": f"{self.spot_client.exchange}-{self.spot_client.market_type}-{self.spot_client.api_key}", "pair": f"{item['coin']}", "value": {"balance":float(item['walletBalance']), "available":float(item['walletBalance'])-float(item['locked'])}, "expire": 60}
                    )
                is_save=self.spot_client.redis_cache.save_multiple_data(arrays)
        self.log(f'STATUS SAVE BALANCE {is_save}')

    def update_price(self):
        result=self.spot_client.get_tickers(0)
        is_save=False
        start=time.time()
        if self.spot_client.is_success(result):
            arrays=[]
            for item in result['result']['list']:
                bid = float(item.get('bid1Price', 0) or 0)
                ask = float(item.get('ask1Price',0) or 0)
                if bid > ask:
                    continue
                symbol = item['symbol'].replace("_","")
                arrays.append(
                    {"data_type": self.spot_client.redis_cache.BEST_PRICE, "exchange": f"{self.spot_client.exchange}-{self.spot_client.market_type}", "pair": symbol, "value": {"bid":bid, "ask": ask}, "expire": 60}
                )
            is_save=self.spot_client.redis_cache.save_multiple_data(arrays)
        end = time.time() - start
        self.log(f'STATUS SAVE PRICE {is_save} in  {end}')

    def main(self):
        last_time_update_balance= datetime.now()-timedelta(minutes=31)
        last_time_update_details= datetime.now()-timedelta(minutes=31)
        while True:
            self.log("update at "+ str(datetime.now()))
            if last_time_update_balance+timedelta(seconds=20)<datetime.now():
                self.update_balance()
                last_time_update_balance=datetime.now()
            if last_time_update_details+timedelta(minutes=10)<datetime.now():
                self.spot_client.get_symbol_details(0)
                self.spot_client.get_currencies(0)
            self.update_price()
            self.sleep_custom(0.3)
     
if __name__ == "__main__":
    utility=Utility("CACHE BYBIT","BYBIT_MAIN")
    utility.main()