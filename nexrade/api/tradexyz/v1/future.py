"""
trade.xyz perpetuals — REST client.

trade.xyz is not an independent venue: its perpetuals are HIP-3
builder-deployed markets running on Hyperliquid under the perp dex named
``xyz``. Every read and every signed action therefore goes through
Hyperliquid's own API — the same ``/info`` and ``/exchange`` endpoints the
``hyperliquid`` client talks to — with two differences:

* every ``/info`` read carries ``dex: "xyz"`` so the answer comes from the
  builder dex (its own universe, its own collateral, its own clearinghouse)
  instead of the main dex, and
* orders are signed against the builder dex's **asset ids**, which live at
  ``110000 + <position in perpDexs> * 10000 + <index in universe>`` rather
  than the main dex's ``0..N`` range.

This client is a thin subclass of :class:`HyperliquidFutureApi` that pins
the dex; the offset arithmetic lives in the SDK wrapper
(``nexrade/sdk/future/tradexyz.py``) because it needs the live ``perpDexs``
listing.

Every endpoint method takes ``(self, params)`` only.
"""

import pyureq
import requests

from nexrade.api.hyperliquid.v1.future import HyperliquidFutureApi


class TradexyzFutureApi(HyperliquidFutureApi):
    """Hyperliquid client pinned to the ``xyz`` builder dex."""

    #: Name of the HIP-3 perp dex trade.xyz deploys its markets on.
    DEFAULT_DEX = "xyz"

    def __init__(self, api_key, secret, passphrase="", timeout=20,
                 scraping=requests, proxies=None, save_header=False,
                 testnet=False, dex=DEFAULT_DEX, session=None):
        """
        Args:
            api_key: Ethereum address (0x...) — the wallet address.
            secret: Ethereum private key (0x...) used for EIP-712 signing.
            passphrase: unused (kept for signature parity with the other
                        Hyperliquid-lineage clients).
            timeout: request timeout in seconds.
            scraping: requests-compatible library for public reads.
            proxies: proxy settings dict.
            save_header: keep the last response headers on ``self.header``.
            testnet: use the testnet host. NOTE: Hyperliquid's testnet has
                     no ``xyz`` dex — every read comes back empty there.
            dex: override the builder dex (defaults to ``"xyz"``).
            session: optional pre-built authenticated session.
        """
        # Authenticated transport is per-instance pyureq, same as every
        # other API client in nexrade (see tests/test_pyureq_transport.py).
        self.session = pyureq.Session()
        super().__init__(api_key, secret, passphrase=passphrase, timeout=timeout,
                         scraping=scraping, proxies=proxies,
                         save_header=save_header, testnet=testnet,
                         dex=dex or self.DEFAULT_DEX, session=self.session)
