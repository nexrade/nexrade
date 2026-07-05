import nexrade_req


def http(api_key=None, base_urls=None, endpoint=None, max_retries=1):
    """Create a nexrade_req HTTP client.

        from nexrade import http
        scraping = http()              # anonymous
        scraping = http('API_KEY')     # with key

    Note:
        ``nexrade.http`` is the public factory alias; ``nexrade.Client`` is
        the underlying ``nexrade_req.Client`` class. Both are exposed on
        the top-level ``nexrade`` namespace for backward compatibility.
    """
    return nexrade_req.Client(
        api_key=api_key,
        base_urls=base_urls,
        endpoint=endpoint,
        max_retries=max_retries,
    )


# Backwards-compatible alias for the original ``req.client`` factory.
client = http
