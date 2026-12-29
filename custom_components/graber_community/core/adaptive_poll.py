"""Per-motor background scheduling. This code cannot initiate a read or control."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from .deferred import DeferredRecovery


class AdaptivePoll:
    def __init__(self, base, *, clock=monotonic, initial=0):
        self.clock = clock
        self.recovery_scale = 1.0
        self.urgent_base = base
        self.base = base
        self.ceiling = max(base, 3600)
        self.next_at = self.retry_at = clock() + initial
        self.last = self.stamp = None
        self.unchanged = self.failures = 0
        self.pressure = 0.0
        self.evidence = None
        self.tried = set()
        self.cost = self.failed_at = 0.0
        self.busy = False
        self.deferred = DeferredRecovery()

    def invalidate(self):
        self.deferred.reset()
        # A control invalidates the old quiet history. Do not create a second
        # post-travel read. The control's own verification retains priority.
        self.last = self.stamp = None
        self.unchanged = self.failures = 0
        self.pressure = 0.0
        self.evidence = None
        self.tried = set()
        self.cost = self.failed_at = 0.0
        self.next_at = self.retry_at = min(self.next_at, self.clock() + self.base)

    def measured(self, stamp, positions):
        if not stamp or not positions or self.stamp == stamp:
            return
        self.deferred.reset()
        current = dict(positions)
        same = current == self.last and not self.failures
        self.unchanged = min(12, self.unchanged + 1) if same else 0
        self.last, self.stamp, self.failures = current, stamp, 0
        self.evidence = None
        self.tried.clear()
        if not same:
            self.pressure = 0.0
        self.retry_at = self.clock() + self.base
        self._schedule()

    def _schedule(self):
        # Require two unchanged comparisons per doubling. Spend less radio
        # time when a queued read used a substantial part of the base period.
        factor = 2 ** (self.unchanged // 2)
        delay = self.base * factor * (1 + self.pressure)
        self.next_at = self.clock() + min(self.ceiling, delay)

    def due(self, urgent=False):
        return not self.busy and (self.clock() >= self.next_at or
                                  (urgent and self.clock() >= self.retry_at))

    def finish(self, started, *, ok, urgent=False):
        self.busy = False
        now = self.clock()
        self.retry_at = now + self.base
        if not ok:
            self.failed(started)
        elif self.unchanged:
            self.pressure = min(2.0, self.pressure / 2 + max(0, now - started) / self.base)
            self._schedule()
        else:
            self.next_at = self.retry_at
        if urgent and ok:
            self.next_at = min(self.retry_at, self.next_at)

    def failed(self, started):
        # Costs include queue time. A first failed sweep gives 30-60s,
        # then 60-120s, then 120-300s. Always respect a shorter configured base.
        now = self.clock()
        elapsed = max(0.0, now - started)
        self.unchanged = 0
        self.failures = min(8, self.failures + 1)
        self.failed_at = now
        self.evidence = None
        self.cost = elapsed if self.failures == 1 else (self.cost + elapsed) / 2
        delay = min(60.0, 30.0 + self.cost / 2) * 2 ** (self.failures - 1)
        # Movement verification retains its cost-sensitive deadline. Ordinary
        # background reads back off independently, even after demand subsides.
        self.retry_at = now + min(self.urgent_base, 300, delay * self.recovery_scale)
        self.next_at = now + min(self.ceiling, self.base * 2 ** (self.failures - 1))

    def recovery(self, sid, policy, candidates, *, urgent=False):
        """Return None to defer, or a ranked subset for one background read."""
        now = self.clock()
        # Loss of spare slots alone must not resemble a radio recovery.
        visible = {r["source"] for r in candidates}
        if self.evidence is not None:
            self.evidence = self.evidence[0] & visible, self.evidence[1]
        rows = [r for r in candidates if policy.allowed(r["source"], True)]
        if not rows:
            self.evidence = visible, {}
            return None
        signals = {r["source"]: r["rssi"] for r in rows
                   if isinstance(r.get("rssi"), (float, int)) and -127 <= r["rssi"] < 0
                   and isinstance(r.get("sample_age"), (int, float))
                   and 0 <= r["sample_age"] <= policy.signal_interval}
        # A new advertisement alone is insufficient. Look for a new path,
        # an improvement relative to the observed spread, or proof a failed
        # receiver has resumed connecting since the last failed sweep.
        viable = {r["source"] for r in rows}
        better = set()
        if self.evidence is not None:
            previous, old_signals = self.evidence
            better |= viable - previous
            spread = max(old_signals.values(), default=0) - min(old_signals.values(), default=0)
            for src, value in signals.items():
                if src in old_signals and value - old_signals[src] >= max(3, spread / 2):
                    better.add(src)
        for src in viable:
            events = [e for (_, key), entries in policy.history.items() if key == src for e in entries]
            last_bad = max((e["at"] for e in events if not e["ok"]), default=None)
            if last_bad is not None:
                first_good = min((e["at"] for e in events if e["ok"] and e["at"] > last_bad),
                                 default=None)
                # History may use wall time while this scheduler is monotonic.
                if first_good is not None and 0 <= policy.clock() - first_good < now - self.failed_at:
                    better.add(src)
        if self.evidence is None:
            self.evidence = visible, signals
        if not self.due(urgent) and not better:
            return None
        rows = [r for r in rows if r.get("available", True) and not r.get("load")]
        ranked = policy.order(sid, rows, read=True, explore=False)
        if not ranked:
            return None
        ready = [s for s in ranked if not policy.remaining(sid, s)]
        # Prefer available alternatives over recently unsuccessful links.
        pool = ready or ranked
        if not self.due(urgent):
            pool = [s for s in ranked if s in better]
            if not pool:
                return None
        untried = [s for s in pool if s not in self.tried]
        if not untried:
            untried = pool
        first = untried[0]
        chosen = [first]
        # A second path is justified only by independent new evidence and
        # previous success. Never spend a second attempt on an outage probe.
        for src in ready:
            if (src != first and src in better and policy.outage(first) is None and policy.outage(src) is None
                    and policy.health(sid, src)["successes"]):
                chosen.append(src)
                break
        return frozenset(chosen)

    @contextmanager
    def opportunity(self, sid, policy, provide, *, urgent=False, blocked=False):
        if self.busy or blocked:
            yield False
            return
        recovering = self.failures > 0
        sources = None
        pacer = None
        late = None
        if recovering:
            if not urgent and not self.due() and self.deferred.due is None:
                yield False
                return
            rows = provide()
            late = self.deferred.select(sid, policy, rows, urgent=urgent)
            if not late and not urgent and not self.due():
                yield False
                return
            sources = (frozenset([late]) if late else
                       self.recovery(sid, policy, rows, urgent=urgent))
            if not sources:
                self.deferred.arm(policy, rows)
                yield False
                return
            pacer = getattr(policy, "_recovery_pacer", None)
            if pacer is None:
                pacer = policy._recovery_pacer = RecoveryPacer()
            if not pacer.admit(sid, self.clock(), urgent=urgent):
                yield False
                return
            def refresh(*, claimed=False):
                if claimed:
                    self.deferred.consume()
                    return None
                return self.deferred.select(sid, policy, provide(), urgent=urgent)

            if sources <= self.tried:
                self.tried.clear()
            self.evidence = None
        elif not self.due(urgent):
            yield False
            return
        started = self.clock()
        evidence_start = policy.clock() if recovering else None
        self.busy = True
        try:
            with background_read(sid, sources, deferred=refresh if late else False):
                yield True
        finally:
            self.busy = False
            if pacer:
                pacer.release(started, self.clock())
                if self.failures:
                    for source in sources:
                        events = policy.history.get((sid, source), ())
                        if events and events[-1]["at"] >= evidence_start and not events[-1]["ok"]:
                            self.tried.add(source)


class RecoveryPacer:
    """Urgent first, then FIFO within each priority. Normal polling and slot counts are unchanged."""

    def __init__(self):
        self.waiting = {}
        self.active = False
        self.after = 0.0

    def admit(self, sid, now, *, urgent=False):
        # Expire abandoned turns, e.g. after an inventory change.
        self.waiting = {k: t for k, t in self.waiting.items() if now - t[0] <= 45}
        self.waiting[sid] = now, urgent
        first = next((s for s, (_, priority) in self.waiting.items() if priority),
                     next(iter(self.waiting)))
        if self.active or now < self.after or first != sid:
            return False
        del self.waiting[sid]
        self.active = True
        return True

    def release(self, started, now):
        self.active = False
        self.after = now + min(15, max(1, (now - started) / 2))


_selection = ContextVar("graber_recovery_read", default=None)


def recovery_paths(sid, read):
    """Only the matching background GET inherits a limited set of receivers."""
    scope = _selection.get()
    return scope[1] if read and scope and scope[0] == sid and scope[2] else None


def deferred_read(sid):
    scope = _selection.get()
    return scope[3] if scope and scope[0] == sid and scope[2] else False


def verifying(sid):
    scope = _selection.get()
    return scope[4] if scope and scope[0] == sid and scope[2] else False


@contextmanager
def background_read(sid, sources, *, deferred=False, verification=False):
    scope = [sid, sources, True, deferred, verification]
    token = _selection.set(scope)
    try:
        yield
    finally:
        scope[2] = False
        _selection.reset(token)



class VerifiedCorrection:
    """One bounded correction for a current absolute native rail request.

    Only the protocol boundary can establish whether execute was attempted.
    All timing evidence is local to this motor and is discarded on unload.
    """
    def __init__(self, intent, token, travel, dual, *, layout=False):
        self.intent, self.token, self.travel = intent, token, travel
        self.keys = {"bottom", "top"} if dual else {"bottom"}
        self.layout = layout
        self.rail, self.target = next(iter(intent.targets.items()))
        self.other = "top" if self.rail == "bottom" else "bottom"
        self.initial = self.expected = self.started = None
        self.last_stamp = self.first = self.progress = None
        self.claimed = self.armed = self.invalid = False
        if not hasattr(intent, "motion_history"):
            intent.motion_history = {}
        self.history = intent.motion_history.setdefault(self.rail, [])

    def valid(self, values):
        return (isinstance(values, dict)
                and {k for k, v in values.items() if v is not None} == self.keys
                and all(type(values[k]) is int and 0 <= values[k] <= 100 for k in self.keys))

    def prepare(self, measured):
        if (not self.valid(measured) or self.layout and measured.get(self.other) != 0
                or abs(measured[self.rail] - self.target) <= 1):
            self.invalid = True
            return
        self.initial = self.expected = {k: measured[k] for k in self.keys}
        self.distance = abs(self.target - measured[self.rail])
        self.direction = 1 if self.target > measured[self.rail] else -1

    def execute(self):
        self.started = self.intent.clock()

    def estimate(self):
        # Upper envelope of measured time to confirmation, adjusted for stroke.
        # Retain configured travel as cold start and a floor for unknown starts.
        rows = [row for row in self.history if row[0] == self.direction]
        nominal = self.travel * self.distance / 100
        duration = max([nominal] + [elapsed * min(1, self.distance / distance)
                                    for _, distance, elapsed, _, _ in rows])
        settle = max([self.travel / 4] + [quiet for *_, quiet in rows])
        onset = max([0] + [delay for _, _, _, delay, _ in rows])
        return max(duration, onset, self.travel), min(self.travel, settle)

    def arm(self, error=None):
        if (self.invalid or self.initial is None or self.claimed or self.armed
                or not self.intent.current(self.token)):
            return False
        if self.started is None:
            # A positive protocol marker is required. Never infer from error text.
            if not self.unchanged(getattr(error, "unexecuted_target", None)):
                return False
            self.claimed = True
        else:
            self.due = max(getattr(self, "due", 0), self.started + self.estimate()[0])
        self.armed = True
        self.intent.block(self.token)
        self.intent.correction = self
        return self.claimed

    def expedite(self, plan):
        if (not self.invalid and not self.claimed and not plan.failures
                and self.intent.current(self.token)
                and self.intent.clock() >= self.due):
            plan.next_at = min(plan.next_at, plan.clock())

    def unchanged(self, values):
        return self.valid(values) and all(values[k] == self.expected[k] for k in self.keys)

    def observe(self, values, stamp, *, settled):
        import math
        if (self.invalid or not self.intent.current(self.token) or self.initial is None
                or type(stamp) not in (int, float) or not math.isfinite(stamp)
                or stamp > self.intent.clock() or (self.last_stamp is not None and stamp <= self.last_stamp)):
            return
        if self.started is None or self.claimed:
            if not self.unchanged(values) and (not self.valid(values) or settled or not self.claimed):
                self.intent.cancel()
            return
        if stamp <= self.started:
            return
        self.last_stamp = stamp
        if not self.valid(values):
            self.intent.cancel()
            return
        value = values[self.rail]
        remaining = (self.target - value) * self.direction
        delta = (value - self.expected[self.rail]) * self.direction
        if abs(remaining) <= 1:
            self.invalid = True
            if settled:
                elapsed = stamp - self.started
                if elapsed <= self.travel * 2:
                    # A single endpoint gives duration only, not startup lag.
                    delay = self.progress - self.started if self.progress else 0
                    quiet = stamp - self.changed_at if self.progress else 0
                    self.history.append((self.direction, self.distance, elapsed, delay, quiet))
                    del self.history[:-16]
            if self.armed:
                self.intent.cancel()
            return
        if (delta < 0 or remaining < 0 or values.get(self.other) != self.initial.get(self.other)):
            self.invalid = True
            if self.armed:
                self.intent.cancel()
            return
        if delta:
            self.expected = {k: values[k] for k in self.keys}
            self.progress = self.progress or stamp
            self.changed_at = stamp
            self.first = None
            # Allow the entire remaining stroke after the latest observed change.
            self.due = max(self.started + self.estimate()[0],
                           stamp + max(self.estimate()[1], self.travel * remaining / 100))
            return
        if not self.armed or not settled or stamp < self.due:
            return
        if self.first is None:
            self.first = stamp
            self.due = stamp + self.estimate()[1]
            return
        self.claimed = True
        return self.token, dict(self.intent.targets)

    def guard(self, callback):
        callback.correction = self
        return callback

