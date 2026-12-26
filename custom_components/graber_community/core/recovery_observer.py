"""Shadow decisions only. No transport, service, notification or controller calls."""
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Incident:
    since: float
    due: float
    failures: dict = field(default_factory=dict)
    attempts: int = 0
    misses: int = 0
    restart_at: float = 0
    retry_at: float = 0
    notified: bool = False
    proof: float | None = None


class RecoveryObserver:
    """Consume completed observations. Project actions without altering the live breaker."""
    def __init__(self, policy):
        self.policy = policy
        self.window = policy.window
        self.checks = {}
        self.incidents = {}
        self.wins = deque(maxlen=2048)
        self.timeline = deque(maxlen=512)
        self.next_global = 0
        self.results = {}

    @property
    def step(self):
        return self.policy.signal_interval

    def record(self, src, motor, event):
        now = event["at"]
        if event["read"] and event["ok"]:
            self.wins.append((now,src,motor))
        if not self.policy.breaker.isolated(src):
            old = self.incidents.pop(src,None)
            if old:
                status = "verified" if (old.proof is not None and event["read"]
                    and event["ok"] and now-old.proof >= min(self.step,60)
                    and now-old.proof <= self.window+min(self.step,60)) else "ended"
                self.timeline.append((now,src,status,old.attempts))
            return
        since = self.policy.breaker.incidents[src]["since"]
        item = self.incidents.get(src)
        if item is None or item.since != since:
            self.incidents[src] = Incident(since,since+self.step)
            self.timeline.append((since,src,"isolated",0))
            if now <= since:
                return
            item = self.incidents[src]
        if not event["read"]:
            if event["ok"]:
                item.failures.clear()
                item.due = max(item.due,now+self.step)
            return
        start = now - (event.get("elapsed") or 0)
        if start < item.restart_at:
            return
        if event["ok"]:
            item.failures.clear()
            item.misses = 0
            if item.proof is not None and now-item.proof < min(self.step,60):
                return
            item.proof = now
            item.due = now+min(self.step,60)
            self.timeline.append((now,src,"first_proof",item.attempts))
            return
        prior = item.proof
        item.proof = None
        if start < item.due:
            if prior is not None:
                item.due = now+self.step
            return
        item.misses += 1
        item.failures[motor] = now
        item.due = now + min(self.window,self.step*2**min(item.misses,10))
        self.timeline.append((now,src,"failed_check",item.attempts))

    def _matched(self,src,item,now,healthy):
        # Retain sparse checks across the short ranking window. Require a
        # timely independent read for each failure and one still-live peer.
        item.failures = {m:t for m,t in item.failures.items() if 0 <= now-t <= 4*self.window}
        matched = {}
        for t,peer,m in reversed(self.wins):
            if (peer != src and m in item.failures and t <= now and t >= item.restart_at
                    and not self.policy.breaker.isolated(peer)
                    and abs(item.failures[m]-t) <= self.window):
                matched[m] = matched.get(m,False) or (peer in healthy and now-t <= self.window)
        return matched

    def tick(self, now, *, idle, available, healthy, signals=None):
        """Healthy = fresh scanning peers. Available = free, uniquely bound controls."""
        self.results = {}
        self.checks = {}
        for src,item in sorted(list(self.incidents.items()),key=lambda pair:pair[1].since):
            if not self.policy.breaker.isolated(src):
                del self.incidents[src]
                continue
            matched = self._matched(src,item,now,healthy)
            enough = len(matched)>=2 and any(matched.values()) and (
                now-max(item.failures[m] for m in matched) <= self.step)
            state = "await_proof" if item.proof is not None else "await_checks"
            if enough:
                if item.attempts and not item.notified:
                    self.timeline.append((now,src,"would_notify",item.attempts))
                    item.notified = True
                if now < max(self.next_global,item.retry_at):
                    state = "backoff"
                elif not idle or src not in available or src not in healthy:
                    state = "defer"
                else:
                    state = "would_restart"
                    item.attempts += 1
                    self.timeline.append((now,src,state,item.attempts))
                    self.next_global = now+self.step
                    item.restart_at = now
                    item.retry_at = now + self.window * 2**min(item.attempts-1,3)
                    item.failures.clear()
                    item.due = now+self.step
                    item.misses = 0
            if (idle and now >= item.due and src in healthy and not enough
                    and self.policy.breaker.due(src) and signals):
                # Only suggest reads with recent independent successful evidence.
                candidates = {}
                for stamp,other,motor in reversed(self.wins):
                    sample = signals.get((motor,src))
                    if (other != src and other in healthy and not self.policy.breaker.isolated(other)
                            and 0 <= now-stamp <= self.window and sample
                            and 0 <= now-sample[1] <= self.step):
                        candidates.setdefault(motor,(motor not in item.failures,stamp,sample[0]))
                if candidates:
                    self.checks[src] = max(candidates,key=candidates.get)
                    state = "would_check"
            self.results[src] = dict(mode="observe",stage=state,matched=len(matched),
                projected_restarts=item.attempts,notification_projected=item.notified,
                retry_after_seconds=max(0,round(item.retry_at-now)))
        return self.results

    def diagnostics(self):
        return {"mode":"observe","incidents":list(self.results.values()),
                "events":[{"at":t,"decision":kind,"attempt":count}
                          for t,_,kind,count in self.timeline]}
