"""One read opportunity per failed measurement episode. No timers or I/O."""


class DeferredRecovery:
    def __init__(self):
        self.reset()

    def reset(self):
        self.due = self.start = self.expires = None
        self.blocked = set()
        self.spent = False

    def arm(self, policy, rows, tried=()):
        if self.spent or self.due is not None:
            return
        delays = {}
        for row in rows:
            src = row["source"]
            if src in tried or policy.breaker.isolated(src) or src in policy.checking:
                continue
            gap = policy.outage(src)
            if gap and 0 < gap <= policy.window:
                delays[src] = gap
        if delays:
            self.start = policy.clock()
            self.expires = self.start + policy.window
            self.blocked = set(delays)
            self.due = self.start + min(delays.values())

    def select(self, sid, policy, rows, *, urgent=False):
        if self.due is None:
            return None
        now = policy.clock()
        if not self.start <= now < self.expires:
            self.consume()
            return None
        ready, delays, proven, clean = [], [], [], []
        policy._trim()
        for row in rows:
            src = row["source"]
            if policy.breaker.isolated(src) or src in policy.checking:
                continue
            if not probe_available(policy, src):
                continue
            gap = policy.outage(src)
            if gap:
                if src in self.blocked:
                    delays.append(gap)
                continue
            if not row.get("available", True) or row.get("load"):
                continue
            pair = policy.history.get((sid, src), ())
            last_good = max((events[-1]["at"] for (_, source), events in policy.history.items()
                             if source == src and events and events[-1]["ok"]), default=None)
            recovered = last_good is not None and last_good > self.start
            if src not in self.blocked and now < self.due and not recovered:
                continue
            # Ordinary extra reads should not revisit a failed pair on the
            # strength of an expired timer alone. Normal polls are independent.
            wins = any(e["ok"] for e in pair)
            if not urgent and pair and not wins and not (recovered and last_good > pair[-1]["at"]):
                continue
            if not urgent and not pair and not recovered and any(
                    source == src and events for (_, source), events in policy.history.items()):
                continue
            if wins and not policy.remaining(sid, src):
                proven.append(row)
                if pair[-1]["ok"]:
                    clean.append(row)
            ready.append(row)
        if not ready:
            if delays and now < self.due:
                self.due = min(self.due, now + min(delays))
            return None
        order = policy.order(sid, clean or proven or ready, read=True, explore=False)
        return order[0] if order else None

    def consume(self):
        self.due = None
        self.spent = True
        self.blocked.clear()

def probe_available(policy, source):
    """Only a fresh successful operation or evidence expiry ends a failed trial."""
    start = getattr(policy, "_deferred_checks", {}).get(source)
    if start is None:
        return True
    return policy.clock() - start >= policy.window or any(
        e["ok"] and e["at"] > start for (_, src), events in policy.history.items()
        if src == source for e in events
    )


def claim_probe(policy, source):
    """Coordinate extra reads only. Normal polls and commands remain independent."""
    now = policy.clock()
    policy._deferred_checks = {s: at for s, at in getattr(policy, "_deferred_checks", {}).items()
                               if now - at < policy.window}
    policy._deferred_checks[source] = now
