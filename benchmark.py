"""Compare full-cache puts on identical, pre-generated streams."""

import argparse
import platform
import random
from statistics import median
from time import perf_counter_ns

from fair_cache import Cache, CacheItem, HeapCache, PythonCache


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


def compare(items: list[CacheItem], capacity: int, repeats: int) -> dict[str, float]:
    # Verify every eviction by identity, including the batch API, before timing.
    baseline, current, heap = PythonCache(capacity), Cache(capacity), HeapCache(capacity)
    victims = Cache(capacity).put_many(items)
    for item, batch_victim in zip(items, victims, strict=True):
        expected = baseline.put(item)
        if (current.put(item) is not expected or heap.put(item) is not expected
                or batch_victim is not expected):
            raise RuntimeError(f"Different victims at timestamp {item.timestamp}")
    del baseline, current, heap, victims

    initial, writes = items[:capacity], tuple(items[capacity:])
    cases = [("python", PythonCache), ("cache", Cache), ("heap", HeapCache), ("batch", Cache)]
    samples = {name: [] for name, _ in cases}
    for run in range(repeats):
        shift = run % len(cases)
        for name, implementation in cases[shift:] + cases[:shift]:
            # A native run may last less than a millisecond. Accumulate
            # multiple fresh runs to reduce timer and scheduler noise.
            elapsed = passes = 0
            while passes < 32 and elapsed < 10_000_000:
                cache = implementation(capacity)
                for item in initial:
                    cache.put(item)
                start = perf_counter_ns()
                if name == "batch":
                    cache.put_many(writes)
                else:
                    for item in writes:
                        cache.put(item)
                elapsed += perf_counter_ns() - start
                passes += 1
            samples[name].append(elapsed / (passes * len(writes)))
    return {name: median(times) for name, times in samples.items()}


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
    print("Backend:", "Python fallback" if Cache is PythonCache else "native")
    print("Median nanoseconds per item. Speedups are relative to PythonCache.put.")
    print("| Workload | Capacity | Python | Heap | Cache | Speedup | Batch | Batch speedup |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    total = {"python": 0.0, "cache": 0.0, "batch": 0.0}
    for workload in ("uniform", "ties", "turnover"):
        for users in args.users:
            items = stream(workload, users, args.puts, args.seed)
            capacity = len(items) - args.puts
            t = compare(items, capacity, args.repeats)
            for name in total:
                total[name] += t[name]
            print(
                f"| {workload} | {capacity} | {t['python']:.1f} | {t['heap']:.1f} | "
                f"{t['cache']:.1f} | {t['python']/t['cache']:.1f}x | "
                f"{t['batch']:.1f} | {t['python']/t['batch']:.1f}x |", flush=True,
            )
    print(f"Equal writes per case: {total['python']/total['cache']:.1f}x single, "
          f"{total['python']/total['batch']:.1f}x batch")


if __name__ == "__main__":
    main()
