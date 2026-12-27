"""Bounded multi-user FIFO caches with count-based fair eviction."""

from ._base import CacheItem, _BaseCache
from .heap import HeapCache
from .trie import Cache as PythonCache

try:
    from ._native import NativeCache
except ModuleNotFoundError as exc:
    if exc.name != "fair_cache._native":
        raise
    Cache = PythonCache
else:
    from itertools import groupby
    from operator import attrgetter

    class Cache(NativeCache):
        """A compressed owner trie with a cached eviction winner per branch."""

        __slots__ = ()
        _model = CacheItem
        print = _BaseCache.print

        def _queues(self):
            for _, group in groupby(self._snapshot(), attrgetter("user_id")):
                yield list(group)

__all__ = ["Cache", "CacheItem", "HeapCache", "PythonCache"]
