# WebSocket streams

nexrade's SDK surface is REST — but production bots still need live feeds.
`nexrade.utils.websocket_wrapper` (already installed with `pip install
nexrade`; it runs on the `websocket-client` dependency) provides the streaming
layer: a reconnect-hardened `WebSocketStream` that hides threading, a
subscribe-frame chunker, and a low-level `SyncWebSocketWrapper` for custom
protocols.

The proven pattern: run one small always-on utility per venue that subscribes
to the live ticker stream and writes every top-of-book into the Redis cache —
under the **same keys `get_bid_ask` reads** — so every consumer in the process
is served from Redis instead of burning the venue's request budget. Two
reference implementations ship in the repo:

- [examples/utilities/cache_bybit_ws.py](../examples/utilities/cache_bybit_ws.py)
- [examples/utilities/cache_binance_ws.py](../examples/utilities/cache_binance_ws.py)

Everything below is extracted from them.

---

## Table of contents

- [The wrapper: `WebSocketStream`](#the-wrapper-websocketstream)
- [Reference pattern: live tickers → Redis cache](#reference-pattern-live-tickers--redis-cache)
- [Message hygiene](#message-hygiene)
- [Venue differences: subscribe frames](#venue-differences-subscribe-frames)
- [Chunking with `build_subscribe_frames`](#chunking-with-build_subscribe_frames)
- [Stream URL reference](#stream-url-reference)
- [Adding another venue](#adding-another-venue)

---

## The wrapper: `WebSocketStream`

```python
from nexrade.utils.websocket_wrapper import WebSocketStream

stream = WebSocketStream(
    url="wss://stream.bybit.com/v5/public/spot",
    on_message=handle_ticker,          # one raw str per frame
    on_error=lambda e: log(f"WS error: {e}"),
    subscribe_factory=_build_frames,   # called on every (re)connect
    auto_reconnect=True,
    reconnect_delay=5,
)
stream.start()     # daemon thread — returns immediately
# ...
stream.stop()      # signals stop and joins the thread
```

| Parameter | Default | Meaning |
|---|---|---|
| `url` | — | `wss://` endpoint (TLS verified by default) |
| `on_message` | `None` | callback per raw text frame |
| `on_error` | `None` | callback on connection / receive errors |
| `on_close` | `None` | callback after each disconnect |
| `subscribe` | `None` | static frame(s) — one dict or a list of dicts, sent after every connect |
| `subscribe_factory` | `None` | callable returning frame(s); re-invoked on every (re)connect so the topic list can change without restarting the bot |
| `auto_reconnect` | `True` | reconnect loop, one attempt every `reconnect_delay` seconds |
| `reconnect_delay` | `5` | seconds between reconnect attempts |
| `timeout` | `30` | socket timeout; idle read timeouts just continue — no exception propagates |
| `verify_ssl` / `ca_cert_path` | `True` / `None` | TLS is verified against the system CA store; `verify_ssl=False` is refused unless a private `ca_cert_path` bundle is supplied |

Pass exactly one of `subscribe` / `subscribe_factory` (or neither, for a
listen-only stream).

Lifecycle: `start()` spawns the daemon thread, `stop(timeout=10)` signals and
joins it, `is_connected` (property) and `is_running()` report state, and
`send(frame)` pushes an extra frame through the live connection. The stream
also works as a context manager — `with stream:` starts and stops it
automatically. Subscribe frames are sent right after connect, paced 100 ms
apart to respect subscribe rate limits.

The low-level `SyncWebSocketWrapper` in the same module is for custom
protocols and request/response flows: blocking `send_json` / `recv_json`,
thread-safe, usable as a context manager.

---

## Reference pattern: live tickers → Redis cache

Condensed from `examples/utilities/cache_bybit_ws.py` — the whole idea in one
`on_message` callback:

```python
import json

from nexrade.sdk.spot.bybit import BybitSpotSdk
from nexrade.utils.websocket_wrapper import (
    WebSocketStream, build_subscribe_frames,
)

spot_client = BybitSpotSdk({...})

WS_URL = "wss://stream.bybit.com/v5/public/spot"
SUBSCRIBE_CHUNK = 10        # Bybit caps subscribe args per frame at 10


def handle_ticker(raw_message: str) -> None:
    try:
        data = json.loads(raw_message)
    except (TypeError, ValueError):
        return
    if not isinstance(data, dict):
        return
    if 'op' in data or 'success' in data:      # subscribe acks, not data
        return
    topic = data.get('topic') or ''
    if not topic.startswith('tickers.'):
        return
    ticker = data.get('data') or {}
    symbol = (ticker.get('symbol') or '').replace('_', '')  # unified form
    try:
        bid = float(ticker.get('bid1Price') or 0)
        ask = float(ticker.get('ask1Price') or 0)
    except (TypeError, ValueError):
        return
    if bid <= 0 or ask <= 0 or bid > ask:      # not a tradeable top-of-book
        return
    spot_client.redis_cache.save_multiple_data([{
        "data_type": spot_client.redis_cache.BEST_PRICE,
        "exchange": f"{spot_client.exchange}-{spot_client.market_type}",
        "pair": symbol,
        "value": {"bid": bid, "ask": ask},
        "expire": 60,
    }])


def _build_subscribe_frames():
    """Live symbol list, re-derived on every (re)connect."""
    result = spot_client.get_symbol_details(0)
    symbols = []
    if spot_client.is_success(result):
        items = result.get('result', {}).get('list', [])
        symbols = [i['symbol'] for i in items if i.get('symbol')]
    return build_subscribe_frames(
        [f"tickers.{s}" for s in (symbols or DEFAULT_SYMBOLS)],
        chunk_size=SUBSCRIBE_CHUNK)


stream = WebSocketStream(
    url=WS_URL,
    on_message=handle_ticker,
    on_error=lambda e: print(f"WS error: {e}"),
    subscribe_factory=_build_subscribe_frames,
    auto_reconnect=True,
    reconnect_delay=5,
)
stream.start()
```

The cache row written here — `BEST_PRICE`, id `"{exchange}-SPOT"`, the unified
symbol, `{"bid": ..., "ask": ...}`, 60 s TTL — is exactly what
`spot_client.get_bid_ask("BTCUSDT")` reads. Any process sharing the Redis
instance sees live prices through the normal SDK call with **zero** REST
requests. The short TTL is the safety net: if the stream dies, entries go
stale within a minute and callers fall back to live REST reads.

The full utilities also run a keep-alive `main()` loop — a `while True` over
`Base.sleep_custom` that refreshes `get_symbol_details(0)` every 10 minutes so
the symbol-detail cache stays warm for other consumers, and stops the stream
in a `finally`. See the example files for the complete shape.

---

## Message hygiene

Every callback in the reference utilities follows the same defensive rules —
copy them:

- **Parse defensively.** `json.loads` can raise (`TypeError`, `ValueError`),
  and frames can be non-dict.
- **Skip control frames.** Subscribe acks and heartbeats are not data: Bybit
  acks carry `op` / `success` keys; Binance acks carry `result` / `id`, and
  only events with `e == "24hrTicker"` carry the ticker payload.
- **Validate the book before caching.** `bid > 0`, `ask > 0`, and
  `bid <= ask` — a zeroed or crossed book is not a tradeable quote, and
  caching it would poison every consumer of `get_bid_ask`.
- **Normalize the symbol to the unified form** before writing (Bybit spot
  symbols can carry `_`; strip it).
- **Keep the TTL short** (60 s) — the cache must not outlive a dead stream by
  much.

---

## Venue differences: subscribe frames

| | Bybit spot | Binance spot |
|---|---|---|
| URL | `wss://stream.bybit.com/v5/public/spot` | `wss://stream.binance.com:9443/ws` |
| Frame shape | `{"op": "subscribe", "args": [...]}` | `{"method": "SUBSCRIBE", "params": [...], "id": N}` |
| Topic naming | `tickers.BTCUSDT` | `btcusdt@ticker` — lowercase `symbol@stream` |
| Args per frame | 10 | 200 |
| Frame builder | `build_subscribe_frames` (generic) | inline — see below |
| Ticker payload | `data.bid1Price` / `data.ask1Price` / `data.symbol` | `e == "24hrTicker"`, `s` / `b` / `a` |
| Ack detection | `'op' in data or 'success' in data` | `'result'` / `'id'` keys, or any event with `e != "24hrTicker"` |

Binance builds its frames inline rather than through the generic helper:

```python
def _build_subscribe_frames():
    topics = [f"{s.lower()}@ticker" for s in _fetch_symbol_list()]
    return [
        {"method": "SUBSCRIBE", "params": topics[i:i + 200], "id": idx + 1}
        for idx, i in enumerate(range(0, len(topics), 200))
    ] or [{"method": "SUBSCRIBE", "params": [], "id": 1}]
```

`build_subscribe_frames` emits the generic `op`/`args` shape, but Binance
requires `method`/`params` **plus a unique `id` per frame** for
request/response correlation — so the frames are built by hand. The
`or [...]` fallback always emits at least one frame so the connection carries
a request id even when the symbol list is empty. The `@ticker` stream
delivers Binance's 24h rolling-window stats, which include best bid/ask.

---

## Chunking with `build_subscribe_frames`

```python
build_subscribe_frames(topics, op="subscribe", chunk_size=10)
```

Most exchanges cap subscribe args per frame — Bybit 10, Binance 200, OKX 30.
Pass the raw topic strings and get batched frames back:

```python
build_subscribe_frames(
    ["tickers.BTCUSDT", "tickers.ETHUSDT", "tickers.SOLUSDT"],
    chunk_size=2,
)
# [{"op": "subscribe", "args": ["tickers.BTCUSDT", "tickers.ETHUSDT"]},
#  {"op": "subscribe", "args": ["tickers.SOLUSDT"]}]
```

`WebSocketStream` sends the returned frames one by one, 100 ms apart, right
after every (re)connect.

---

## Stream URL reference

| Exchange | Example stream | URL |
|---|---|---|
| Binance | `btcusdt@depth20@100ms` | `wss://stream.binance.com:9443/ws` |
| Bybit | `orderbook.50.BTCUSDT` | `wss://stream.bybit.com/v5/public/spot` |
| OKX | `books5-BTC-USDT` | `wss://ws.okx.com:8443/ws/v5/public` |
| Mexc | `spot@public.depth.v3.api@BTCUSDT` | `wss://wbs-api.mexc.com/ws` |

For the exact subscription payloads see the
[Binance](https://binance-docs.github.io/apidocs/spot/en/#websocket-market-streams),
[Bybit](https://bybit-exchange.github.io/docs/v5/ws/connect),
[OKX](https://www.okx.com/docs-v5/en/#websocket-api), and
[Mexc](https://mexcdevelop.github.io/apidocs/spot_v3_en/#websocket-market-streams)
public docs.

Production-grade orderbook maintenance: fetch the initial snapshot over REST
through the SDK, then keep it in sync with the WS diff stream.

---

## Adding another venue

1. **Pick the stream URL and topic format** from the venue docs.
   `sdk.reformat_symbol("BTCUSDT")` gives the native symbol — lowercase it for
   Binance-style stream names.
2. **Build the subscribe frames** — `build_subscribe_frames` for `op`/`args`
   venues; inline dicts where the venue needs extra fields (Binance's
   per-frame `id`, OKX's argument objects).
3. **Subscribe through `subscribe_factory`**, re-deriving the symbol list from
   `get_symbol_details(0)` with a hardcoded fallback — reconnects then pick up
   venue-side listing changes without a restart.
4. **In `on_message`, apply the hygiene rules** above, then write the
   `BEST_PRICE` row exactly as shown so `get_bid_ask` keeps working unchanged.
5. **Wrap the stream in a keep-alive loop** (`Base.sleep_custom`) that
   periodically refreshes the caches your consumers read — and call
   `stream.stop()` in a `finally`.

---

See also: [Spot](spot.md) · [Configuration](configuration.md) · [Indicators](indicators.md) · [Future](future.md) · [README](../README.md)
