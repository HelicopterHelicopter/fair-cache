import io
import random
import unittest
from collections import Counter
from contextlib import redirect_stdout

from fair_cache import Cache, CacheItem, HeapCache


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


class TrieTests(CacheContract, unittest.TestCase):
    cache_type = Cache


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
