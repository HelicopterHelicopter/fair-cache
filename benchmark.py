"""Compare full-cache puts on identical, pre-generated streams."""

import argparse
import platform
import random
from statistics import median
from time import perf_counter_ns

from fair_cache import Cache, CacheItem, HeapCache


def stream(workload: str, users: int, puts: int, seed: int) -> list[CacheItem]:
    rng = random.Random(seed)
    names = [f"user-{i}" for i in range(users)]
    owners = names * (1 if workload == "turnover" else 4)
    if workload == "uniform":
        owners.extend(rng.choice(names) for _ in range(puts))
    elif workload == "ties":
        owners.extend(names[i % users] for i in range(puts))
    elif workload == "turnover":
        owners.extend(f"new-{i}" for i in range(puts))
    else:
        raise ValueError(workload)
    return [CacheItem(str(ts), ts, user) for ts, user in enumerate(owners)]


def compare(items: list[CacheItem], capacity: int, repeats: int) -> tuple[float, float]:
    # An untimed pass warms up the code and verifies every eviction by identity.
    trie, heap = Cache(capacity), HeapCache(capacity)
    for item in items:
        if trie.put(item) is not heap.put(item):
            raise RuntimeError(f"Different victims at timestamp {item.timestamp}")
    del trie, heap

    initial, writes = items[:capacity], items[capacity:]
    samples = {Cache: [], HeapCache: []}
    for run in range(repeats):
        order = (Cache, HeapCache) if run % 2 == 0 else (HeapCache, Cache)
        for implementation in order:
            cache = implementation(capacity)
            for item in initial:
                cache.put(item)
            start = perf_counter_ns()
            for item in writes:
                cache.put(item)
            elapsed = perf_counter_ns() - start
            samples[implementation].append(elapsed / (len(writes) * 1000))
    return median(samples[Cache]), median(samples[HeapCache])


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", type=positive, nargs="+", default=[16, 256, 4096])
    parser.add_argument("--puts", type=positive, default=10000)
    parser.add_argument("--repeats", type=positive, default=5)
    parser.add_argument("--seed", type=int, default=127)
    args = parser.parse_args()
    print(platform.python_implementation(), platform.python_version(), platform.platform())
    print(f"{args.puts} puts per run, {args.repeats} runs, seed {args.seed}")
    print()
    print("| Workload | Capacity | Trie (us/put) | Heap (us/put) |")
    print("| --- | ---: | ---: | ---: |")
    for workload in ("uniform", "ties", "turnover"):
        for users in args.users:
            items = stream(workload, users, args.puts, args.seed)
            capacity = len(items) - args.puts
            trie, heap = compare(items, capacity, args.repeats)
            print(f"| {workload} | {capacity} | {trie:.2f} | {heap:.2f} |", flush=True)


if __name__ == "__main__":
    main()
