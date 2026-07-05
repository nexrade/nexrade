
import time
import nexrade_req
# update var with real value
def create_scraping():
    base_urls=[
        ...
    ]
    endpoint='/...'
    api_key = 'm....'
    return nexrade_req.Client(api_key=None,max_retries=3)
if __name__ == "__main__":
    mrequest_client=create_scraping()
 