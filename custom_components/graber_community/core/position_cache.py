"""Generation-aware dirty state; no I/O, motor identities or polling policy."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import time


class PositionCacheGuard:
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.generation = 0
        self.dirty = False
        self.holds = 0
        self.settle_until = 0.

    def invalidate(self, *, settle_seconds=0):
        self.generation += 1
        self.dirty = True
        self.settle_until = max(self.settle_until, self.clock() + max(0., settle_seconds))

    def begin_change(self):
        self.holds += 1
        self.invalidate()

    def finish_change(self, *, settle_seconds=0):
        if self.holds < 1:
            raise ValueError("No external position change is active")
        self.holds -= 1
        self.invalidate(settle_seconds=settle_seconds)

    def can_confirm(self, generation):
        return generation == self.generation and not self.holds and self.clock() >= self.settle_until

    def confirm(self, generation):
        if not self.can_confirm(generation):
            return False
        self.dirty = False
        return True


@dataclass
class _Flight:
    key: tuple
    users: int = 0
    pairs: int = 0
    result: tuple | None = None


class PositionReads:
    '''Group overlapping requests before the existing motor lock.

    There is no task to cancel and no grace period. The first caller to get
    the lock measures. A cancelled reader leaves the next caller in charge.
    Once published, a measurement is visible only to registered waiters.
    '''
    def __init__(self):
        self.active = {}
        self.counts = Counter()

    @contextmanager
    def request(self, key, *, pair, directed):
        self.counts["requests"] += 1
        # A directed/deferred probe must earn evidence on its own receiver.
        flight = _Flight(key) if directed else self.active.setdefault(key, _Flight(key))
        flight.users += 1
        flight.pairs += int(pair)
        try:
            yield flight
        finally:
            flight.pairs -= int(pair)
            flight.users -= 1
            if not flight.users and self.active.get(key) is flight:
                del self.active[key]

    def published(self, flight, revision, completed_key):
        if self.active.get(flight.key) is flight:
            del self.active[flight.key]
            flight.result = (revision, completed_key)
