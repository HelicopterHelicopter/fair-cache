"""Fair eviction with one FIFO per user and a fixed-width priority index."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass

from ._base import CacheItem, _BaseCache


@dataclass(slots=True)
class _Leaf:
    key: int
    queue: deque[CacheItem]


@dataclass(slots=True)
class _Branch:
    # A single bit, strictly less significant than the parent's bit.
    mask: int
    children: list[_Leaf | _Branch]


class _Index:
    """Compressed binary trie. Each path tests at most one bit per key bit."""

    def __init__(self) -> None:
        self.root: _Leaf | _Branch | None = None

    def _find_leaf(self, key: int) -> _Leaf | None:
        node = self.root
        while isinstance(node, _Branch):
            node = node.children[bool(key & node.mask)]
        return node

    def get(self, key: int) -> deque[CacheItem] | None:
        leaf = self._find_leaf(key)
        return leaf.queue if leaf is not None and leaf.key == key else None

    def insert(self, key: int, queue: deque[CacheItem]) -> None:
        leaf = _Leaf(key, queue)
        other = self._find_leaf(key)
        if other is None:
            self.root = leaf
            return
        if other.key == key:
            raise KeyError(key)

        # Split at the most significant bit that distinguishes these keys.
        mask = 1 << ((key ^ other.key).bit_length() - 1)
        parent = None
        node = self.root
        while isinstance(node, _Branch) and node.mask > mask:
            parent = node
            node = node.children[bool(key & node.mask)]
        assert node is not None
        children = [node, leaf] if key & mask else [leaf, node]
        branch = _Branch(mask, children)
        if parent is None:
            self.root = branch
        else:
            parent.children[bool(key & parent.mask)] = branch

    def remove(self, key: int) -> None:
        grandparent = parent = None
        node = self.root
        while isinstance(node, _Branch):
            grandparent, parent = parent, node
            node = node.children[bool(key & node.mask)]
        if node is None or node.key != key:
            raise KeyError(key)
        if parent is None:
            self.root = None
            return

        # Bypass the now-unary branch, keeping the other subtree intact.
        sibling = parent.children[not (key & parent.mask)]
        if grandparent is None:
            self.root = sibling
        else:
            grandparent.children[bool(key & grandparent.mask)] = sibling

    def minimum(self) -> deque[CacheItem]:
        node = self.root
        while isinstance(node, _Branch):
            node = node.children[0]
        assert node is not None
        return node.queue

    def queues(self) -> Iterator[deque[CacheItem]]:
        """Visit queues in ascending key order for printing."""
        stack = [self.root] if self.root else []
        while stack:
            node = stack.pop()
            if isinstance(node, _Branch):
                stack.extend(reversed(node.children))
            else:
                yield node.queue


class Cache(_BaseCache):
    """Index users and eviction priorities with two compressed binary tries."""

    def __init__(self, capacity: int) -> None:
        super().__init__(capacity)
        self._users = _Index()
        self._priorities = _Index()

    def _queues(self) -> Iterator[deque[CacheItem]]:
        return self._users.queues()

    def _priority(self, queue: deque[CacheItem]) -> int:
        # Minimizing the upper half maximizes count. The lower half orders
        # signed timestamps from oldest to newest, breaking ties in count.
        return ((self._capacity - len(queue)) << 64) | (queue[0].timestamp + (1 << 63))

    def _evict(self) -> CacheItem:
        victim = self._priorities.minimum()
        self._priorities.remove(self._priority(victim))
        evicted = victim.popleft()
        if victim:
            self._priorities.insert(self._priority(victim), victim)
        else:
            self._users.remove(_user_key(evicted.user_id.encode("utf-8")))
        return evicted

    def _append(self, item: CacheItem, owner: bytes) -> None:
        user = _user_key(owner)
        queue = self._users.get(user)
        if queue is None:
            queue = deque()
            self._users.insert(user, queue)
        else:
            self._priorities.remove(self._priority(queue))
        queue.append(item)
        self._priorities.insert(self._priority(queue), queue)


def _user_key(owner: bytes) -> int:
    # The leading one distinguishes e.g. b"A" from b"\x00A".
    return int.from_bytes(b"\x01" + owner, "big")
