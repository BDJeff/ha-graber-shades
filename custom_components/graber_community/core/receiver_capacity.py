"""Bounded, receiver-neutral capacity learning; never sends or retries commands."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager
from statistics import median
from time import monotonic

from .receiver_policy import ReceiverDeferred


class CapacityLease:
    def __init__(self, gate):
        self.started = gate.clock()
        self.forecast = None
        self.epoch = gate.epoch
        self.peak = gate.active + 1
        self.outcome = None
        self.queue_pressure = False

    def observe(self, success):
        self.outcome = bool(success)


class AdaptiveSlots:
    """Respect discovered limits, learn overlap failures, and prioritize movement.

    One overlapping safe failure reduces the current cohort's limit by one.
    At least twice the advertised capacity in successful saturated operations
    with queued demand permits one extra slot. Serial successes do not prove
    higher concurrency. Cancelled/uncertain work is not failure evidence.
    Limits never exceed discovered hardware capacity and never cancel a holder.
    """
    def __init__(self, capacity=1, *, clock=monotonic):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('Receiver capacity must be a positive integer')
        self.ceiling = 0
        self.restricted = False
        self.advertised = self.learned = capacity
        self.clock = clock
        self.condition = asyncio.Condition()
        self.active = self.waiting_moves = self.waiting_reads = 0
        self.epoch = self.success_streak = 0
        self.leases = set()
        self.waiters = {}
        self.forecasts = {}
        self.durations = deque(maxlen=24)
        self.adjusted = None
        self.warning = False
        self.loads = deque(maxlen=96)
        self.proven = deque(maxlen=2*capacity)

    def set_health(self, state):
        """A warning costs one slot, not all spare capacity. Isolation stays strict."""
        self.restricted = state not in ("normal", "degraded")
        if state == "degraded" and not self.warning and self.learned == self.advertised > 1:
            self._adjust(-1)
        self.warning = state != "normal"

    def premiums(self, horizon):
        """Extra expected lane time from observed overlap, shrunk toward solo."""
        now = self.clock()
        rows = [(n, ok, sec) for at, n, ok, sec in self.loads if 0 <= now-at <= horizon]
        solo = [sec for n, ok, sec in rows if n == 1 and ok]
        base = median(solo) if solo else 0.
        result = [0.]
        for level in range(2, self.capacity+1):
            costs = [max(0., sec-base) if ok else sec for n, ok, sec in rows if n == level]
            result.append(max(result[-1], sum(costs)/(1+len(costs))))
        return tuple(result)

    def snapshot(self):
        if self.adjusted is not None and self.learned < self.advertised:
            return dict(limit=self.learned, hardware=self.advertised,
                        age=max(0., self.clock()-self.adjusted))

    def resume(self, row, age, horizon):
        # Restore evidence, never owners, live overrides, queues or leases.
        if (not isinstance(row, dict) or row.get("hardware") != self.advertised
                or type(row.get("limit")) is not int or not 1 <= row["limit"] < self.advertised
                or not 0 <= age < horizon):
            return
        self.learned = row["limit"]
        self.adjusted = self.clock()-age

    def reassess(self, horizon):
        # A quiet interval alone proves nothing. Sparse traffic may test one
        # higher level after successful work at the reduced limit.
        if (self.adjusted is not None and not self.active and not self.warning and not self.restricted
                and self.capacity == self.learned and len(self.proven) >= 2 * self.learned
                and self.clock()-self.proven[-2*self.learned] <= horizon
                and self.learned < self.advertised and self.clock()-self.adjusted >= horizon):
            self._adjust(1)

    def _adjust(self, delta):
        self.proven.clear()
        self.learned += delta
        self.adjusted = self.clock()
        self.success_streak = 0
        self.epoch += 1

    @property
    def capacity(self):
        if self.restricted:
            return 1
        return min(self.learned, self.ceiling or self.advertised)

    @capacity.setter
    def capacity(self, value):
        self.learned = value

    def configure(self, capacity):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('Receiver capacity must be a positive integer')
        if capacity != self.advertised:
            # Preserve active accounting and learned reductions on rediscovery.
            self.capacity = max(1, min(self.learned, capacity))
            self.loads.clear()
            self.proven = deque(maxlen=2*capacity)
            self.advertised = capacity
            self.epoch += 1
            self.success_streak = 0

    def _remaining(self, lease, typical, now):
        age = max(0., now - lease.started)
        if lease.forecast is None:
            return max(.25, typical - age)
        service, history = lease.forecast
        # A link still busy after its forecast is a censored observation.
        # Use actual longer transactions, or the receiver's typical service
        # as a sparse-data prior. Never interrupt the holder.
        if age < service:
            return max(.25, service - age)
        tail = [duration - age for duration in history if duration > age]
        return max(.25, median(tail) if tail else min(service, typical))

    def _ahead(self, typical):
        try:
            own = asyncio.current_task()
        except RuntimeError:
            own = None
        for task, movement in self.waiters.items():
            if own is task:
                break
            if movement:
                forecast = self.forecasts.get(task)
                yield forecast[0] if forecast else typical

    def movement_lanes(self, fallback):
        """Forecast every live slot, including queued movements ahead of us."""
        now = self.clock()
        typical = median([v for at, v in self.durations if 0 <= now - at <= 1800] or [fallback])
        lanes = sorted(self._remaining(lease, typical, now) for lease in self.leases)
        # If the learned limit dropped, the earliest releases retire slots.
        lanes = lanes[-self.capacity:] + [0.] * max(0, self.capacity - len(lanes))
        for service in self._ahead(typical):
            lanes[lanes.index(min(lanes))] += service
        return tuple(sorted(lanes))

    def expected_wait(self, fallback=15., *, movement=False):
        now = self.clock()
        while self.durations and now-self.durations[0][0] > 1800:
            self.durations.popleft()
        typical = median(v for _,v in self.durations) if self.durations else fallback
        # Reconsideration runs after this task registered its waiter. Compare
        # work ahead of the request, never the request itself.
        try:
            own = self.waiters.get(asyncio.current_task())
        except RuntimeError:
            own = None  # Synchronous diagnostics outside an event loop.
        moves = self.waiting_moves - int(own is True)
        reads = self.waiting_reads - int(own is False)
        movement = movement or own is True
        work = list(self._ahead(typical)) if movement else [typical] * (moves + reads)
        backlog = len(work)
        free = max(0, self.capacity-self.active)
        if free > backlog:
            return 0.
        residuals = sorted(self._remaining(t, typical, now) for t in self.leases)
        if not residuals:
            return 0.
        # Simulate only existing holders/queued work, bounded by queue length.
        lanes = residuals[max(0,len(residuals)-self.capacity):]
        for service in work[free:]:
            i = min(range(len(lanes)), key=lanes.__getitem__)
            lanes[i] += service
        return min(lanes)

    def _finish(self, lease):
        elapsed = self.clock()-lease.started
        if lease.outcome is not None and elapsed >= 0:
            self.durations.append((self.clock(), max(.001,elapsed)))
            self.loads.append((self.clock(), lease.peak, lease.outcome, max(.001,elapsed)))
        if lease.epoch != self.epoch:
            return
        if lease.outcome is False:
            self.proven.clear()
            self.success_streak = 0
            if lease.peak > 1 and self.capacity > 1:
                self._adjust(-1)
        elif lease.outcome is True:
            if lease.peak == self.learned and not self.restricted:
                self.proven.append(self.clock())
            # Serial polling does not demonstrate that higher concurrency works
            # or is useful. A bounded upward trial requires successful saturated
            # work while another request actually waited for receiver capacity.
            if lease.peak < self.capacity or not lease.queue_pressure:
                self.success_streak = 0
                return
            self.success_streak = min(2*self.advertised,self.success_streak+1)
            if (not self.warning and not self.restricted and self.capacity == self.learned
                    and self.capacity < self.advertised and self.success_streak >= 2*self.advertised):
                self._adjust(1)

    @asynccontextmanager
    async def slot(self, movement=False, *, reconsider=None, forecast=None):
        async with self.condition:
            task = asyncio.current_task()
            self.waiters[task] = bool(movement)
            self.forecasts[task] = forecast
            if movement:
                self.waiting_moves += 1
            else:
                self.waiting_reads += 1
            if self.waiting_moves+self.waiting_reads > max(0,self.capacity-self.active):
                for holder in self.leases:
                    holder.queue_pressure = True
            try:
                while True:
                    if reconsider is not None and reconsider():
                        raise ReceiverDeferred('A better untried receiver became available while queued')
                    if self.active < self.capacity and (movement or not self.waiting_moves):
                        lease = CapacityLease(self)
                        lease.forecast = forecast
                        self.active += 1
                        lease.queue_pressure = (self.waiting_moves+self.waiting_reads-1
                                                > max(0,self.capacity-self.active))
                        self.leases.add(lease)
                        for holder in self.leases:
                            holder.peak = max(holder.peak,self.active)
                        break
                    try:
                        await asyncio.wait_for(self.condition.wait(), .5)
                    except TimeoutError:
                        pass  # Re-evaluate other receivers, without opening a link.
            finally:
                self.waiters.pop(task, None)
                self.forecasts.pop(task, None)
                if movement:
                    self.waiting_moves -= 1
                else:
                    self.waiting_reads -= 1
                self.condition.notify_all()
        try:
            yield lease
        finally:
            async with self.condition:
                self.active -= 1
                self.leases.remove(lease)
                self._finish(lease)
                self.condition.notify_all()
