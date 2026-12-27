# Designing an O(1) Fair Cache — Beyond LRU and LFU

[Fair Cache](../README.md) · [Native source](../fair_cache/_native.c) · [Python trie](../fair_cache/trie.py) · [Heap](../fair_cache/heap.py) · [Benchmarks](benchmarks.md)

Four writes fill a shared cache. A writes first, B writes twice, then A writes
again. C wants a slot. Which item goes?

| Insertion time | 5 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- |
| Item | a1 | b1 | b2 | a2 |
| Owner | A | B | B | A |

The policy chooses the user holding the most items. A and B both hold two,
so the oldest item among them breaks the tie. **Evict a1.** B reached two
items first, but its oldest item is three ticks younger.

That small distinction determines which data structures work.

## Why a frequency list gets the tie wrong

[Constant-time LFU](https://arxiv.org/abs/2110.11602) groups items by access
frequency. Moving an item to the next frequency requires only a local change.
The paper permits any member of the least frequent group to leave.

For this cache, try grouping users by item count. A write or eviction changes
one count by one, so updating the count buckets looks equally easy. Suppose
we append each user to the back of its new bucket.

| After write | Users with one item | Users with two items |
| --- | --- | --- |
| a1 | A | — |
| b1 | A, B | — |
| b2 | A | B |
| a2 | — | B, A |

Taking the front of the largest bucket would evict b1. Taking the back
fails for the sequence a1, b1, a2, b2. Either shortcut uses the time a user
reached two items. The policy needs the time of their **oldest surviving
item**. The [regression tests](../test_fair_cache.py) cover both orders.

## Keep one candidate per user

A FIFO queue per user makes its oldest item available at the front. Since
timestamps strictly increase, a new insertion goes to the back. Only a head
can be evicted, so only one candidate per nonempty queue belongs in the
priority index.

Rank the queues by the pair `(capacity - count, head timestamp)` in
ascending order. The following diagram uses a capacity of seven.

```mermaid
flowchart LR
    A["A · 3 items<br/>5, 10, 12"] --> PA["4, 5"]
    B["B · 3 items<br/>8, 11, 15"] --> PB["4, 8"]
    C["C · 1 item<br/>4"] --> PC["6, 4"]
    PA --> M["Minimum pair<br/>4, 5"]
    PB --> M
    PC --> M
    M --> V["Evict a1 at 5"]
```

C has the oldest item overall. Its first field is 6, so it loses to both
queues of length three in the priority comparison. A beats B on the second
field. After a1 leaves, A's new pair is `(5, 10)`. If the incoming item
belongs to a new user D, B now has the only queue of length three.

## Pack the comparison into 128 bits

The two fields occupy 64 bits each. Signed timestamps need a small adjustment
before they can be compared as unsigned integers.

```python
priority = ((capacity - count) << 64) | (head_timestamp + (1 << 63))
```

Adding 2⁶³ maps the earliest signed timestamp to zero and the latest to
2⁶⁴ − 1, preserving order. A difference of one in the upper field outweighs
the entire lower field. Distinct head timestamps guarantee distinct keys.

The [original Python implementation](../fair_cache/trie.py) stores one mapping from
user IDs to queues and another from these priorities to the same queues.
Each branch tests the most significant bit where the keys below it differ.
Common stretches of bits take no space. Following zero branches finds the
smallest key because the first differing bit decides the order.

Here is a **four-bit illustration** of the same traversal. The second bit
is identical in all three keys, so the trie skips it.

```mermaid
flowchart TD
    R{"Bit 3"} -->|0| L{"Bit 1"}
    R -->|1| C["1001 · 9"]
    L -->|0| A["0001 · 1 · minimum"]
    L -->|1| B["0010 · 2"]
```

To insert a new key, walk to a leaf, XOR the keys, and locate the highest
differing bit. A second walk finds where to insert that branch. Deleting a
leaf replaces its parent with its sibling. Every branch continues to have
two children.

## Keep both indexes consistent

A queue's priority depends on its length and head. Remove its old priority
**before** mutating the queue. Otherwise a second lookup could search for
the new key while the old one is still in the index.

1. Validate the timestamp and owner. A rejected write leaves the cache intact.
2. If full, find the minimum priority, remove it, and pop the queue head.
   Reinsert the shorter queue with its new priority or remove its empty owner.
3. Look up the incoming owner. Remove its old priority if present, append
   the new item, and insert the resulting priority.

Looking up the writer after eviction handles the case where a user replaces
their only item. After each successful write, both indexes again have one
entry for each active user, and each FIFO remains in timestamp order.
These invariants make the next minimum exactly the required victim.

## What O(1) means here

Each trie path tests strictly descending bit positions. With a K-bit key,
a path has at most K branch tests. A priority has 128 bits. A user ID has at
most 64 UTF-8 bytes plus a leading marker bit, giving 513 bits. The marker
keeps leading zero bytes significant. A write changes at most two queues
and performs a bounded number of walks.

The **worst-case work is constant in the number of users and items under
these fixed limits**. If K varies, each walk can take O(K) bit tests, and
wide integer operations may themselves cost more. The bound describes
algorithmic work and gives no real-time latency guarantee in Python.

A compressed binary trie with U leaves has U − 1 branches when nonempty.
Both indexes together take O(U) space, and the queues hold N items in total.
[Apache Commons' Patricia trie documentation](https://commons.apache.org/proper/commons-collections/apidocs/src-html/org/apache/commons/collections4/trie/PatriciaTrie.html)
also describes trie operations in terms of key width.

## How the native implementation reduces work

The Python implementation removes and reinserts priority keys even when the
same owner both loses and gains an item. The [CPython extension](../fair_cache/_native.c)
uses a single compressed trie over user IDs. Each branch remembers the winner
and runner-up from its two children. The comparison still favors a longer
queue and then an older head.

Three candidates suffice to choose the next victim.

1. **The trie winner** represents the indexed queues. When a winner loses
   an item, compare the new candidate with the stored runner-up at each
   branch it previously won. Once it reaches a branch it already lost, its
   lower priority cannot change the winner there. Update that runner-up and stop.
2. **The first waiting user** represents newly arrived single-item queues.
   They wait in arrival order. A second item moves the user into the trie.
   A queue that shrinks to one item stays indexed, since its remaining
   item could be older than anything in the waiting list.
3. **The previous writer** may have gained an item without an immediate
   update to its path. It is the only user whose priority could have improved.
   Compare it directly with the other candidates. If it wins and loses an
   item, its count returns to the indexed count. Only its head became newer.
   If a different user wins, repair the writer's path before changing the tree.

The most common full-cache write moves the evicted item's FIFO link to the
writer's queue. When the writer owns the victim, the queue simply rotates.
Python receives the original evicted object, including its payload.

Each owner ID maps to a lookup slot that holds up to two waiting users and
a hint for a trie leaf. Every hit checks the full ID. More collisions go to
the trie. IDs sharing an eight-byte suffix intentionally exercise this path
in the tests. A length byte followed by up to 64 UTF-8 bytes bounds each
trie path at 520 bit tests. There are no variable-length collision chains
or growing hash tables.

The slot table is allocated at construction, with 16 to 32,768 slots
depending on capacity. On a 64-bit build this costs 512 bytes to 1 MiB,
even for an empty cache. The other structures grow with resident items.
For a very large, sparsely populated cache this overhead may matter.

The batch API materializes its input once, then calls the same native write
routine for each item. It builds a list of results, saving repeated trips
through the interpreter. The algorithm remains sequential.

## The heap alternative

The [indexed heap](../fair_cache/heap.py) uses the equivalent priority
`(-count, head timestamp)`. Each dictionary entry knows its heap position.
When a queue grows, it can only move up. A shortened queue or replacement
at the root can only move down. Updating positions on every swap avoids
leaving stale records behind. The heap performs O(log(U + 1)) comparisons
per update, with expected amortized dictionary and list costs.

The [benchmarks](benchmarks.md) include both Python implementations and the
native extension. Index maintenance has a cost even when the path length is
bounded. Measure on the expected distribution of writers.
