"""Measurement-only timing. Estimates schedule reads and never authorize writes."""
from math import isfinite
from statistics import median


def number(x):
    return type(x) in (int, float) and isfinite(x)


class TravelHistory:
    """Bounded per-motor samples. Store neither credentials nor pending work."""
    def __init__(self):
        self.rows = {}
        self.changed = lambda: None

    def restore(self, data, allowed, now):
        self.rows.clear()
        if not isinstance(data, dict):
            return
        for sid in allowed:
            rows = data.get(sid)
            if not isinstance(rows, list):
                continue
            for row in rows[-32:]:
                if not isinstance(row, dict):
                    continue
                keys = ("at", "rail", "target", "start", "elapsed", "estimate")
                if set(row) != set(keys):
                    continue
                at, rail, end, start, elapsed, estimate = (row[k] for k in keys)
                if (rail not in ("top", "bottom") or not number(at) or not 0 < at <= now
                        or type(end) is not int or not 0 <= end <= 100
                        or start is not None and (type(start) is not int or not 0 <= start <= 100 or start == end)
                        or not number(elapsed) or not 0 < elapsed <= 360
                        or not number(estimate) or not 0 < estimate <= elapsed):
                    continue
                self.rows.setdefault(sid, []).append(dict(row))

    def record(self, sid, row):
        rows = self.rows.setdefault(sid, [])
        rows.append(row)
        del rows[:-32]
        self.changed()

    def predict(self, sid, rail, start, end, travel):
        times = []
        for r in self.rows.get(sid, ()):
            if r["rail"] != rail:
                continue
            origin, target = r["start"], r["target"]
            if start is None or origin is None:
                # Unknown starts can inform only matching endpoint requests.
                if target == end and end in (0, 100) and start is None:
                    times.append(r["estimate"])
            elif (target - origin) * (end - start) > 0:
                times.append(r["estimate"] * (end - start) / (target - origin))
        if times:
            return min(travel, max(2., median(times[-8:])))
        return None


class Trip:
    """One acknowledged movement. The first target read bounds arrival from above."""
    def __init__(self, history, sid, rail, target, start, now, travel, generation, token):
        self.history, self.sid, self.rail = history, sid, rail
        self.start, self.target, self.at = start, target, now
        self.generation, self.token = generation, token
        self.travel = travel
        self.last = (start, now) if start is not None else None
        self.projected = None
        self.blocked = False
        delay = history.predict(sid, rail, start, target, travel)
        self.due = now + delay if delay is not None else None
        self.checks = 0

    def sample(self, positions, stamp, exact):
        if self.blocked or stamp <= self.at or (self.last and stamp <= self.last[1]):
            return
        value = positions[self.rail]
        elapsed = stamp - self.at
        if elapsed > 3 * self.travel:
            self.blocked = True
            return
        if self.last:
            old, when = self.last
            if abs(self.target-value) > abs(self.target-old) or (
                    (self.target-old) * (self.target-value) < 0):
                self.blocked = True
                self.due = None
                return
            if exact:
                # Don't infer motor speed from the delayed final read itself.
                duration = elapsed
                if self.projected is not None:
                    duration = min(elapsed, max(when-self.at, self.projected-self.at))
                if old != value and duration > 0:
                    self.history.record(self.sid, dict(at=stamp, rail=self.rail,
                        target=self.target, start=self.start, elapsed=elapsed, estimate=duration))
            elif value != old and value != self.target:
                remaining = abs(self.target-value) * (stamp-when) / abs(value-old)
                self.projected = stamp + remaining
                self.due = stamp + max(2., remaining)
        self.last = value, stamp
