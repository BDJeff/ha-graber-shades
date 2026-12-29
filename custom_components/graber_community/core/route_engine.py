"""Shared motor planner. No HA, address, room or device dependencies."""
from collections import deque
from statistics import median
from time import time
import math

GATEWAY = "gateway"


def budget(policy, sid, source, alternatives=True, *, load=None):
    """Use the same load evidence for the timeout and fallback ceiling."""
    rows, wins = policy.link_samples(sid, source, load)
    original = policy.deadline(rows, wins, warmup=load is not None)
    if not alternatives:
        return original
    ceiling = max(15., max(wins)+max(2.,median(wins)/len(wins)**.5)) if wins else 15.
    return min(original, ceiling)


def verification_budget(policy, sid, source, load, candidates, *, progressing=False):
    """Bound a verification GET while other live paths remain.

    Use completed read latency, including the remote radio and both rails,
    rather than the HTTP connect time. Never cut short the last option.
    """
    now = policy.clock()

    def reads(src):
        return [e for e in policy.history.get((sid, src), ())
                if 0 <= now - e["at"] <= policy.window and e["read"]]

    rows = reads(source)
    wins = [e["elapsed"] for e in rows if e["ok"] and e.get("elapsed")
            and e.get("load", 1) == load]
    # Once the motor has demonstrated progress, avoid spending the
    # verification window on a sequence of cold routes. Require repeated
    # completed reads on this motor at this load, and a live spare.
    motor = []
    if progressing:
        motor = [e["elapsed"] for (key, src) in policy.history if key == sid
                 for e in reads(src) if e["ok"] and e.get("elapsed")
                 and e.get("load", 1) == load]
    if not wins and len(motor) < 2:
        return None
    for row in candidates:
        other = row["source"]
        age = row.get("sample_age")
        if (other == source or not row.get("available")
                or age is None or not 0 <= age <= policy.signal_interval * 2
                or row.get("rssi") is None or not -127 <= row["rssi"] < 0
                or not policy.allowed(other, False) or policy.remaining(sid, other)
                or policy.breaker.state(other) != "normal"):
            continue
        past = reads(other)
        if past and not past[-1]["ok"]:
            continue
        if len(motor) >= 2:
            if len(wins) >= 2:
                return policy.deadline([], wins, warmup=False)
            # Use the existing cold-start floor and protect slower
            # successes. A new receiver may need longer than the median.
            return max(policy.deadline([], [], warmup=True),
                       policy.deadline([], motor, warmup=False))
        if past and wins:
            # Preserve the normal warm-up floor for sparse histories.
            return policy.deadline([], wins, warmup=True)
    return None


def movement_budget(policy, sid, source, load, initial, candidates):
    """Borrow timing across loads only for a proven, reversible first attempt."""
    if initial <= 5:
        return initial
    now = policy.clock()
    history = policy.routes.get((sid, source), ())
    # Require a current success. Older successes can stabilize a sparse
    # estimate, but never reach past a miss or override a slow loaded link.
    recent = []
    for event in reversed(history):
        age = now - event["at"]
        if not 0 <= age <= min(policy.route_limit, 2 * policy.window) or not event["ok"]:
            break
        if not recent and age > policy.window:
            return initial
        seconds = event.get("connect_seconds")
        if not seconds or not event.get("connection_established"):
            break
        recent.append(seconds)
        if age > policy.window and len(recent) >= 2:
            break
    # Peer evidence can protect a slower radio even on the first lane.
    # It may fill ONE missing sample only at the same observed load, never
    # substitute healthy solo work for a risky simultaneous connection.
    if not recent:
        return initial
    peers = {}
    for (motor, radio), events in policy.history.items():
        if radio != source or motor == sid:
            continue
        for event in reversed(events):
            if not 0 <= now - event["at"] <= policy.window or event.get("load", 1) != load:
                continue
            if event["ok"] and event.get("connect_seconds") and event.get("connection_established"):
                peers[motor] = event["connect_seconds"]
            break
    if len(recent) < 2:
        if len(peers) < 2:
            return initial
        recent.append(max(peers.values()))
    same, wins = policy.link_samples(sid, source, load)
    if len(wins) >= 2 or (same and not same[-1]["ok"]):
        return initial
    # Keep the existing latency margin and bounds. Allow for serialized
    # setup at higher load and greater uncertainty with fewer observations.
    base = policy.deadline([], recent, warmup=False)
    estimate = base * math.sqrt(load) * math.sqrt(1 + 1 / len(recent))
    if wins:
        estimate = max(estimate, policy.deadline([], wins, warmup=False))
    if peers:
        estimate = max(estimate, max(peers.values()) + median(list(peers.values())))
    if estimate >= initial:
        return initial
    for row in candidates:
        other = row["source"]
        if other == source or row.get("rssi") is None or not (row.get("available") or row.get("queueable")):
            continue
        if policy.proven_movement(other, row, policy.routing_health(sid, other)):
            return estimate
    return initial


def alternate(policy, sid, source, rows):
    return any(r["source"] != source and r.get("available", True)
               and policy.allowed(r["source"],False)
               and policy.health(sid,r["source"])["successes"]
               and not policy.remaining(sid,r["source"]) for r in rows)


