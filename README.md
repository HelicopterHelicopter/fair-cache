# Fair Cache

A bounded Python cache shared by multiple users. When it fills up, **evict the
oldest item belonging to a user with the most items**. If several users tie,
the earliest insertion among them goes first. Choose the victim before adding
the incoming item.

[How it works](docs/design.md) · [Benchmark results](docs/benchmarks.md) · [Tests](test_fair_cache.py) · [MIT license](LICENSE)

## Try it

Use Python 3.10 or later. For the fast path, install from the repository
on CPython with a C compiler and Python development headers available.

```sh
python -m pip install -e .
python -c "from fair_cache import Cache, PythonCache; print('native' if Cache is not PythonCache else 'Python fallback')"
```

If the extension cannot be compiled, the same interface works in pure Python.
Running directly from an unbuilt checkout also uses the fallback. No
third-party runtime packages are required.

```python
from fair_cache import Cache, CacheItem

cache = Cache(4)
cache.put(CacheItem("a1", 5, "A"))
cache.put(CacheItem("b1", 8, "B"))
cache.put(CacheItem("b2", 9, "B"))
cache.put(CacheItem("a2", 10, "A"))

victim = cache.put(CacheItem("c1", 11, "C"))
assert victim.id == "a1"
assert len(cache) == 4
cache.print()
```

```text
[
  {a2, 10, A}
  {b1, 8, B}, {b2, 9, B}
  {c1, 11, C}
]
```

B reached two items first. A still holds the oldest item, so A loses the tie.

```mermaid
flowchart LR
    A["A · a1 at 5, a2 at 10"] --> T["2 items each"]
    B["B · b1 at 8, b2 at 9"] --> T
    T --> H["Compare heads<br/>5 precedes 8"]
    H --> E["Evict a1"]
    E --> P["Insert c1 for C"]
```

## Write a batch

When items are already available together, `put_many` saves one interpreter
call per item. It returns one result per input in order, including `None`
while the cache is filling.

```python
from fair_cache import Cache, CacheItem

cache = Cache(2)
items = (CacheItem("a1", 1, "A"), CacheItem("b1", 2, "B"), CacheItem("a2", 3, "A"))
assert cache.put_many(items) == [None, None, items[0]]
```

Use finite batches. The input is materialized first. If an item fails validation,
earlier valid writes remain applied. A batch of B items takes O(B) time on
the fixed-width implementations and needs O(B) space for results and input.

## Choose an index

All three implementations share the same API. Import `PythonCache` or
`HeapCache` explicitly to compare with the automatic default.

| Implementation | Full-cache `put` including eviction | How it chooses a queue |
| --- | --- | --- |
| [`Cache` with native extension](fair_cache/_native.c) | **O(1) with fixed-width keys** | Compare the oldest staged item, trie winner and last writer |
| [`PythonCache`](fair_cache/trie.py) | **O(1) with fixed-width keys** | Follow the zero branches of a compressed binary trie |
| [`HeapCache`](fair_cache/heap.py) | O(log(U + 1)) expected amortized | Read the root of an indexed binary heap and repair the heap |

For U active users and N items, each implementation needs O(N) storage
plus fixed overhead. The native index reserves up to 1 MiB for lookup slots
on a 64-bit build. Construction and `len(cache)` take O(1). Printing visits
every item once and costs O(N) for bounded output per item.

The worst-case bit-test bound depends on the input limits. The native
owner trie tests at most 520 bits per path. The Python tries use at most
128 bits for priorities and 513 bits for owners. See the [index design](docs/design.md)
and [same-machine timings](docs/benchmarks.md) for the trade-offs.

## Input contract

- `Cache(capacity)` takes a positive unsigned 64-bit integer. Capacity counts
  items, regardless of payload size.
- `CacheItem(id, timestamp, user_id, data=None)` stores the optional payload
  by reference. Callers supply unique item IDs. The cache does not check IDs.
- Call `put` sequentially with strictly increasing signed 64-bit integer
  timestamps across all users. User IDs are strings of at most 64 UTF-8 bytes.
  Invalid timestamps and user IDs raise `ValueError` before eviction.
- `put(item)` returns the evicted object or `None` if there was room.
  `addItem(item)` is an alias. This example implements insertion and inspection
  only. There is no read operation that changes priority.
- `print()` groups items by owner, oldest first within each group. Group order
  depends on the index. Payloads are omitted.

## Verify locally

```sh
python -m unittest -v
python benchmark.py
```

The [test suite](test_fair_cache.py) compares each implementation with a
linear scan over 18,000 seeded insertions, checks both eviction examples,
and exercises invalid inputs, queue turnover, collisions, batch failures,
payload lifetime and timestamp boundaries.
[GitHub Actions](.github/workflows/tests.yml) runs the tests, a small
benchmark, and a package installation check on pushes and pull requests.
