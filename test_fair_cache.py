import gc
import io
import random
import unittest
import weakref
from collections import Counter
from contextlib import redirect_stdout

from fair_cache import Cache, CacheItem, HeapCache, PythonCache


EXAMPLE = [
    CacheItem("c1", 4, "C"),
    CacheItem("a1", 5, "A"),
    CacheItem("b1", 8, "B"),
    CacheItem("a2", 10, "A"),
    CacheItem("b2", 11, "B"),
    CacheItem("a3", 12, "A"),
    CacheItem("b3", 15, "B"),
    CacheItem("b4", 20, "B"),
]


class CacheContract:
    cache_type: type[Cache] | type[HeapCache]

    def test_examples(self):
        for capacity, expected in [(8, "b1"), (7, "a1")]:
            with self.subTest(capacity=capacity):
                cache = self.cache_type(capacity)
                for item in EXAMPLE[:capacity]:
                    self.assertIsNone(cache.put(item))
                evicted = cache.put(CacheItem("d1", 21, "D"))
                self.assertEqual(evicted.id, expected)
                self.assertEqual(len(cache), capacity)

    def test_last_user_to_reach_max_can_have_oldest_item(self):
        cache = self.cache_type(4)
        for ts, user in enumerate("ABBA"):
            cache.put(CacheItem(str(ts), ts, user))
        # A reached two items after B. B is also the incoming owner.
        self.assertEqual(cache.put(CacheItem("4", 4, "B")).id, "0")
        self.assertEqual(cache.put(CacheItem("5", 5, "C")).id, "1")

    def test_priority_uses_new_head_after_eviction(self):
        cache = self.cache_type(5)
        for ts, user in enumerate("ABAAB"):
            cache.put(CacheItem(str(ts), ts, user))
        self.assertEqual(cache.put(CacheItem("5", 5, "C")).id, "0")
        self.assertEqual(cache.put(CacheItem("6", 6, "D")).id, "1")

    def test_capacity_one_and_timestamp_extremes(self):
        cache = self.cache_type(1)
        first = CacheItem("a", -(1 << 63), "A", {"value": 7})
        second = CacheItem("b", 0, "A")
        cache.put(first)
        self.assertIs(cache.put(second), first)
        self.assertIs(cache.put(CacheItem("c", (1 << 63) - 1, "B")), second)

    def test_print(self):
        cache = self.cache_type(4)
        output = io.StringIO()
        with redirect_stdout(output):
            cache.print()
            for item in EXAMPLE[1:4]:
                cache.addItem(item)
            cache.print()
        self.assertEqual(
            output.getvalue(),
            "[\n]\n[\n  {a1, 5, A}, {a2, 10, A}\n  {b1, 8, B}\n]\n",
        )

    def test_invalid_input_does_not_evict(self):
        for capacity in [0, -1, 1 << 64, True, 2.5]:
            with self.assertRaises(ValueError):
                self.cache_type(capacity)
        cache = self.cache_type(1)
        first = CacheItem("a", 3, "A")
        cache.put(first)
        for ts, user in [
            (2, "B"), (3, "B"), (1 << 63, "B"), (4, "é" * 33),
            (4, "a" * 65), (4, None), (4.5, "A"),
        ]:
            with self.assertRaises(ValueError):
                cache.put(CacheItem("b", ts, user))
        self.assertIs(cache.put(CacheItem("b", 4, "é" * 32)), first)

    def test_against_linear_scan(self):
        rng = random.Random(127)
        users = ["", "\x00", "A", "\x00A", "猫", "x" * 64] + [
            f"user-{i}" for i in range(40)
        ]
        for capacity in [1, 2, 7, 16, 64, 150]:
            cache = self.cache_type(capacity)
            reference = []
            for ts in range(3000):
                item = CacheItem(str(ts), ts, rng.choice(users))
                expected = None
                if len(reference) == capacity:
                    counts = Counter(entry.user_id for entry in reference)
                    # max returns the first maximum in insertion order.
                    expected = max(reference, key=lambda e: counts[e.user_id])
                    reference.remove(expected)
                reference.append(item)
                self.assertIs(cache.put(item), expected, (capacity, ts))
                self.assertEqual(len(cache), len(reference))

    def test_turnover_with_all_users_tied(self):
        cache = self.cache_type(32)
        for ts in range(2048):
            evicted = cache.put(CacheItem(str(ts), ts, str(ts)))
            if ts >= 32:
                self.assertEqual(evicted.timestamp, ts - 32)
        self.assertEqual(sum(1 for _ in cache._queues()), 32)

    def test_same_user_remains_largest(self):
        cache = self.cache_type(4)
        for ts, owner in enumerate("ABBB"):
            cache.put(CacheItem(str(ts), ts, owner))
        for ts in range(4, 500):
            self.assertEqual(cache.put(CacheItem(str(ts), ts, "B")).timestamp, ts - 3)

    def test_batch_identity_and_partial_failure(self):
        cache = self.cache_type(capacity=3)
        self.assertIsNone(cache.put(item=EXAMPLE[0]))
        self.assertEqual(cache.put_many([]), [])
        victims = cache.put_many(iter(EXAMPLE[1:4]))
        self.assertEqual(victims[:2], [None, None])
        self.assertIs(victims[2], EXAMPLE[0])
        with self.assertRaises(ValueError):
            cache.put_many([EXAMPLE[4], EXAMPLE[4], EXAMPLE[5]])
        self.assertIs(cache.addItem(item=EXAMPLE[5]), EXAMPLE[2])

    def test_payload_lifetime_and_cycle_collection(self):
        class Payload:
            pass

        cache = self.cache_type(3)
        payload = Payload()
        payload.cache = cache
        ref = weakref.ref(payload)
        cache.put(CacheItem("1", 1, "A", payload))
        cache.put(CacheItem("2", 2, "A", payload))
        cache.put(CacheItem("3", 3, "B", payload))
        del cache, payload
        gc.collect()
        self.assertIsNone(ref())

    def test_rejected_large_timestamps_and_unencodable_user(self):
        cache = self.cache_type((1 << 64) - 1)
        for ts in (-(1 << 63) - 1, 1 << 63, 1 << 400, True):
            with self.assertRaises(ValueError):
                cache.put(CacheItem("x", ts, "X"))
        with self.assertRaises(ValueError):
            cache.put(CacheItem("x", 0, "\ud800"))
        self.assertEqual(len(cache), 0)
        cache.put(CacheItem("x", -1, "ok"))
        self.assertEqual(len(cache), 1)


