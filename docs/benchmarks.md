# Benchmarking full-cache writes

[Fair Cache](../README.md) · [Design notes](design.md) · [Benchmark source](../benchmark.py)

With equal numbers of writes in all nine cases, the native implementation
processed individual calls **89.8× faster** and batches **158.0× faster per
item** than the original Python trie. The 100× throughput target was met
in all nine batch cases in this run and two of nine single-call cases.
Results vary with hardware, interpreter, and workload.

## Reproduce the run

From a checkout with a C compiler and Python development headers, run

```sh
python -m pip install -e .
python benchmark.py --users 16 256 4096 --puts 30000 --repeats 7 --seed 127
```

Check for `Backend: native` in the output. The script also runs in fallback
mode. For a quick correctness check, use
`python benchmark.py --users 8 64 --puts 200 --repeats 1`.

## Results

CPython 3.12.0 on Windows 11, AMD Ryzen 7 7840HS, compiled with MSVC.
All timings are **nanoseconds per item**, lower is faster. Both speedup
columns use individual calls to the unmodified `PythonCache.put` algorithm
from commit `ecd8f46` as their baseline. The heap is included for context.

| Workload | Users | Capacity | Python trie | Heap | Native put | Speedup | Native batch | Batch speedup |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Uniform | 16 | 64 | 7866.8 | 4254.7 | 113.4 | 69.4× | 42.0 | 187.2× |
| Uniform | 256 | 1024 | 10813.8 | 9726.5 | 109.9 | 98.4× | 59.5 | 181.8× |
| Uniform | 4096 | 16384 | 16277.1 | 20054.6 | 217.9 | 74.7× | 154.8 | 105.2× |
| Ties | 16 | 64 | 6932.2 | 3634.9 | 91.7 | 75.6× | 34.5 | 201.1× |
| Ties | 256 | 1024 | 9525.8 | 7180.1 | 85.6 | 111.3× | 47.7 | 199.7× |
| Ties | 4096 | 16384 | 12024.9 | 13241.2 | 127.1 | 94.6× | 82.1 | 146.4× |
| Turnover | 16 | 16 | 7891.3 | 4585.5 | 86.3 | 91.4× | 37.3 | 211.6× |
| Turnover | 256 | 256 | 10216.7 | 8172.4 | 88.5 | 115.5× | 50.3 | 203.0× |
| Turnover | 4096 | 4096 | 14007.1 | 15946.9 | 143.5 | 97.6× | 96.4 | 145.3× |

## Workloads

- **Uniform** starts with four items per user. Each writer is sampled
  uniformly from the original users. Counts diverge as writes arrive.
- **Ties** starts with the same four items per user and repeats the original
  round-robin order. All counts tie before each eviction. The writer replaces
  its own oldest item and keeps its queue.
- **Turnover** starts with one item per user. Every write introduces a fresh
  user, so each eviction removes a queue and each insertion creates one.

## Method

1. Generate one sequence per workload and user count. The same objects go
   to all implementations. The timed input is a tuple of 30,000 prebuilt
   items, so the workload excludes item construction.
2. Check every returned victim by identity in an untimed pass with all
   three implementations and the batch API. Abort on any mismatch.
3. Rotate the order of the four cases between repetitions. Each timed pass
   starts with a fresh cache prefilled outside the timer.
4. Time a loop of individual writes or a single `put_many` on the same
   tuple using `perf_counter_ns()`. Include validation, eviction, index
   updates, and, for batches, creating and dropping the results list.
5. Within each sample, accumulate timed passes until at least 10 ms or
   32 passes, whichever comes first. Divide elapsed time by item count.
   Report the median of seven samples. For the combined speedup, divide
   the sum of the nine baseline medians by the sum of the nine native
   medians. Ratios use the unrounded measurements.

Batch throughput describes a caller that already has an ordered collection.
It excludes the time to gather requests. An application receiving one item
at a time should use the individual-call column. Neither measurement
predicts tail latency, and interpreter overhead and garbage collection
can vary between runs.
