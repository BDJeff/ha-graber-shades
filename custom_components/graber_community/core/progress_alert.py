"""Short-lived evidence for notifications. Never authorizes movement."""
import asyncio
from statistics import median
from math import isfinite


def number(value):
    return type(value) in (float, int) and isfinite(value)


class Progress:
    def __init__(self, targets, travel, now, initial=None, *, poll=300, history=None):
        self.targets = dict(targets)
        self.travel = travel
        self.start = self.stamp = now
        self.previous = self.snapshot(initial or {})
        self.initial = self.previous
        self.corrected = False
        self.closed_bottom_at = None
        self.full_open_generation = None
        self.paired_progress = None
        self.grace_start = None
        self.poll = min(300, poll)
        self.history = history if history is not None else {}
        self.key = tuple(sorted(targets.items()))
        self.checks = 0
        self.trip = None
        self.wake = asyncio.Event()
        self.status = "waiting"
        self.due = now + travel
        self.deadline = now + 3 * travel

    def snapshot(self, positions):
        values = tuple(positions.get(key) for key in self.targets)
        if all(number(v) and 0 <= v <= 100 for v in values):
            return values

    def correction(self, now):
        self.corrected = True
        self.trip = None
        # Keep the last measurement for comparison, never its verdict.
        self.start = self.stamp = now
        self.status = "waiting"
        self.due = now + self.travel
        self.deadline = now + 3 * self.travel

    def _near_after_correction(self, gaps, stamp):
        # Require observed movement on every rail still outside tolerance.
        # A small error from an unmoved motor does not qualify.
        if not self.corrected or not self.initial:
            return False
        for first, target, gap in zip(self.initial, self.targets.values(), gaps):
            distance = abs(first - target)
            if gap > 1 and gap > min(5, distance / 10):
                return False
        if self.grace_start is None:
            self.grace_start = stamp
            self.deadline = stamp + self.poll + 2 * self.travel
        # One observation interval plus settling, then a travel window to finish
        # the final read. Neither identical values nor jitter extend it.
        until = self.grace_start + self.poll + self.travel
        if stamp >= until:
            return False
        samples = self.history.get(self.key, ())
        delay = min(self.travel, median(samples)) if samples else self.travel
        self.status = "settling"
        if self.checks:
            delay = self.travel * 2 ** min(3, self.checks)
        self.due = min(until, stamp + max(2., delay))
        self.checks += 1
        return True

    def observe(self, positions, stamp, now, *, fresh):
        if self.status == 'confirmed':
            return  # A later poll is not part of this completed command.
        values = self.snapshot(positions)
        if not fresh or not values or not number(stamp) or not self.stamp < stamp <= now:
            return
        old, elapsed = self.previous, stamp - self.stamp
        self.previous, self.stamp = values, stamp
        self.wake.set()
        gaps = [abs(v - t) for v, t in zip(values, self.targets.values())]
        remaining = max(gaps)
        if remaining <= 1:
            self.status = "confirmed"
            if self.grace_start is not None and stamp <= self.deadline:
                # Time to observe success is an upper bound on actual settling.
                samples = self.history.setdefault(self.key, [])
                samples.append(stamp - self.grace_start)
                del samples[:-8]
        elif self._near_after_correction(gaps, stamp):
            return
        elif self.grace_start is not None or values == old:
            self.status = "stalled"
        else:
            if self.status == "waiting":
                self.deadline = stamp + 2 * self.travel
            self.status = "progress"
            delta = max(abs(a - b) for a, b in zip(values, old)) if old else 0
            eta = elapsed * remaining / delta if delta else self.travel * remaining / 100
            # Bound radio demand and allow a slowly moving motor to settle.
            self.due = stamp + min(self.travel, max(2., eta))

    async def verify(self, current, clock, read, recovery, settle, sleep=asyncio.sleep):
        """Join existing recovery first. Only request new measurements."""
        skips = 0
        while current():
            task = recovery()
            if task is not None and not task.done() and task is not asyncio.current_task():
                await asyncio.shield(task)
                continue
            if self.status in ("confirmed", "stalled") or clock() >= self.deadline:
                return
            endpoint = getattr(self, "accept_endpoint", None)
            if endpoint and endpoint():
                return
            due = max(self.due, settle())
            trip = self.trip
            early = bool(trip and trip.due is not None and not trip.blocked
                         and trip.checks < 2 and trip.due < due and clock() < settle())
            if early:
                due = trip.due
            if due > clock():
                # Notice independent background confirmations and supersession promptly.
                delay = max(0., min(2., min(due, self.deadline) - clock()))
                if sleep is asyncio.sleep:
                    self.wake.clear()
                    try:
                        async with asyncio.timeout(delay):
                            await self.wake.wait()
                    except TimeoutError:
                        pass
                else:
                    await sleep(delay)
                continue
            stamp = self.stamp
            if early:
                trip.checks += 1
                trip.due = None
            await read()
            if early and self.stamp == stamp:
                # Preserve the original verification and correction deadlines.
                continue
            if self.stamp == stamp:
                # A coalesced/skipped read cannot establish a stall.
                skips += 1
                self.due = clock() + (self.travel if self.status == "settling" else
                                      min(self.travel, max(2., self.travel / 5) * 2 ** min(skips - 1, 3)))
            else:
                skips = 0