class Planner:
    def __init__(self, policy, clock=time):
        self.policy, self.clock = policy, clock
        self.events = deque(maxlen=512)
        self.acks = deque(maxlen=512)
        self.last = {}
        # Scheduled movements are sparse. Keep a weekly cycle while live
        # queue, signal, and outage evidence retains its short radio window.
        self.window = max(policy.window,7*86400)
        self.costs = deque(maxlen=512)

    def link(self, source, busy, elapsed):
        if elapsed and busy and elapsed>0:
            self.costs.append((source,busy,elapsed,self.clock()))

    def contention(self, source, active):
        if not active:
            return 0.
        recent = [(n,t) for s,n,t,at in self.costs if s==source and 0<=self.clock()-at<=self.policy.window]
        solo = [t for n,t in recent if n==1]
        loaded = [t for n,t in recent if n==active+1]
        if not solo or not loaded:
            return 0.
        count = min(len(solo),len(loaded))
        return max(0.,median(loaded)-median(solo))*count/(count+1)

    def restore(self, data, motors):
        if not isinstance(data, dict):
            return
        saved = data.get("bottom_acks")
        if isinstance(saved, list):
            for e in saved[-self.acks.maxlen:]:
                if (isinstance(e, list) and len(e) == 4 and isinstance(e[0], str)
                        and e[0] in motors and isinstance(e[1], str) and e[1]
                        and all(type(x) in (float, int) and math.isfinite(x) for x in e[2:])
                        and e[2] > 0 and 0 <= self.clock() - e[3] <= self.window):
                    self.acks.append(e)
        for e in data.get("moves", []) or []:
            if (isinstance(e, list) and len(e)==6 and all(isinstance(x,str) for x in e[:3])
                    and e[0] in motors and e[1] in ("bottom","top") and type(e[3]) is bool
                    and all(type(x) in (float,int) and math.isfinite(x) and x>=0 for x in e[4:])
                    and 0 <= self.clock()-e[5] <= self.window):
                self.events.append(e)
                if e[3]:
                    self.last.setdefault(e[0], {})[e[1]] = e[2]

    def observe(self, sid, rail, source, confirmed, elapsed):
        self.events.append([sid, rail, source, bool(confirmed), max(0.,elapsed), self.clock()])
        if confirmed:
            self.last.setdefault(sid, {})[rail] = source

    def acknowledge(self, sid, source, seconds):
        """Service time only. Verification separately records success or failure."""
        if math.isfinite(seconds) and seconds > 0:
            self.acks.append([sid, source, seconds, self.clock()])

    def dispatch_cost(self, sid, source, prior, probability):
        """Estimate seconds per successful bottom command, excluding travel."""
        now = self.clock()
        samples = [secs for motor, path, secs, at in self.acks
                   if motor == sid and path == source and 0 <= now-at <= self.window]
        service = median(samples) if samples else prior
        wins, attempts, loss = probability, 1., 0.
        latest = None
        for motor, rail, path, ok, seconds, at in self.events:
            age = now - at
            if motor != sid or rail != "bottom" or path != source or not 0 <= age < self.window:
                continue
            weight = 1 - age/self.window
            attempts += weight
            wins += weight * ok
            if not ok:
                # A fast receipt cannot hide a path that fails to deliver.
                loss += weight * max(prior, service)
            if latest is None or at >= latest[0]:
                latest = at, ok
        chance = wins / attempts
        proven = bool(latest and latest[1] and wins > attempts - wins)
        # Until the first confirmed delivery or after a miss, a quick hub
        # receipt alone must not outrank a working radio on speed.
        if source == GATEWAY and not proven:
            service = max(service, prior)
        return (service * attempts + loss) / max(.01, wins), chance, service, proven

    def choices(self, sid, rows, gateway, travel, busy=False, excluded=()):
        """Rank by availability, command latency and confirmed outcomes."""
        rows = [r for r in rows if r["source"] not in excluded and
                (r.get("available", True) or r.get("queueable"))]
        radio = next(iter(self.policy.order(sid, rows, explore=False)), None)
        if not gateway or GATEWAY in excluded:
            return radio, radio
        if radio is None:
            return GATEWAY, None
        row = next(r for r in rows if r["source"] == radio)
        health = self.policy.routing_health(sid, radio)
        prior = health["mean_seconds"] or budget(self.policy, sid, radio)
        ble = self.dispatch_cost(sid, radio, prior, health["success_probability"])[0]
        ble += (row.get("queue_seconds") or 0.) + health["cooldown_seconds"]
        hub, _, service, _ = self.dispatch_cost(sid, GATEWAY, prior, .5)
        if busy:
            hub += service
        return (GATEWAY if hub < ble else radio), radio

    def matrix(self, motors, labels, samples):
        shades = []
        for sid,name,dual,capable,choices in motors:
            bottom, top = choices
            shades.append(dict(name=name,dual=dual,gateway=capable,
                next=dict(bottom=bottom,top=top if dual else None),
                last=dict(self.last.get(sid,{})), signals={
                    src:dict(rssi=rssi,at=at) for (motor,src),(rssi,at) in samples.items() if motor==sid}))
        paths = [dict(id=k,label=v,type="ble") for k,v in labels.items()]
        if any(s["gateway"] for s in shades):
            paths.append(dict(id=GATEWAY,label="Gateway",type="gateway"))
        return dict(version=1,paths=paths,shades=shades)

