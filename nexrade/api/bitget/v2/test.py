import unittest
import os
from nexrade.api.bitget.v2 import BitgetSpotApi

class TestBitgetApi(unittest.TestCase):
    def setUp(self):
        self.api_key = os.environ.get('API_KEY_TEST_BITGET_SPOT')
        self.api_secret = os.environ.get('API_SECRET_TEST_BITGET_SPOT')
        self.passphrase = os.environ.get('API_PASSPHRASE_TEST_BITGET_SPOT')
        self.bitget_api = BitgetSpotApi(self.api_key, self.api_secret, self.passphrase)

class PublicTests(TestBitgetApi):

    def test_spot_orderbook(self):
        response = self.bitget_api.spot_orderbook({"symbol": "BTCUSDT", "limit": 150})
        self.assertIsInstance(response, dict)
        self.assertEqual(response['code'],'00000')


    def test_spot_symbols(self):
        response = self.bitget_api.spot_symbols({})
        self.assertIsInstance(response, dict)
        self.assertEqual(response['code'],'00000')

    def test_spot_tickers(self):
        response = self.bitget_api.spot_tickers({})
        self.assertIsInstance(response, dict)
        self.assertEqual(response['code'],'00000')

class PrivateTests(TestBitgetApi):


    def test_spot_account_assets(self):
        response = self.bitget_api.spot_account_assets({})
        self.assertIsInstance(response, dict)
        self.assertIn('data', response)

    def test_spot_open_orders(self):
        response = self.bitget_api.spot_unfilled_orders({"symbol": "BTCUSDT"})
        self.assertIsInstance(response, dict)
        self.assertIn('data', response)

    def test_place_and_cancel_order(self):
        # Place an order
        place_params = {
            "symbol": "BTCUSDT",
            "side": "buy",
            "orderType": "limit",
            "price": "20000",
            "size": "0.001"
        }
        place_response = self.bitget_api.spot_place_order(place_params)
        self.assertIsInstance(place_response, dict)
        self.assertIn('data', place_response)
        
        # Cancel the order
        cancel_params = {
            "symbol": "BTCUSDT",
            "orderId": place_response['data']['orderId']
        }
        cancel_response = self.bitget_api.spot_cancel_order(cancel_params)
        self.assertIsInstance(cancel_response, dict)
        self.assertIn('data', cancel_response)

if __name__ == "__main__":
    unittest.main()