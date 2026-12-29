"""Bounded diagnostics. Never supply guesses to position, safety or routing code."""
from collections import deque
import time


def broadcast_positions(raw, dual):
    """Read one current manufacturer block. Ignore merged scan cache values."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    candidates = set()
    while raw and raw[0]:
        size = raw[0]
        if size >= len(raw):
            return None
        field, raw = raw[1:size+1], raw[size+1:]
        if len(field) != 11 or field[:3] != b"\xff\x00\x00":
            continue
        bottom, upper = field[5:7]
        if not 0 <= bottom <= 100:
            continue
        if dual and bottom <= upper <= 100:
            candidates.add((bottom, 100-upper))
        elif not dual and upper == 0:
            candidates.add((bottom, None))
    if len(candidates) != 1:
        return None
    bottom, top = candidates.pop()
    return {"bottom": bottom, **({"top": top} if dual else {})}


class MotionObserver:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.batches = deque(maxlen=16)
        self.active = {}
        self.seq = 0

    def request(self, plans):
        self.seq += 1
        batch = dict(number=self.seq, requested=time.time(), start=self.clock(), rows=[])
        if len(self.batches) == self.batches.maxlen:
            expired = self.batches[0]
            self.active = {s:b for s,b in self.active.items() if b is not expired}
        self.batches.append(batch)
        for sid in plans:
            self.cancel(sid)
            self.active[sid] = batch

    def cancel(self, sid):
        batch = self.active.pop(sid, None)
        if batch:
            for row in batch["rows"]:
                if row["shade"] == sid and "verified" not in row:
                    row["superseded"] = True

    def begin(self, sid, rail, target, initial, travel, recovery=False):
        if recovery:
            self.cancel(sid)
            return None
        batch = self.active.get(sid)
        if not batch:
            return None
        now = self.clock()
        origin = (initial or {}).get(rail)
        for prev in batch["rows"]:
            if prev["shade"] == sid and prev["rail"] == rail and "verified" not in prev:
                prev["superseded"] = True
        row = dict(shade=sid, rail=rail, target=target, origin=origin,
                   start=batch["start"], sent=now, expires=now+3*travel)
        batch["rows"].append(row)
        return row

    def ack(self, row, source, delay):
        if not row or row.get("superseded"):
            return
        if delay <= 0:
            row["noop"] = True
            return
        now = self.clock()
        # Count the verification horizon from delivery, including one final
        # travel interval for a read already underway when the alert fired.
        row["expires"] = now + (row["expires"] - row["sent"]) * 4 / 3
        row.update(ack=now-row["start"], receiver=source)

    def sample(self, sid, positions, stamp, *, passive):
        batch = self.active.get(sid)
        if not batch:
            return
        for row in batch["rows"]:
            if (row.get("superseded") or row["shade"] != sid or row.get("noop") or "verified" in row
                    or not row["sent"] < stamp <= min(row["expires"], self.clock())
                    or stamp <= row.get("latest", row["sent"])):
                continue
            value = positions.get(row["rail"])
            if type(value) is not int or not 0 <= value <= 100:
                continue
            target, origin = row["target"], row["origin"]
            elapsed = stamp - row["start"]
            if passive:
                if origin is None or origin == target or not min(origin,target) <= value <= max(origin,target):
                    continue
                row["latest"] = stamp
                if value != origin:
                    row.setdefault("observed", elapsed)
                    row.setdefault("first_value", value)
                    if value == target:
                        row.setdefault("advertised_target", elapsed)
            elif "ack" in row:
                if origin is not None and (value-origin)*(target-origin)>0:
                    row.setdefault("read_change", elapsed)
                if value == target:
                    row["verified"] = elapsed

    def confirmed_broadcast(self, sid, rail, target):
        batch = self.active.get(sid)
        if not batch:
            return
        for row in reversed(batch["rows"]):
            if (row["shade"] == sid and row["rail"] == rail and row["target"] == target
                    and "ack" in row and not row.get("superseded") and "verified" not in row):
                row["verified"] = self.clock() - row["start"]
                row["verification_method"] = "broadcast"
                return

    def report(self):
        result = []
        for batch in self.batches:
            rows = []
            for row in batch["rows"]:
                if "ack" not in row:
                    continue
                item = {k:round(v,3) if isinstance(v,float) else v for k,v in row.items()
                        if k not in ("start","sent","expires","latest")}
                item["response"] = item.get("observed", item["ack"])
                item["basis"] = "broadcast" if "observed" in item else "acknowledgment"
                rows.append(item)
            if not rows:
                continue
            observed = [r["observed"] for r in rows if "observed" in r]
            result.append(dict(number=batch["number"], requested=batch["requested"],
                               commands=rows, observed=len(observed), acknowledged=len(rows),
                               first_observed=min(observed,default=None),
                               last_observed=max(observed,default=None),
                               first_response=min(r["response"] for r in rows),
                               last_response=max(r["response"] for r in rows)))
        return result
