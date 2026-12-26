"""Receiver health. Counters corroborate route evidence, never manufacture motor outcomes."""
from collections import deque
from .breaker import CircuitBreaker
from .proxy_health import bounds


def counters(samples, now, horizon):
    # Timestamp, attempts, connections made, uptime, active/pending count.
    base = last = None
    for row in samples:
        if not now-horizon <= row[0] <= now:
            continue
        if last and (row[0] <= last[0] or any(row[i] < last[i] for i in (1,2,3))):
            base = None
        last = row
        if not row[4]:
            base = base or row
            end = row
    if not base or last[4] or now-end[0] > horizon/4:
        return None
    n, ok = end[1]-base[1], end[2]-base[2]
    return (ok,n) if 0 <= ok <= n and n else None


class ResilientBreaker(CircuitBreaker):
    def __init__(self,policy,telemetry):
        super().__init__(policy)
        self.telemetry = telemetry
        self.records = deque(maxlen=4096)
        self.reasons = deque(maxlen=256)
        self.proofs = {}
        self.boundary = {}

    def reset_observed(self,src,now):
        self.boundary[src] = now
        self.proofs.pop(src,None)
        self.samples = deque((r for r in self.samples if r[1]!=src),maxlen=2048)
        if self.state(src)!='normal':
            self._change(src,'quarantined',now,first=now)
            self.incidents[src]['since']=now

    def verification_due(self,src,now):
        item=self.incidents.get(src)
        if not item or item["state"]!="degraded" or src in self.policy.checking:
            return None
        first=self.proofs.get(src)
        if first is not None and first>=item["since"] and 0<=now-first<=self.policy.window:
            return max(first+min(self.policy.signal_interval,60),item.get("review_after",0))
        return item["due"]

    def _relative_loss(self,src,now):
        """Compare independent motor/cadence bins to the available fallback pool.

        Treat retries within one bin as a single opportunity. Use one standard
        error for a reversible warning only, never for isolation or reset.
        """
        step=self.policy.signal_interval
        floor=max(now-self.policy.window,self.boundary.get(src,float("-inf")))
        own,other={},{}
        for at,path,motor,won in reversed(self.records):
            if at<=floor:break
            if path!=src and self.isolated(path):continue
            bucket=own if path==src else other
            key=(motor,int(at/step))
            bucket[key]=bucket.get(key,False) or won
        shared={m for m,_ in own} & {m for m,_ in other}
        def estimate(bins):
            values=[ok for (m,_),ok in bins.items() if m in shared]
            n=len(values)+2
            p=(sum(values)+1)/n
            return p,p*(1-p)/(n+1)
        p,v=estimate(own)
        q,w=estimate(other)
        return len(shared)>=2 and q-p>(v+w)**0.5

    def _reconsider(self,src,now):
        """A later peer success can validate a miss after the original callback."""
        if self.state(src)!="normal":return
        floor=max(now-self.policy.window,self.boundary.get(src,float("-inf")))
        successes=set()
        own=[]
        for at,path,motor,won in reversed(self.records):
            if at<=floor:break
            if path==src:own.append((at,motor,won))
            elif won and not self.isolated(path):successes.add(motor)
        misses=[(t,m) for t,m,won in own if not won and m in successes]
        step=self.policy.signal_interval
        if len({m for _,m in misses})<2 or misses[0][0]-misses[-1][0]<step:return
        # Don't reopen an incident after spaced successes unless the rolling
        # comparison still shows a deficit.
        anchor=None
        for at,motor,won in reversed(own):
            if at<=misses[-1][0]:continue
            if not won:anchor=None
            elif anchor is None:anchor=at
            elif at-anchor>=min(step,60):
                if not self._relative_loss(src,now):return
                break
        self._change(src,"degraded",now)

    def observe(self,src,motor,event):
        self._record(src,motor,event)
        if not event["read"]:return
        now=event["at"]
        if not event["ok"]:
            self._reconsider(src,now)
        elif not self.isolated(src):
            peers=set()
            for at,path,sid,won in reversed(self.records):
                if at<=now-self.policy.window:break
                if sid==motor and path!=src and not won:peers.add(path)
            for path in peers:self._reconsider(path,now)

    def _record(self,src,motor,event):
        now,ok=event["at"],event["ok"]
        prior=self.state(src)
        if not event["read"]:
            if prior!="degraded":
                super().observe(src,motor,event)
            return
        self.records.append((now,src,motor,ok))
        if prior in ("quarantined","testing"):
            super().observe(src,motor,event)
            if self.state(src)=="normal":
                self.boundary[src]=now
                self.proofs.pop(src,None)
            return
        step=self.policy.signal_interval
        if ok and prior=="degraded":
            if self.proofs.get(src,0)<self.incidents[src]["since"]:
                self.proofs.pop(src,None)
            first=self.proofs.setdefault(src,now)
            if now-first>self.policy.window:
                self.proofs[src]=now
                return
            if now-first<min(step,60):
                self.samples.append((now,src,motor,True))
                return
            if self._relative_loss(src,now):
                # Keep probing at a bounded cadence while still underperforming.
                # After two proofs use the existing sampling interval for review.
                self.incidents[src]["review_after"]=now+step
                self.proofs[src]=now
                self.samples.append((now,src,motor,True))
                return
            self.boundary[src]=now
            self.proofs.pop(src,None)
        if not ok:
            self.proofs.pop(src,None)
            self.incidents.get(src,{}).pop("review_after",None)
        super().observe(src,motor,event)
        if not ok and prior=="degraded" and self.state(src)=="degraded":
            item=self.incidents[src]
            item["misses"]=min(10,item["misses"]+1)
            item["due"]=now+min(self.policy.window,step*2**item["misses"])
        if ok or self.isolated(src):
            return
        horizon=4*self.policy.window
        floor=max(now-horizon,self.boundary.get(src,now-horizon))
        history=[r for r in self.records if floor<r[0]<=now]
        own=[r for r in history if r[1]==src]
        # A pair of independent successes closes the prior incident window.
        anchor=None
        for at,_,_,win in own:
            if not win:
                anchor=None
            elif anchor is None:
                anchor=at
            elif at-anchor>=min(60,step):
                floor=at
        own=[r for r in own if r[0]>floor]
        peers=[r for r in history if r[1]!=src and not self.isolated(r[1]) and r[0]>floor]
        failures=[(at,m) for at,_,m,win in own if not win and any(
            good and other==m and abs(t-at)<=self.policy.window for t,_,other,good in peers)]
        motors={m for _,m in failures}
        if len(motors)<2 or failures[-1][0]-failures[0][0]<step:
            return
        if self.state(src)=="normal":
            self._change(src,"degraded",now)
        others=[r for r in peers if r[2] in motors]
        if not any(win and now-at<=self.policy.window for at,_,_,win in others):
            return
        # Collapse correlated attempts by motor and cadence. A mixed bin counts as a win.
        def interval(rows):
            bins={}
            for at,_,m,good in rows:
                key=(m,int((at-floor)/step))
                bins[key]=bins.get(key,False) or good
            return bounds(sum(bins.values()),len(bins))
        low=interval(others)[0]
        native=counters(self.telemetry.get(src,()),now,horizon)
        weak=native and bounds(*native)[1]<low
        span=failures[-1][0]-failures[0][0]
        if span>=max(2*step,self.policy.window*(1 if weak else 2)) and (
                interval(own)[1]<low or (weak and sum(r[3] for r in own)<low*len(own))):
            self._change(src,"quarantined",now)
            self.reasons.append((now,src,len(motors),native,low))
