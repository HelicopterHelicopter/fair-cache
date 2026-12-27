"""Bounded multi-user FIFO caches with count-based fair eviction."""

from ._base import CacheItem
from .heap import HeapCache
from .trie import Cache

__all__ = ["Cache", "CacheItem", "HeapCache"]
