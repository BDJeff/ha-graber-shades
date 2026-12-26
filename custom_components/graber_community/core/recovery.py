"""Ephemeral explicit-target recovery from new measured connectivity evidence.

No persisted motor intent, identity preference, timer-generated target or replay
of an acknowledged/uncertain write. A new user/control request supersedes the
old token before waiting for a connection. Each recovered source gets at most
one additional safe sweep during the caller's existing bounded time window.
"""
import time
import math


class IntentRecovery:
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.token = 0
        self.targets = {}
        self.safe = False
        self.failed_at = 0.
        self.expires = 0.
        self.used_sources = set()

    def cancel(self):
        self.token += 1
        self.targets = {}
        self.safe = False
        self.used_sources.clear()

    def begin(self, targets, lifetime):
        if (len(targets) != 1 or any(r not in {'top', 'bottom'} or type(v) is not int
                               or not 0 <= v <= 100 for r, v in targets.items())
                or type(lifetime) not in (int, float) or not math.isfinite(lifetime) or lifetime <= 0):
            raise ValueError('Invalid explicit recovery target')
        self.cancel()
        self.targets = dict(targets)
        self.expires = self.clock() + lifetime
        return self.token

    def current(self, token):
        if self.targets and self.clock() >= self.expires:
            self.cancel()
        return token == self.token and bool(self.targets)

    def safe_failure(self, token):
        if self.current(token):
            self.safe = True
            self.failed_at = self.clock()

    def block(self, token):
        if self.current(token):
            self.safe = False

    def observe(self, positions, source, measured_at, *, settled):
        token = self.token
        if not self.current(token) or not settled:
            return None
        if (not isinstance(positions, dict)
                or any(type(positions.get(r)) is not int or not 0 <= positions[r] <= 100 for r in self.targets)
                or type(measured_at) not in (int, float) or not math.isfinite(measured_at)
                or measured_at > self.clock()):
            return None
        if all(type(positions.get(r)) is int and abs(positions[r] - v) <= 1
               for r, v in self.targets.items()):
            self.cancel()
            return None
        if (not self.safe or not isinstance(source, str) or not source
                or source in self.used_sources or measured_at < self.failed_at):
            return None
        self.safe = False
        self.used_sources.add(source)
        return token, dict(self.targets)
