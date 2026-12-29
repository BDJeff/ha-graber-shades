"""Ordered telemetry. Only the controller can accept a command endpoint."""
from collections import Counter, deque
from statistics import median
import math
import time


class PassivePositions:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.samples = {}
        self.changes = {}
        self.checked = {}
        self.stats = Counter()
        self.recent = deque(maxlen=32)

    def update(self, sid, fields, stamp, lifetime):
        now = self.clock()
        if not (math.isfinite(stamp) and 0 <= now-stamp < lifetime):
            return False
        previous = self.samples.get(sid)
        if stamp <= self.checked.get(sid, -math.inf) or previous and stamp <= previous[0]:
            return False
        if not fields or any(type(v) is not int or not 0 <= v <= 100 for v in fields.values()) or sum(fields.values()) > 100:
            return False
        if not previous or previous[2] <= stamp:
            self.changes[sid] = deque(maxlen=8)
        if not previous or previous[2] <= stamp or fields != previous[1]:
            self.changes[sid].append((stamp, dict(fields)))
        self.samples[sid] = (stamp, dict(fields), stamp+lifetime)
        return not previous or previous[1] != fields or previous[2] <= now

    def endpoint(self, sid, after, trip, targets, dual, settled):
        """Require one complete post-ack frame. A partial stop can be passed in transit."""
        values = self.display(sid)
        if not values or set(values) != ({"bottom", "top"} if dual else {"bottom"}):
            return None
        stamp = self.samples[sid][0]
        if (stamp <= after or self.clock() - stamp >= trip.travel
                or stamp > after + 2 * trip.travel or trip.start is None
                or trip.start == trip.target or targets.get(trip.rail) != trip.target
                or any(values.get(key) != value for key, value in targets.items())):
            return None
        if trip.target not in (0, 100):
            # Require repeated unchanged reports spanning a measured update interval.
            changes = self.changes.get(sid, ())
            if not settled or len(changes) < 2:
                return None
            (a, first), (b, last) = list(changes)[-2:]
            if (a <= max(after, self.checked.get(sid, -math.inf))
                    or first[trip.rail] == trip.target or last != values
                    or stamp - b < b - a):
                return None
        return values

    def remaining_wait(self, sid, after, rail, origin, target, travel):
        """Re-evaluate while positions advance. Repeats cannot renew the wait."""
        points = self.changes.get(sid, ())
        if len(points) < 2 or origin is None or not self.display(sid):
            return 0.
        points = [(t, v[rail]) for t, v in points
                  if t > max(after, self.checked.get(sid, -math.inf)) and rail in v]
        if len(points) < 2:
            return 0.
        (a, first), (b, last) = points[-2:]
        if first is None or last is None or not (
                origin <= first < last < target or origin >= first > last > target):
            return 0.
        age = self.clock() - b
        # Use the current uninterrupted run, not a single burst of packets.
        gaps, speeds = [], []
        for (x, u), (y, v) in reversed(list(zip(points, points[1:]))):
            if (v-u) * (target-origin) <= 0:
                break
            gaps.append(y-x)
            speeds.append(abs(v-u) / (y-x))
        gap = median(gaps)
        eta = abs(target-last) / median(speeds)
        # Allow two observed intervals of jitter, within the shared travel budget.
        if age >= 3 * gap:
            return 0.
        return max(0., min(travel / 3, eta + 2 * gap) - age)

    def display(self, sid):
        sample = self.samples.get(sid)
        if not sample or sample[0] <= self.checked.get(sid, -math.inf) or self.clock() >= sample[2]:
            return None
        return dict(sample[1])

    def compare(self, sid, measured, moving):
        now = self.clock()
        check = self.samples.get(sid)
        kind = "pending" if moving else "idle"
        for rail,value in measured.items():
            if not check or now >= check[2] or rail not in check[1] or check[0] <= self.checked.get(sid,-math.inf):
                self.stats[kind+"_missing"] += 1
                continue
            reported = check[1][rail]
            self.stats[kind+("_match" if reported==value else "_different")] += 1
            self.recent.append((sid,rail,kind,reported,value,round(now-check[0],3)))
        self.checked[sid] = now

    def report(self):
        return {"counts":dict(self.stats),"recent":list(self.recent)}
