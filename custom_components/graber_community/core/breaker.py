"""Receiver-wide read evidence. No device actions or installation identities."""
from collections import deque
from math import isfinite


def numeric(value):
    return type(value) in (int, float) and isfinite(value)


class CircuitBreaker:
    """Keep incident state separate from the short-lived route ranking window."""

    def __init__(self, policy):
        self.policy = policy
        self.incidents = {}
        self.samples = deque(maxlen=2048)
        self.checks = {}
        self.transitions = deque(maxlen=512)
        # Pre-write connection failures can warn and reduce load. They never
        # count as failed verification reads, isolation proofs or reboot votes.
        self.setup_failures = deque(maxlen=512)

    def request_check(self, source, now):
        if not self.isolated(source):
            if source not in self.checks and len(self.checks) >= self.policy.max_paths:
                self.checks.pop(min(self.checks, key=self.checks.get))
            self.checks.setdefault(source, now + self.policy.signal_interval)

    def verification_due(self, source):
        if self.isolated(source):
            return self.due(source)
        due = self.checks.get(source)
        if due is None or source in self.policy.checking:
            return False
        if self.state(source) == "normal" and self.policy.clock()-due > self.policy.window:
            self.checks.pop(source, None)
            return False
        return self.policy.clock() >= due

    def setup_miss(self, source, motor, now):
        if self.isolated(source):
            return
        self.setup_failures.append((now, source, motor))
        floor = max(now - self.policy.window, getattr(self, "boundary", {}).get(source, float("-inf")))
        motors = {sid for at, src, sid in self.setup_failures if src == source and floor < at <= now}
        if self.state(source) == "degraded":
            getattr(self, "proofs", {}).pop(source, None)
        elif len(motors) >= 2:
            self._change(source, "degraded", now)

    def state(self, source):
        return self.incidents.get(source, {}).get("state", "normal")

    def isolated(self, source):
        return self.state(source) in ("quarantined", "testing")

    def due(self, source):
        return (self.isolated(source) and source not in self.policy.checking
                and self.policy.clock() >= self.incidents[source]["due"])

    def _change(self, source, state, now, misses=0, first=None):
        old = self.state(source)
        if old != state:
            self.transitions.append((now, source, old, state))
        if state == "degraded":
            self.request_check(source, now)
        else:
            self.checks.pop(source, None)
        if state == "normal":
            self.incidents.pop(source, None)
            return
        interval = self.policy.signal_interval
        if state == "testing":
            delay = min(interval, 60)
        else:
            delay = min(self.policy.window, interval * 2**min(misses, 10))
        if source not in self.incidents and len(self.incidents) >= self.policy.max_paths:
            oldest = min(self.incidents,key=lambda s: self.incidents[s]["since"])
            self.incidents.pop(oldest)
        self.incidents[source] = dict(state=state, misses=misses, due=now+delay,
                                      since=now if first is None else first)

    def observe(self, source, motor, event):
        now, ok = event["at"], event["ok"]
        state = self.state(source)
        if self.isolated(source):
            # No queued movement or late concurrent write can restore traffic.
            if not event["read"]:
                return
            item = self.incidents[source]
            if not ok:
                self._change(source, "quarantined", now, min(item["misses"]+1,10), item["since"])
            elif state == "quarantined":
                self._change(source, "testing", now, item["misses"], item["since"])
            elif now - item["due"] > self.policy.window:
                # A very old single proof cannot complete today's recovery.
                self._change(source, "testing", now, item["misses"], item["since"])
            elif now >= item["due"]:
                self._change(source, "normal", now)
                self.samples.append((now, source, motor, True))
            return
        if ok and event["read"] and not event.get("slow_check"):
            self.checks.pop(source, None)
        if event.get("path_only"):
            return
        if not ok and not event["read"]:
            return
        # Preserve a longer, bounded history of completed attempts. No advertisements,
        # slot contention, time since last contact or abandoned work count as misses.
        cutoff = now - 4*self.policy.window
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        self.samples.append((now, source, motor, ok))
        if ok:
            if state == "degraded":
                self._change(source, "normal", now)
            return
        interval = self.policy.signal_interval
        failed = []
        peers = {}
        run = True
        for at, src, sid, won in reversed(self.samples):
            if src != source and won:
                peers.setdefault(sid, []).append(at)
            elif src == source and won:
                run = False
            elif src == source and run:
                failed.append((at, sid))
        matched = [(t,m) for t,m in failed if any(
            abs(t-w) <= self.policy.window for w in peers.get(m, ()))]
        if len({m for _,m in matched}) < 2:
            return
        first = matched[-1][0]
        span = matched[0][0]-first
        trials = {(m, int((t-first)/interval)) for t,m in matched}
        # Require two ranking windows without any successful operation.
        # Require current independent service outside the isolated cohort.
        motors = {m for _,m in matched}
        recent_peer = any(won and src != source and not self.isolated(src)
                          and now-at <= self.policy.window and sid in motors
                          for at,src,sid,won in reversed(self.samples))
        from .proxy_health import bounds
        peers = [won for at,src,sid,won in self.samples
                 if src != source and sid in motors and at >= first]
        separated = bounds(0,len(trials))[1] < bounds(sum(peers),len(peers))[0]
        if separated and span >= max(2*self.policy.window, 2*interval) and recent_peer:
            self._change(source, "quarantined", now)
        elif state == "normal" and span >= interval:
            self._change(source, "degraded", now)

    def export(self, wall):
        now = self.policy.clock()
        return dict(incidents={s:dict(v, since=wall+(v["since"]-now), due=wall+(v["due"]-now))
                               for s,v in self.incidents.items()},
                    samples=[[wall+(t-now),s,m,ok] for t,s,m,ok in self.samples
                             if 0 <= now-t <= 4*self.policy.window])

    def restore(self, saved, wall, motors):
        if not isinstance(saved, dict):
            return
        now = self.policy.clock()
        incidents = saved.get("incidents")
        if isinstance(incidents, dict):
            for src, item in list(incidents.items())[:self.policy.max_paths]:
                if not isinstance(src,str) or not src or not isinstance(item,dict):
                    continue
                if (item.get("state") not in ("quarantined","testing","degraded")
                        or type(item.get("misses")) is not int or not 0 <= item["misses"] <= 10
                        or not numeric(item.get("since")) or not numeric(item.get("due"))
                        or item["since"] > wall or item["due"] > wall+4*self.policy.window):
                    continue
                self.incidents[src] = dict(state=item["state"],misses=item["misses"],
                                           since=now+(item["since"]-wall), due=now+(item["due"]-wall))
        for src, item in self.incidents.items():
            if item["state"] == "degraded":
                self.checks[src] = item["due"]
        samples = saved.get("samples")
        if isinstance(samples, list):
            for row in samples[-self.samples.maxlen:]:
                if not isinstance(row,list) or len(row)!=4:
                    continue
                t,s,m,ok = row
                if (numeric(t) and 0 <= wall-t <= 4*self.policy.window and isinstance(s,str)
                        and isinstance(m,str) and m in motors and type(ok) is bool):
                    self.samples.append((now+(t-wall),s,m,ok))
