# Benchmarking full-cache writes

[Fair Cache](../README.md) · [Design notes](design.md) · [Benchmark source](../benchmark.py)

How much work does one insertion take when every write forces an eviction?
On this machine, the heap had the lower median time in all six cases with
16 or 256 users. The trie had the lower median at 4,096 users in each workload.
The data does not establish a universal crossover point.

## Reproduce the run

From the repository root, run the benchmark with Python 3.10 or later.
These are the defaults used for the table.

```sh
python benchmark.py --users 16 256 4096 --puts 10000 --repeats 5 --seed 127
```

For a quick check, use `python benchmark.py --users 8 64 --puts 200 --repeats 1`.

## Results

CPython 3.12.0 on Windows 11, AMD Ryzen 7 7840HS. Values are **microseconds
per put**, reported as the median of five run averages. Lower is faster.

| Workload | Users | Capacity | Trie (µs/put) | Heap (µs/put) |
| --- | ---: | ---: | ---: | ---: |
| Uniform | 16 | 64 | 12.65 | **6.94** |
| Uniform | 256 | 1,024 | 14.76 | **12.09** |
| Uniform | 4,096 | 16,384 | **18.40** | 22.93 |
| Ties | 16 | 64 | 7.00 | **3.35** |
| Ties | 256 | 1,024 | 9.44 | **7.35** |
| Ties | 4,096 | 16,384 | **10.65** | 12.13 |
| Turnover | 16 | 16 | 7.63 | **4.29** |
| Turnover | 256 | 256 | 10.42 | **8.12** |
| Turnover | 4,096 | 4,096 | **13.68** | 14.55 |

## Workloads

- **Uniform** starts with four items per user. Each writer is sampled
  uniformly from the original users. Counts diverge as writes arrive.
- **Ties** starts with the same four items per user and repeats the original
  round-robin order. All counts tie before each eviction. The writer replaces
  its own oldest item and keeps its queue.
- **Turnover** starts with one item per user. Every write introduces a fresh
  user, so each eviction removes a queue and each insertion creates one.

## Method

1. Generate the sequence once using a local random generator. Both caches
   receive the same objects in the same order.
2. Run both caches untimed and verify that every call returns the identical
   victim object or that both return `None`. A discrepancy stops the run.
3. Start each timed sample with a fresh, prefilled cache. Alternate which
   implementation runs first between repetitions.
4. Measure the loop of 10,000 calls with `perf_counter_ns()`. Include input
   validation, eviction, and index updates. Exclude generation, warm-up,
   initial fill, comparison, and printing.

The timing includes Python interpreter overhead and normal garbage collection.
It measures average cost over a batch. A worst-case bound on trie depth says
nothing about individual wall-clock latency. Actual paths can grow with the
number of users before reaching their fixed limit. Repeat on your target
machine and workload before choosing an index.
