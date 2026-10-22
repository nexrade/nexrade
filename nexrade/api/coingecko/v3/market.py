import json
import orjson
import requests
import inspect

from requests.adapters import HTTPAdapter
from requests.packages.urllib3.util.retry import Retry
from typing import Any, Dict


def func_args_preprocessing(func):
    """Return function that converts list input arguments to comma-separated strings"""
    def input_args(*args, **kwargs):
        # check in **kwargs for lists and booleans
        for v in kwargs:
            kwargs[v] = arg_preprocessing(kwargs[v])
        # check in *args for lists and booleans
        args = [arg_preprocessing(v) for v in args]
        return func(*args, **kwargs)
    return input_args


def arg_preprocessing(arg_v):
    """Return the values of an argument after preprocessing"""
    # check if arg is list and convert it to comma-separated string
    if isinstance(arg_v, list):
        arg_v = ','.join(arg_v)
    # check if arg is boolean and convert it to string
    elif isinstance(arg_v, bool):
        arg_v = str(arg_v).lower()
    return arg_v


class CoinGeckoAPI:
    def __init__(self, api_key=None, timeout=20, scraping=requests, proxies=None, retries=5):
        """Initialize CoinGecko API client"""
        self.api_key = api_key
        self.timeout = timeout
        self.proxies = proxies or {}
        self.scraping = scraping
        
        # Set different base URLs for pro vs free API
        self.__API_URL_BASE = 'https://api.coingecko.com/api/v3/'
        self.__PRO_API_URL_BASE = 'https://pro-api.coingecko.com/api/v3/'
        self.api_base_url = self.__PRO_API_URL_BASE if api_key else self.__API_URL_BASE

        # Set up session with retries
        self.session = requests.Session()
        retry_strategy = Retry(
            total=retries,
            backoff_factor=0.5,
            status_forcelist=[502, 503, 504]
        )
        self.session.mount('https://', HTTPAdapter(max_retries=retry_strategy))

    def __request(self, url):
        """Make HTTP request and handle response"""
        try:
            # Use scraping for free API, requests for pro API
            if 'pro-api' in url:
                # Pro API uses regular requests with API key
                headers = {'x-cg-pro-api-key': self.api_key}
                response = self.session.get(url, headers=headers, timeout=self.timeout, proxies=self.proxies)
            else:
                # Free API uses scraping method
                response = self.scraping.get(url, timeout=self.timeout)
                # self.scraping.close()

            # Handle response
            try:
                response.raise_for_status()
                content = orjson.loads(response.content.decode('utf-8'))
                return content
            except Exception as e:
                # Try to parse error message from json
                try:
                    content = orjson.loads(response.content.decode('utf-8'))
                    raise ValueError(content)
                except json.decoder.JSONDecodeError:
                    pass
                raise

        except requests.exceptions.RequestException:
            raise

    def __api_url_params(self, api_url, params, api_url_has_params=False):
        """Add parameters to URL"""
        if params:
            api_url += '&' if api_url_has_params else '?'
            for key, value in params.items():
                if type(value) == bool:
                    value = str(value).lower()
                api_url += "{0}={1}&".format(key, value)
            api_url = api_url[:-1]
        return api_url

    def is_success(self, json):
        """Check if the API response indicates success"""
        if isinstance(json, dict):
            return True
        elif isinstance(json, list) and len(json) > 0:
            return True
        return False

    # ---------- PING ----------#
    @func_args_preprocessing
    def ping(self, **kwargs):
        """Check API server status"""
        api_url = f'{self.api_base_url}ping'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    # ---------- SIMPLE ----------#
    @func_args_preprocessing
    def get_price(self, ids, vs_currencies, **kwargs):
        """Get current crypto prices"""
        ids = ids.replace(' ', '')
        kwargs['ids'] = ids
        vs_currencies = vs_currencies.replace(' ', '')
        kwargs['vs_currencies'] = vs_currencies

        api_url = f'{self.api_base_url}simple/price'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_token_price(self, id, contract_addresses, vs_currencies, **kwargs):
        """Get token prices by contract address"""
        contract_addresses = contract_addresses.replace(' ', '')
        kwargs['contract_addresses'] = contract_addresses
        vs_currencies = vs_currencies.replace(' ', '')
        kwargs['vs_currencies'] = vs_currencies

        api_url = f'{self.api_base_url}simple/token_price/{id}'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    # ---------- COINS ----------#
    @func_args_preprocessing
    def get_coins_list(self, **kwargs):
        """Get list of supported coins"""
        api_url = f'{self.api_base_url}coins/list'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_coins_markets(self, vs_currency, **kwargs):
        """Get market data for coins"""
        kwargs['vs_currency'] = vs_currency
        api_url = f'{self.api_base_url}coins/markets'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_coin_by_id(self, id, **kwargs):
        """Get current data for a coin"""
        api_url = f'{self.api_base_url}coins/{id}/'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_coin_history_by_id(self, id, date, **kwargs):
        """Get historical data for a coin"""
        kwargs['date'] = date
        api_url = f'{self.api_base_url}coins/{id}/history'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_coin_market_chart_by_id(self, id, vs_currency, days, **kwargs):
        """Get historical market data"""
        api_url = f'{self.api_base_url}coins/{id}/market_chart'
        kwargs.update({
            'vs_currency': vs_currency,
            'days': days
        })
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_coin_ohlc_by_id(self, id, vs_currency, days, **kwargs):
        """Get coin OHLC data"""
        api_url = f'{self.api_base_url}coins/{id}/ohlc'
        kwargs.update({
            'vs_currency': vs_currency,
            'days': days
        })
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    # ---------- EXCHANGES ----------#
    @func_args_preprocessing
    def get_exchanges_list(self, **kwargs):
        """Get list of exchanges"""
        api_url = f'{self.api_base_url}exchanges'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_exchanges_by_id(self, id, **kwargs):
        """Get exchange data by id"""
        api_url = f'{self.api_base_url}exchanges/{id}'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_exchanges_tickers_by_id(self, id, **kwargs):
        """Get exchange tickers"""
        api_url = f'{self.api_base_url}exchanges/{id}/tickers'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    # ---------- GLOBAL ----------#
    @func_args_preprocessing
    def get_global(self, **kwargs):
        """Get cryptocurrency global data"""
        api_url = f'{self.api_base_url}global'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)['data']

    @func_args_preprocessing
    def get_global_defi(self, **kwargs):
        """Get global DeFi data"""
        api_url = f'{self.api_base_url}global/decentralized_finance_defi'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)['data']

    # ---------- SEARCH ----------#
    @func_args_preprocessing
    def search(self, query, **kwargs):
        """Search for coins, categories and markets"""
        kwargs['query'] = query
        api_url = f'{self.api_base_url}search'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)

    @func_args_preprocessing
    def get_search_trending(self, **kwargs):
        """Get trending search coins"""
        api_url = f'{self.api_base_url}search/trending'
        api_url = self.__api_url_params(api_url, kwargs)
        return self.__request(api_url)