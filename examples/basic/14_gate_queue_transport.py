"""
Gate.io Queue Transport - Deferred Order Execution

Demonstrates:
1. Configuring Gate SDK with order_transport='queue'
2. Enqueuing place and cancel operations (no immediate API calls)
3. Checking queue size before processing
4. Draining the queue via process_queue() for batch execution
5. Tuning queue_expire and enable_deduplication options

When order_transport='queue', every place_order / cancel_order /
batch_place_orders call pushes a JSON envelope onto a per-account
Redis list instead of hitting Gate's REST API immediately.  A
separate call to process_queue() drains the list and executes
everything through Gate's batch endpoints with automatic rate-limit
handling.

Requirements:
- Redis instance reachable by the SDK
- BOT_ACCOUNT env var with GATE credentials (or pass inline)
"""

import json
import os
import nexrade


def main():
    print("=== Gate.io Queue Transport Demo ===\n")
    print("[!] WARNING: This example can place REAL orders!")
    print("[!] Make sure you're using testnet or small amounts.\n")

    # 1. Load credentials
    # Option A: from BOT_ACCOUNT env var
    account_api = {}
    if 'BOT_ACCOUNT' in os.environ:
        accounts = json.loads(os.environ['BOT_ACCOUNT'])
        account_api = accounts.get('GATE_MAIN', {})

    api_key = account_api.get('API_KEY', 'your_api_key')
    api_secret = account_api.get('API_SECRET', 'your_api_secret')

    # 2. Initialize Gate SDK with queue transport
    print("1. Setting up Gate client with order_transport='queue'...")
    gate = nexrade.Gate({
        'api_key': api_key,
        'secret': api_secret,

        # Core: route all order mutations through the Redis queue
        'order_transport': 'queue',

        # Optional tuning:
        #   queue_expire — TTL (seconds) on the Redis key; refreshed on
        #                  every enqueue.  Default 60.  Raise this if your
        #                  bot may pause longer than 60s between drains.
        #   enable_deduplication — collapse duplicate place/cancel items
        #                          when draining.  Default True.
        'queue_expire': 120,
        'enable_deduplication': True,

        # Redis connection (defaults shown; override as needed)
        # 'redis_host': 'localhost',
        # 'redis_port': 6379,
        # 'redis_db': 0,
    })

    if not hasattr(gate, '_enqueue_item'):
        print("   [X] Queue mixin not loaded — check nexrade version")
        return
    print("   [OK] Queue transport enabled\n")

    symbol = "GTUSDT"

    # 3. Enqueue orders (nothing hits the exchange yet)
    print(f"2. Enqueuing orders for {symbol}...")
    r1 = gate.place_order(symbol, 0.04, 1.50, 'buy')
    print(f"   place buy  -> queued={r1.get('queued')}  id={r1.get('id')}  queue_size={r1.get('queue_size')}")

    r2 = gate.place_order(symbol, 0.04, 1.60, 'sell')
    print(f"   place sell -> queued={r2.get('queued')}  id={r2.get('id')}  queue_size={r2.get('queue_size')}")

    # Enqueueing the same level again is collapsed during drain when
    # enable_deduplication=True (last-write-wins).
    r3 = gate.place_order(symbol, 0.04, 1.50, 'buy')
    print(f"   place buy  -> queued={r3.get('queued')}  id={r3.get('id')}  (duplicate, will be deduped)\n")

    # 4. Check queue state
    print("3. Checking queue state...")
    size = gate.queue_size()
    print(f"   Pending operations in queue: {size}\n")

    # 5. Process the queue — this is where API calls actually happen
    print("4. Draining queue via process_queue()...")
    result = gate.process_queue(batch_size=100)

    placed = result.get('placed', [])
    cancelled = result.get('cancelled', [])
    errors = result.get('errors', [])

    print(f"   Placed batches:    {len(placed)}")
    print(f"   Cancelled batches: {len(cancelled)}")
    print(f"   Errors:            {len(errors)}")

    for err in errors:
        print(f"     [!] {err}")

    print(f"\n   Remaining in queue: {gate.queue_size()}\n")

    # 6. Cancel via queue
    print("5. Enqueuing a cancel operation...")
    # In real usage you'd use an actual order ID from a previous placement.
    # This demonstrates the queue path — the cancel won't succeed if the
    # order doesn't exist, but it shows the enqueue flow.
    fake_order_id = "0000000000"
    cr = gate.cancel_order(symbol, fake_order_id)
    print(f"   cancel -> queued={cr.get('queued')}  id={cr.get('id')}  queue_size={cr.get('queue_size')}\n")

    # Drain cancels
    cancel_result = gate.process_queue()
    print(f"   Cancel drain errors: {cancel_result.get('errors', [])}\n")

    # 7. Clear the queue without executing (useful for shutdown / reset)
    print("6. Clearing any remaining items...")
    cleared = gate.clear_queue()
    print(f"   Cleared {cleared} pending operations\n")

    print("[OK] Done! Review the code to integrate queue transport into your bot.")
    print("\nKey takeaways:")
    print("- place_order / cancel_order return instantly when queue transport is on")
    print("- Call process_queue() on your own schedule (timer loop, signal, etc.)")
    print("- Deduplication collapses re-queued identical levels automatically")
    print("- Tune queue_expire if your drain interval exceeds 60 seconds")


if __name__ == "__main__":
    main()