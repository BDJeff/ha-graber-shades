"""Observation-only receiver health. No I/O, control, or routing decisions."""
from collections import defaultdict, deque
from math import isfinite, sqrt
from statistics import median


def bounds(wins, total):
    """Wilson score interval, with small samples deliberately inconclusive."""
    if not total:
        return 0., 1.
    z = 1.96
    rate = wins / total
    scale = 1 + z*z / total
    mid = (rate + z*z/(2*total)) / scale
    margin = z * sqrt((rate*(1-rate)+z*z/(4*total))/total) / scale
    return mid - margin, mid + margin


class ProxyHealthManager:
    """Classify scan and read paths independently using rolling observations.

    No raw addresses leave the observer through diagnostics. No calls to a
    transport, HA services, or the route planner. Missing evidence stays unknown.
    """

    def __init__(self, window, cadence):
        if not 0 < cadence or not 0 < window:
            raise ValueError("Positive observation intervals required")
        self.window, self.cadence = window, cadence
        self.events = defaultdict(lambda: deque(maxlen=512))
        self.last_seen = {}
        self.gaps = defaultdict(lambda: deque(maxlen=48))
        self.silent_since = {}
        self.last_check = {}
        self.silence_checks = defaultdict(int)
        self.scans = {}
        self.busy = set()
        self._cursor = {}
        self.command_success = {}
        self._degraded = set()
        self.report = {}
        self.started = None

    def attempt(self, source, motor, at, ok):
        """Only completed attempts. Never count queued work or deferrals."""
        if not source or motor is None or type(ok) is not bool or not isfinite(at):
            return
        events = self.events[source]
        if events and at < events[-1][0]:
            raise ValueError("Out-of-order evidence")
        if events and at-events[-1][0] > self.window:
            events.clear()
            self._degraded.discard(source)
        if ok:
            self._degraded.discard(source)
        events.append((at, motor, ok))

    def ingest(self, history):
        # Snapshot the router's bounded evidence without touching its timers.
        batch = []
        self.command_success = {}
        for key, rows in history.items():
            motor, source = key
            cutoff = self._cursor.get(key, -1)
            for row in rows:
                if not row["read"] and row["ok"]:
                    self.command_success[source] = max(row["at"], self.command_success.get(source, 0))
                if row["at"] > cutoff and row["read"] and not row.get("path_only"):
                    batch.append((row["at"], source, motor, row["ok"]))
            if rows:
                self._cursor[key] = rows[-1]["at"]
        for at, source, motor, ok in sorted(batch):
            self.attempt(source, motor, at, ok)
        self._cursor = {k:v for k,v in self._cursor.items() if k in history}

    def scanner(self, source, now, scanning, last_seen=None, busy=False):
        if busy:
            self.busy.add(source)
        else:
            self.busy.discard(source)
        if last_seen is not None and isfinite(last_seen) and 0 < last_seen <= now:
            previous = self.last_seen.get(source)
            if previous is None or last_seen > previous:
                if previous and last_seen-previous <= self.window:
                    self.gaps[source].append(last_seen-previous)
                self.last_seen[source] = last_seen
        if now-self.last_check.get(source,now) > self.cadence:
            self.silent_since.pop(source, None)
            self.silence_checks.pop(source, None)
        self.last_check[source] = now
        self.scans[source] = scanning
        if scanning is False and not busy:
            self.silent_since.setdefault(source, now)
            self.silence_checks[source] += 1
        else:
            self.silent_since.pop(source, None)
            self.silence_checks.pop(source, None)

    def evaluate(self, now):
        cutoff = now-self.window
        wins = defaultdict(set)
        for src, events in list(self.events.items()):
            # Preserve continuous failure runs across rolling windows. Stale
            # paths become unknown and cannot be cleared by another receiver.
            if not events or events[-1][0] < cutoff:
                del self.events[src]
                self._degraded.discard(src)
                continue
            for at, motor, ok in events:
                if ok and at >= cutoff:
                    wins[motor].add(src)
        for src in list(self.last_check):
            if self.last_check[src] < cutoff:
                for table in (self.last_check,self.scans,self.last_seen,self.gaps,self.silent_since,self.silence_checks):
                    table.pop(src,None)
                self.busy.discard(src)
        live = {s for s,t in self.last_check.items()
                if now-t <= self.cadence and self.scans[s] is True}
        report = {}
        for src in self.events.keys() | self.scans.keys():
            events = self.events.get(src, ())
            failures = []
            for row in reversed(events):
                if row[2] or row[0] < cutoff:
                    break
                failures.append(row)
            motors = {m for _,m,_ in failures if wins.get(m,set())-{src}}
            supported = [t for t,m,_ in failures if m in motors]
            first = min(supported, default=now)
            duration = max(supported, default=now)-first
            peers = [ok for peer,rows in self.events.items() if peer != src
                     for t,m,ok in rows if t >= cutoff and m in motors]
            # Each motor contributes at most one failure per sampling period.
            trials = len({(m,int((t-first)/self.cadence))
                          for t,m,_ in failures if m in motors})
            weaker = bounds(0,trials)[1] < bounds(sum(peers),len(peers))[0]
            sustained = len(motors)>=2 and duration>=self.cadence and weaker
            if sustained:
                self._degraded.add(src)
            if src in self._degraded:
                reads = "degraded"
            elif failures:
                reads = "inconclusive"
            elif events:
                reads = "successful"
            else:
                reads = "unknown"
            gap = median(self.gaps[src]) if self.gaps.get(src) else self.cadence
            silence = max(self.cadence, 2*gap) if self.gaps.get(src) else self.cadence
            recent = now-self.last_check.get(src,float("-inf")) <= self.cadence
            scan = "running" if src in live else "unknown"
            if recent and self.scans.get(src) is False:
                scan = "paused"
                if (src in self.silent_since and live and src not in self.busy
                        and self.silence_checks[src] >= 2
                        and now-self.last_seen.get(src,self.silent_since[src]) >= silence):
                    scan = "silent"
            # This is a recommendation for review, never an executable action.
            review = ("busy" if src in self.busy else
                      "inspect_scanner" if scan == "silent" else
                      "inspect_connections" if reads == "degraded" else "none")
            report[src] = dict(scan=scan, reads=reads, failures=len(failures), review=review,
                               peer_confirmed_motors=len(motors), trial_windows=trials,
                               failure_span_seconds=round(duration,1),
                               busy=src in self.busy, mode="observe", current_degradation=sustained)
        self.report=report
        if self.started is None:
            self.started = now
        return report

    def preview(self, now):
        """Hypothetical only. Ownership and hardware availability remain unchecked."""
        from .proxy_recovery import choose
        candidate = choose(self, {}, now, self.started, self.report)
        for src, row in self.report.items():
            row["would_consider_restart"] = src == candidate
        return candidate

    def diagnostics(self):
        return [dict(values) for values in self.report.values()]