class TrieTests(CacheContract, unittest.TestCase):
    cache_type = PythonCache


@unittest.skipIf(Cache is PythonCache, "optional native extension not built")
class NativeTests(CacheContract, unittest.TestCase):
    cache_type = Cache

    def test_collisions_and_changing_workloads(self):
        # These IDs have identical eight-byte suffixes and collide in every
        # direct slot. Also mix in empty, short, and maximum-length user IDs.
        rng = random.Random(245)
        users = [f"{i:056d}abcdefgh" for i in range(80)] + [
            "x" * i for i in range(65)
        ] + ["猫", "\x00", "\x00A", "A", "🙂" * 16]
        for capacity in [1, 3, 8, 47, 120]:
            fast, reference = Cache(capacity), PythonCache(capacity)
            for phase in range(20):
                group = rng.sample(users, rng.choice([1, 3, 16, 100]))
                records = [
                    CacheItem(str(i), (1 << 50) + i * 29, rng.choice(group))
                    for i in range(phase * 250, (phase + 1) * 250)
                ]
                expected = reference.put_many(records)
                for got, want in zip(fast.put_many(records), expected, strict=True):
                    self.assertIs(got, want)
                self.assertEqual(self.contents(fast), self.contents(reference))

    @staticmethod
    def contents(cache):
        return {queue[0].user_id: list(queue) for queue in cache._queues()}

    def test_subclass_and_missing_fields(self):
        class Derived(CacheItem):
            pass

        cache = Cache(1)
        item = Derived("x", 1, "A")
        cache.put(item)
        with self.assertRaises(AttributeError):
            cache.put(object.__new__(CacheItem))
        self.assertIs(cache.put(Derived("y", 2, "B")), item)


class HeapTests(CacheContract, unittest.TestCase):
    cache_type = HeapCache

    def test_heap_positions_and_space_under_churn(self):
        cache = HeapCache(40)
        rng = random.Random(19)
        for ts in range(1000):
            cache.put(CacheItem(str(ts), ts, str(rng.randrange(56))))
            self.assertEqual(len(cache._heap), len(cache._users))
            self.assertLessEqual(len(cache._heap), len(cache))
            for i, entry in enumerate(cache._heap):
                self.assertEqual(entry.index, i)
                self.assertIs(cache._users[entry.owner], entry)
                if i:
                    self.assertLessEqual(cache._heap[(i - 1) // 2].priority, entry.priority)


if __name__ == "__main__":
    unittest.main()
