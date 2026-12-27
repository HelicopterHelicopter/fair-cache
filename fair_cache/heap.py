"""An indexed min-heap with one live entry per user."""

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass

from ._base import CacheItem, _BaseCache


@dataclass(slots=True)
class _Entry:
    owner: bytes
    queue: deque[CacheItem]
    index: int

    @property
    def priority(self) -> tuple[int, int]:
        return -len(self.queue), self.queue[0].timestamp


class HeapCache(_BaseCache):
    """Use a dictionary for user lookup and a binary heap for eviction."""

    def __init__(self, capacity: int) -> None:
        super().__init__(capacity)
        self._users: dict[bytes, _Entry] = {}
        self._heap: list[_Entry] = []

    def _queues(self) -> Iterator[deque[CacheItem]]:
        return (entry.queue for entry in self._heap)

    def _swap(self, i: int, j: int) -> None:
        heap = self._heap
        heap[i], heap[j] = heap[j], heap[i]
        heap[i].index, heap[j].index = i, j

    def _append(self, item: CacheItem, owner: bytes) -> None:
        heap = self._heap
        entry = self._users.get(owner)
        if entry is None:
            entry = _Entry(owner, deque(), len(heap))
            self._users[owner] = entry
            heap.append(entry)
        entry.queue.append(item)

        # Growing a queue can only move it closer to the root.
        while entry.index:
            parent = (entry.index - 1) // 2
            if heap[parent].priority <= entry.priority:
                break
            self._swap(parent, entry.index)

    def _evict(self) -> CacheItem:
        heap = self._heap
        root = heap[0]
        evicted = root.queue.popleft()
        if not root.queue:
            del self._users[root.owner]
            last = heap.pop()
            if not heap:
                return evicted
            heap[0] = last
            last.index = 0

        # Both a shortened queue and a replacement root can only sift down.
        i = 0
        while 2 * i + 1 < len(heap):
            child = 2 * i + 1
            right = child + 1
            if right < len(heap) and heap[right].priority < heap[child].priority:
                child = right
            if heap[i].priority <= heap[child].priority:
                break
            self._swap(i, child)
            i = child
        return evicted
