"""Observe native paired reads only. No control, routing or retry interface."""
import logging
import math
from collections import deque

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


class ReadShadow:
    def __init__(self):
        self.samples = deque(maxlen=512)

    def restore(self, rows, wall):
        if not isinstance(rows, list):
            return
        for row in rows[-self.samples.maxlen:]:
            if not isinstance(row, (list, tuple)) or len(row) != 4:
                continue
            at, first, seconds, failed = row
            if (type(at) in (float, int) and wall - 86400 <= at <= wall
                    and first in ("top", "bottom") and type(failed) is bool
                    and type(seconds) in (float, int) and 0 < seconds < 86400):
                self.samples.append((at, first, seconds, failed))

    def snapshot(self, wall):
        return [row for row in self.samples if 0 <= wall - row[0] <= 86400]

    def predict(self, first, seconds, wall):
        good, failed = [], []
        for _, rail, duration, bad in self.snapshot(wall):
            if first == rail:
                (failed if bad else good).append(duration)
        # Abstain on sparse data or overlapping outcomes. No fixed time cutoff.
        if len(good) < 20 or not failed or max(good) >= min(failed):
            return None
        return seconds > (max(good) + min(failed)) / 2

    def record(self, at, first, duration, failed, forecast, motor, receiver):
        if not math.isfinite(duration) or duration <= 0:
            return
        self.samples.append((at, first, duration, failed))
        LOG.info("read_shadow motor=%s via=%s first=%s seconds=%.3f forecast=%s second_failed=%s",
                 motor, receiver, first, duration, forecast, failed)
