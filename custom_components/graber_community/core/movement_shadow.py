"""Counterfactual decisions only. No transport, writes or scheduler."""
from dataclasses import dataclass
from collections import deque, defaultdict

def valid(pair):
    return (isinstance(pair, tuple) and len(pair)==2
            and all(type(x) is int and 0<=x<=100 for x in pair)
            and sum(pair)<=100)

@dataclass(frozen=True)
class Observation:
    positions: tuple
    stamp: float
    clean: bool
    inferred: bool=False
    def usable(self, now, reuse):
        return (self.clean and not self.inferred and valid(self.positions)
                and 0 < self.stamp <= now and (reuse == -1 or now-self.stamp <= reuse))

@dataclass(frozen=True)
class Proposal:
    check: str
    companion: str
    support: int=0

class MovementShadow:
    """Evidence stays local to one motor, direction and full/partial case."""
    def __init__(self):
        self.history=defaultdict(lambda:deque(maxlen=32))

    @staticmethod
    def key(motor,pair,rail,target):
        i=('bottom','top').index(rail)
        direction='toward' if target>pair[i] else 'away'
        return motor,rail,direction,target==100,pair[1-i]>0

    def predict(self,motor,obs,rail,target,now,*,reuse,independent=True,
                uncertain=False,recovery=False,always_validate=False):
        if (not independent or uncertain or recovery or always_validate or
                rail not in ('bottom','top') or type(target) is not int or not 0<=target<=100
                or not obs.usable(now,reuse)):
            return Proposal('retain_pair','unknown')
        i=('bottom','top').index(rail)
        if obs.positions[i]==target:
            return Proposal('already_matched','unknown')
        # Never suppress the overlap check, even with extensive evidence.
        if target+obs.positions[1-i]>100:
            return Proposal('retain_pair','unknown')
        key=self.key(motor,obs.positions,rail,target)
        rows=self.history.get(key,())
        # Only an independently observed, active companion is informative.
        if not key[-1] or len(rows)<3 or len(set(rows))!=1:
            return Proposal('candidate_only','unknown',len(rows))
        return Proposal('candidate_only',rows[-1],len(rows))

    def observe(self,motor,prior,rail,target,sent,after,*,isolated,acknowledged):
        if (not isolated or not acknowledged or not prior.usable(sent,-1)
                or not after.usable(after.stamp,-1) or after.stamp<=sent
                or type(target) is not int or rail not in ('bottom','top')):
            return
        i=('bottom','top').index(rail)
        if (prior.positions[i]==target or prior.positions[1-i]==0 or
                not 0<=target<=100 or target+prior.positions[1-i]>100):
            return
        key=self.key(motor,prior.positions,rail,target)
        votes=self.history[key]
        value=after.positions[1-i]
        outcome='zero' if value==0 else 'unchanged' if value==prior.positions[1-i] else None
        if after.positions[i]!=target or not outcome or votes and votes[-1]!=outcome:
            votes.clear()
            return
        votes.append(outcome)

class RuntimeShadow:
    """Read-only observer; predictions never flow into movement or safety checks."""
    def __init__(self):
        self.model=MovementShadow()
        self.pending={}
        self.events=deque(maxlen=256)

    @staticmethod
    def snapshot(c,sid):
        s=c.states.get(sid,{})
        pair=s.get('positions') or {}
        return Observation((pair.get('bottom'),pair.get('top')),s.get('verified_at') or 0,
                           bool(c.position_reusable(sid)),bool(s.get('inferred_rails') or s.get('top_endpoint_at')))

    def start(self,c,sid,rail,target,token,recovery,paired):
        self.pending.pop(sid,None)
        if c.inventory['shades'][sid]['rails']!='dual':return
        prior=self.snapshot(c,sid)
        live=getattr(c.transport,'live',None)
        reuse=(live.get('position_reuse_seconds') if live else 0) or c.position_freshness_seconds
        now=c.clock()
        p=self.model.predict(sid,prior,rail,target,now,reuse=reuse,independent=not paired,
                             recovery=recovery,always_validate=c.always_validate_position,
                             uncertain=bool(c.states.get(sid,{}).get('failed_command')))
        self.events.append((now,sid,rail,target,p))
        if p.check=='candidate_only':
            self.pending[sid]=(prior,rail,target,token,now)

    def sample(self,c,sid,generation):
        attempt=self.pending.get(sid)
        if not attempt:return
        prior,rail,target,token,sent=attempt
        state=c.states[sid]
        gate=c.alert_progress.get(sid)
        receipt=state.get('verification')
        if (not gate or gate.corrected or not receipt or receipt[3]!=token or receipt[:2]!=(rail,target)
                or c._guard(sid).generation!=generation or c.clock()>gate.deadline):
            self.pending.pop(sid,None)
            return
        if state.get('pending'):return
        after=self.snapshot(c,sid)
        if after.inferred or after.positions[rail=='top']!=target:return
        self.pending.pop(sid,None)
        self.model.observe(sid,prior,rail,target,sent,after,isolated=True,acknowledged=True)
