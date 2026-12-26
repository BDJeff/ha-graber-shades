"""Generation-aware dirty state; no I/O, motor identities or polling policy."""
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
