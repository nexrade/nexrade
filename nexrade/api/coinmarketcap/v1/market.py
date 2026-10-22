import time
import requests
from typing import Any, Dict

import pyureq

class CoinMarketCapApi:
    def __init__(self, api_key=None, timeout=20, scraping=requests, proxies=None):
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = 'https://pro-api.coinmarketcap.com'
        self.private_url = 'https://api.coinmarketcap.com/data-api'
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method, path, params=None, base_url=None):
        """
        Make a public API request using the configured scraping method
        """
        if base_url  ==None:
           url = self.base_url + path
        # if 'v3/cryptocurrency/market-pairs' in path:
        else:
           url =base_url + path

        headers = {
            'Accept': 'application/json'
        }
        response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
        return response.json()

    def sign_request(self, method, path, params=None):
        """
        Make an authenticated API request
        """
        url = self.base_url + path
        headers = {
            'X-CMC_PRO_API_KEY': self.api_key,
            'Accept': 'application/json'
        }
        
        response = self.session.request(
            method,
            url,
            headers=headers,
            params=params,
            timeout=self.timeout,
            proxies=self.proxies
        )
        return response.json()

    def is_success(self, json):
        """
        Check if the response indicates success
        """
        if isinstance(json, dict) and 'data' in json:
            if isinstance(json['data'], list):
                return len(json['data']) > 0
            return True
        return False

    # Cryptocurrency endpoints
    def get_cryptocurrency_map(self, params=None):
        """Get CoinMarketCap ID map"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/map', params)
        return self.public_request('GET', '/v1/cryptocurrency/map', params)

    def get_cryptocurrency_info(self, params=None):
        """Get metadata for cryptocurrencies"""
        if self.api_key:
            return self.sign_request('GET', '/v2/cryptocurrency/info', params)
        return self.public_request('GET', '/v2/cryptocurrency/info', params)

    def get_cryptocurrency_listings_latest(self, params=None):
        """Get latest listings"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/listings/latest', params)
        return self.public_request('GET', '/v1/cryptocurrency/listings/latest', params)

    def get_cryptocurrency_listings_historical(self, params=None):
        """Get historical listings snapshots"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/listings/historical', params)
        return self.public_request('GET', '/v1/cryptocurrency/listings/historical', params)

    def get_cryptocurrency_quotes_latest(self, params=None):
        """Get latest market quotes"""
        if self.api_key:
            return self.sign_request('GET', '/v2/cryptocurrency/quotes/latest', params)
        return self.public_request('GET', '/v2/cryptocurrency/quotes/latest', params)

    def get_cryptocurrency_quotes_historical(self, params=None):
        """Get historical market quotes"""
        if self.api_key:
            return self.sign_request('GET', '/v2/cryptocurrency/quotes/historical', params)
        return self.public_request('GET', '/v2/cryptocurrency/quotes/historical', params)

    # Global Metrics endpoints
    def get_global_metrics_latest(self, params=None):
        """Get latest global cryptocurrency market metrics"""
        if self.api_key:
            return self.sign_request('GET', '/v1/global-metrics/quotes/latest', params)
        return self.public_request('GET', '/v1/global-metrics/quotes/latest', params)

    def get_global_metrics_historical(self, params=None):
        """Get historical global cryptocurrency market metrics"""
        if self.api_key:
            return self.sign_request('GET', '/v1/global-metrics/quotes/historical', params)
        return self.public_request('GET', '/v1/global-metrics/quotes/historical', params)

    # Tools endpoints
    def get_price_conversion(self, params=None):
        """Convert between cryptocurrencies and fiat"""
        if self.api_key:
            return self.sign_request('GET', '/v2/tools/price-conversion', params)
        return self.public_request('GET', '/v2/tools/price-conversion', params)

    # Blockchain endpoints
    def get_blockchain_statistics_latest(self, params=None):
        """Get latest blockchain statistics"""
        if self.api_key:
            return self.sign_request('GET', '/v1/blockchain/statistics/latest', params)
        return self.public_request('GET', '/v1/blockchain/statistics/latest', params)

    # Content endpoints
    def get_content_latest(self, params=None):
        """Get latest cryptocurrency related content"""
        if self.api_key:
            return self.sign_request('GET', '/v1/content/latest', params)
        return self.public_request('GET', '/v1/content/latest', params)

    def get_content_posts_latest(self, params=None):
        """Get latest posts"""
        if self.api_key:
            return self.sign_request('GET', '/v1/content/posts/latest', params)
        return self.public_request('GET', '/v1/content/posts/latest', params)

    def get_content_posts_top(self, params=None):
        """Get top posts"""
        if self.api_key:
            return self.sign_request('GET', '/v1/content/posts/top', params)
        return self.public_request('GET', '/v1/content/posts/top', params)

    # Community endpoints
    def get_community_trending_latest(self, params=None):
        """Get latest community trending data"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/trending/latest', params)
        return self.public_request('GET', '/v1/cryptocurrency/trending/latest', params)

    def get_community_most_visited(self, params=None):
        """Get most visited cryptocurrencies"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/trending/most-visited', params)
        return self.public_request('GET', '/v1/cryptocurrency/trending/most-visited', params)

    def get_community_gainers_losers(self, params=None):
        """Get biggest gainers and losers"""
        if self.api_key:
            return self.sign_request('GET', '/v1/cryptocurrency/trending/gainers-losers', params)
        return self.public_request('GET', '/v1/cryptocurrency/trending/gainers-losers', params)
    
    def get_exchange_map(self, params=None):
        if self.api_key:
            return self.sign_request('GET', '/v1/exchange/map', params)
        return self.public_request('GET', '/v1/exchange/map', params)
    
    def get_coin_by_slug(self, params=None):
        return self.public_request('GET', '/v3/cryptocurrency/market-pairs/latest', params,'https://api.coinmarketcap.com/data-api')
    
    def get_all_coin(self, params=None):
        return self.public_request('GET', '/generated/core/crypto/cryptos.json', params,'https://s3.coinmarketcap.com')
   
   