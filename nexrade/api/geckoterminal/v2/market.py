import time
import requests
from typing import Any, Dict

import pyureq

class GeckoTerminalApi:
    def __init__(self, api_key=None, timeout=20, scraping=requests, proxies=None):
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.base_url = 'https://api.geckoterminal.com/api/v2'
        self.scraping = scraping
        # pyureq.Session for authenticated traffic (repo-wide pattern);
        # self.scraping stays configurable for public reads.
        self.session = pyureq.Session()

    def public_request(self, method, path, params=None):
        """
        Make a public API request using the configured scraping method
        """
        url = self.base_url + path
        if path=='/search':
            url = 'https://app.geckoterminal.com/api/p1' + path
        headers = {
            'Accept': 'application/json;version=20230302'
        }
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
            response = self.session.request(method, url, headers=headers, params=params, timeout=self.timeout, proxies=self.proxies)
        else:
            response = self.scraping.request(method, url, headers=headers, params=params, timeout=self.timeout)
            # self.scraping.close()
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

    # API in Website (Not oficial API)
    def get_search(self,query):
        params = {'query': query}
        return self.public_request('GET', '/search', params)


    # Network endpoints
    def get_networks(self, page=1):
        """Get list of supported networks"""
        params = {'page': page}
        return self.public_request('GET', '/networks', params)




    # DEX endpoints
    def get_network_dexes(self, network, page=1):
        """Get list of supported dexes on a network"""
        params = {'page': page}
        return self.public_request('GET', f'/networks/{network}/dexes', params)

    # Pool endpoints
    def get_trending_pools(self, include=None, page=1, duration='24h'):
        """Get trending pools across all networks"""
        params = {
            'page': page,
            'duration': duration
        }
        if include:
            params['include'] = include
        return self.public_request('GET', '/networks/trending_pools', params)

    def get_network_trending_pools(self, network, include=None, page=1, duration='24h'):
        """Get trending pools on a specific network"""
        params = {
            'page': page,
            'duration': duration
        }
        if include:
            params['include'] = include
        return self.public_request('GET', f'/networks/{network}/trending_pools', params)

    def get_pool(self, network, pool_address, include=None):
        """Get specific pool details"""
        params = {'include': include} if include else None
        return self.public_request('GET', f'/networks/{network}/pools/{pool_address}', params)

    def get_pools_multi(self, network, addresses, include=None):
        """Get multiple pools on a network"""
        params = {'include': include} if include else None
        return self.public_request('GET', f'/networks/{network}/pools/multi/{addresses}', params)

    def get_top_pools(self, network, include=None, page=1, sort='h24_volume_usd_desc'):
        """Get top pools on a network"""
        params = {
            'page': page,
            'sort': sort
        }
        if include:
            params['include'] = include
        return self.public_request('GET', f'/networks/{network}/pools', params)

    def get_dex_pools(self, network, dex, include=None, page=1, sort='h24_volume_usd_desc'):
        """Get top pools on a network's dex"""
        params = {
            'page': page,
            'sort': sort
        }
        if include:
            params['include'] = include
        return self.public_request('GET', f'/networks/{network}/dexes/{dex}/pools', params)

    def get_token_pools(self, network, token_address, include=None, page=1, sort='h24_volume_usd_desc'):
        """Get top pools for a token"""
        params = {
            'page': page,
            'sort': sort
        }
        if include:
            params['include'] = include
        return self.public_request('GET', f'/networks/{network}/tokens/{token_address}/pools', params)

    def get_new_pools(self, network, include=None, page=1):
        """Get latest pools on a network"""
        params = {
            'page': page
        }
        if include:
            params['include'] = include
        return self.public_request('GET', f'/networks/{network}/new_pools', params)

    def get_all_new_pools(self, include=None, page=1):
        """Get latest pools across all networks"""
        params = {
            'page': page
        }
        if include:
            params['include'] = include
        return self.public_request('GET', '/networks/new_pools', params)

    # Search endpoints
    def search_pools(self, query, network=None, include=None, page=1):
        """Search for pools"""
        params = {
            'query': query,
            'page': page
        }
        if network:
            params['network'] = network
        if include:
            params['include'] = include
        return self.public_request('GET', '/search/pools', params)

    # OHLCV endpoints
    def get_ohlcv(self, network, pool_address, timeframe, aggregate=1, before_timestamp=None, 
                  limit=100, currency='usd', token='base'):
        """Get OHLCV data for a pool"""
        params = {
            'aggregate': aggregate,
            'limit': limit,
            'currency': currency,
            'token': token
        }
        if before_timestamp:
            params['before_timestamp'] = before_timestamp
        return self.public_request('GET', f'/networks/{network}/pools/{pool_address}/ohlcv/{timeframe}', params)

    # Trade endpoints
    def get_trades(self, network, pool_address, min_volume=None):
        """Get last 300 trades from a pool"""
        params = {}
        if min_volume:
            params['trade_volume_in_usd_greater_than'] = min_volume
        return self.public_request('GET', f'/networks/{network}/pools/{pool_address}/trades', params)

    # Token endpoints
    def get_token(self, network, token_address, include=None):
        """Get specific token details"""
        params = {'include': include} if include else None
        return self.public_request('GET', f'/networks/{network}/tokens/{token_address}', params)

    def get_tokens_multi(self, network, addresses, include=None):
        """Get multiple tokens details"""
        params = {'include': include} if include else None
        return self.public_request('GET', f'/networks/{network}/tokens/multi/{addresses}', params)

    def get_token_info(self, network, token_address):
        """Get specific token info"""
        return self.public_request('GET', f'/networks/{network}/tokens/{token_address}/info')

    def get_pool_tokens_info(self, network, pool_address):
        """Get pool tokens info"""
        return self.public_request('GET', f'/networks/{network}/pools/{pool_address}/info')

    def get_updated_tokens_info(self, include=None, network=None):
        """Get recently updated tokens info"""
        params = {}
        if include:
            params['include'] = include
        if network:
            params['network'] = network
        return self.public_request('GET', '/tokens/info_recently_updated', params)

    # Simple endpoints
    def get_token_prices(self, network, addresses):
        """Get current USD prices of multiple tokens"""
        return self.public_request('GET', f'/simple/networks/{network}/token_price/{addresses}')