"""The public contract shared by both queue indexes."""

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CacheItem:
    """An item with a caller-supplied unique ID and optional payload."""

    id: str
    timestamp: int
    user_id: str
    data: object = None


class _BaseCache(ABC):
    def __init__(self, capacity: int) -> None:
        if type(capacity) is not int or not 0 < capacity < 1 << 64:
            raise ValueError("capacity must be a positive 64-bit unsigned integer")
        self._capacity = capacity
        self._size = 0
        self._last_timestamp = -(1 << 63) - 1

    def __len__(self) -> int:
        return self._size

    def put(self, item: CacheItem) -> CacheItem | None:
        """Insert in timestamp order. Return the victim, or None if there was room."""
        ts = item.timestamp
        if type(ts) is not int or not -(1 << 63) <= ts < 1 << 63:
            raise ValueError("timestamp must be a signed 64-bit integer")
        if ts <= self._last_timestamp:
            raise ValueError("timestamps must be strictly increasing")
        if not isinstance(item.user_id, str) or len(item.user_id) > 64:
            raise ValueError("user_id must be a string of at most 64 UTF-8 bytes")
        owner = item.user_id.encode("utf-8")
        if len(owner) > 64:
            raise ValueError("user_id exceeds 64 UTF-8 bytes")

        # Choose from the pre-insertion state, even when the writer is tied.
        evicted = None
        if self._size == self._capacity:
            evicted = self._evict()
        else:
            self._size += 1
        self._append(item, owner)
        self._last_timestamp = ts
        return evicted

    addItem = put

    def put_many(self, items: Iterable[CacheItem], /) -> list[CacheItem | None]:
        """Materialize the input, then perform writes in order until the first error."""
        return [self.put(item) for item in tuple(items)]

    def print(self) -> None:
        """Print one line per user, oldest item first, omitting payloads."""
        print("[")
        for queue in self._queues():
            entries = (f"{{{item.id}, {item.timestamp}, {item.user_id}}}" for item in queue)
            print("  " + ", ".join(entries))
        print("]")

    @abstractmethod
    def _queues(self) -> Iterator[deque[CacheItem]]: ...

    @abstractmethod
    def _evict(self) -> CacheItem: ...

    @abstractmethod
    def _append(self, item: CacheItem, owner: bytes) -> None: ...
