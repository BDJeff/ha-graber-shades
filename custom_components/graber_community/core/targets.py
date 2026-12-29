"""Independent per-motor schedule goals. No motor identifier or path policy here."""
import asyncio
import logging
import math
from .commands import validate_requests
from .protocol import matches, SafeExhausted
from .adaptive_poll import VerifiedCorrection

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


class Goal:
    def __init__(self, targets, now, lifetime, travel, initial):
        self.targets = dict(targets)
        self.created, self.until = now, now + lifetime
        self.travel = travel
        self.last = dict(initial) if initial else None
        self.initial = dict(initial or {})
        self.stamp = now
        self.changed = now
        self.first = None
        self.blocked = {"top"} if self.targets.get("bottom")==100 else set()
        self.wake = asyncio.Event()
        self.ack = set()
        self.revision = None
        self.retries = 0

    def missing(self, positions):
        return next((r for r,v in self.targets.items() if not matches(positions.get(r),v)), None)

    def observe(self, pos, stamp, now, quiet):
        if not self.created <= now < self.until:
            return "expired"
        if not self.stamp < stamp <= now:
            return "wait"
        self.stamp = stamp
        if self.missing(pos) is None:
            return "confirmed"
        if self.last != pos:
            if self.last:
                for rail,value in pos.items():
                    old = self.last[rail]
                    if value == old:
                        continue
                    target = self.targets.get(rail)
                    if (target is None or (target-old)*(value-old)<=0
                            or abs(value-old)>abs(target-old)):
                        return "manual"
            self.last = dict(pos)
            self.first = None
            self.changed = stamp
            return "progress"
        # Two distinct settled samples after a full travel interval. A cached
        # observation, progress or early duplicate cannot shorten this window.
        if stamp < self.changed+self.travel:
            return "wait"
        if self.first is None:
            self.first = stamp
        if stamp-self.first < quiet:
            return "wait"
        return "stationary"


class Targets:
    def __init__(self, control, store, revision, boot=""):
        self.boot=boot
        self.c, self.store, self.revision = control, store, revision
        self.active = {}
        self.saved = {}
        self.lock = asyncio.Lock()
        self.workers = set()
        self.writing = set()
        self.closed = False

    def lifetime(self):
        return getattr(getattr(self.c.transport,"policy",None),"window",self.c.position_poll_seconds)

    def fresh(self,sid):
        c=self.c
        if not c.position_is_fresh(sid):
            return None
        state = c.states[sid]
        if state.get("inferred_rails"):
            goal = self.active.get(sid)
            # An inferred endpoint can finish its own full-open goal only.
            # An independent correction needs new, complete observations.
            if not goal or goal.targets.get("bottom") != 100 or goal.missing(state["positions"]):
                return None
        return dict(state["positions"])

    def current(self,sid,g):
        return (not self.closed and not self.c.stopped and self.active.get(sid) is g
                and self.revision(sid)==g.revision and g.created<=self.c.clock()<g.until)

    def cancel(self,sid):
        old=self.active.pop(sid,None)
        if old:
            old.wake.set()
            if self.saved.pop(sid,None) is not None:
                task=asyncio.create_task(self.save())
                self.workers.add(task)
                task.add_done_callback(self.workers.discard)

    async def save(self):
        async with self.lock:
            await self.store.async_save(dict(self.saved))

    def attempted(self,sid,rail):
        goal=self.active.get(sid)
        if goal:
            goal.blocked.add(rail)
            goal.ack.discard(rail)

    def unsent(self,sid,rail):
        goal=self.active.get(sid)
        if goal:
            goal.blocked.discard(rail)

    def acknowledged(self,sid,rail):
        # Completed, acknowledged writes without transport-native motion
        # evidence may get one new absolute correction, never a blind resend.
        goal=self.active.get(sid)
        if goal and goal.last and rail in goal.targets:
            goal.ack.add(rail)
            goal.changed=self.c.clock()
            goal.first=None

    def notify(self,sid):
        goal=self.active.get(sid)
        if goal:
            goal.wake.set()

    async def request(self, rows, *, single=False):
        c=self.c
        plans=validate_requests(rows,c.authorize)
        tickets={}
        # Revoke every previous command before the first await, including a
        # correction waiting for a connection. Never cancel an active write.
        for sid,targets in plans.items():
            self.saved.pop(sid,None)
            self.cancel(sid)
            c._intent(sid).cancel()
            c._forget_alert(sid)
            g=Goal(targets,c.clock(),self.lifetime(),c.inventory["shades"][sid]["travel_seconds"],self.fresh(sid))
            g.revision=self.revision(sid)
            self.active[sid]=tickets[sid]=g
        # Fence a prior saved goal before any newer command reaches a motor.
        try:
            await self.save()
        except BaseException:
            for sid,g in tickets.items():
                if self.active.get(sid) is g:self.cancel(sid)
            raise
        valid=[row for row in rows if self.current(row["shade_id"],tickets[row["shade_id"]])]
        if not valid:
            raise PermissionError("Superseded before dispatch")
        try:
            if single:
                sid=valid[0]["shade_id"]
                return await c.move(sid,*plans[sid][0])
            return await c.set_positions(valid)
        except asyncio.CancelledError:
            for sid,g in tickets.items():
                if self.active.get(sid) is g:self.cancel(sid)
            raise
        finally:
            for sid,g in tickets.items():
                if self.current(sid,g):
                    if (c.position_reusable(sid) and not c.position_is_fresh(sid)
                            and g.missing(c.states[sid]["positions"]) is None):
                        self.cancel(sid)
                    else:
                        self.start(sid,g)

    def start(self,sid,g):
        task=asyncio.create_task(self.watch(sid,g))
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)

    def busy(self,sid):
        c=self.c
        return (sid in c.dispatching.values() or c._guard(sid).holds or
                any(t and not t.done() for t in (c.alert_waiters.get(sid),c.correcting.get(sid)))
                or sid in c.followups or c.locks.get(sid) and c.locks[sid].locked())

    def settling(self,g,rail,now):
        if rail not in g.initial or g.first is None:
            return False
        distance=abs(g.targets[rail]-g.initial[rail])
        gap=abs(g.targets[rail]-g.last[rail])
        return (gap<=min(5,distance/10)
                and now<g.first+self.c.position_poll_seconds+g.travel)

    def interval(self,sid,g):
        if not g.last:
            return g.travel
        r=g.missing(g.last)
        if not r:
            return g.travel
        predicted=self.c.travel_history.predict(sid,r,g.last[r],g.targets[r],g.travel)
        return max(g.travel/4,predicted or g.travel)

    async def checkpoint(self,sid,g):
        # Only persist an unissued remainder with a measured baseline.
        # Never reconstruct possible writes, relative commands or retry tokens.
        if not g.last or g.ack or not self.current(sid,g) or g.retries:
            return
        if any(r in g.blocked and not matches(g.last[r],v) for r,v in g.targets.items()):
            return
        # Hand off only a known unissued remainder. Do not race a second
        # in-memory retry engine against a durable claim.
        self.c._intent(sid).cancel()
        self.saved[sid]=dict(targets=g.targets,baseline=g.last,created=g.created,
                             until=g.until,revision=g.revision,blocked=sorted(g.blocked),boot=self.boot)
        await self.save()

    def restore(self,data):
        c=self.c
        if not isinstance(data,dict):
            return
        for sid,row in data.items():
            try:
                if sid not in c.inventory["shades"] or not isinstance(row,dict):
                    continue
                if not isinstance(row["boot"],str):continue
                if type(row["revision"]) is not int or row["revision"]<0:continue
                if not isinstance(row["targets"],dict) or not set(row["targets"]) <= {"bottom","top"}:
                    continue
                plans=validate_requests([dict(row["targets"],shade_id=sid)],c.authorize)
                now=c.clock()
                start,end=row["created"],row["until"]
                if not (math.isfinite(start) and math.isfinite(end) and
                        start<=now<end<=start+self.lifetime() and
                        self.revision(sid)==(row["revision"] if row["boot"]==self.boot else 0)):
                    continue
                pos=self.fresh(sid)
                if not pos or row["baseline"]!=pos or any(type(x) is not int for x in row["baseline"].values()):
                    continue
                g=Goal(plans[sid],now,end-now,c.inventory["shades"][sid]["travel_seconds"],pos)
                g.revision=self.revision(sid)
                g.blocked.update(row["blocked"])
                if not g.missing(pos) or g.missing(pos) in g.blocked:
                    continue
                self.active[sid]=g
                # Startup consumed the old checkpoint. Require fresh evidence
                # in this boot before recording a new checkpoint.
                self.start(sid,g)
            except (TypeError,ValueError,KeyError,PermissionError,OverflowError):
                continue

    async def correct(self,sid,g,rail):
        c=self.c
        if not self.current(sid,g) or self.busy(sid) or self.fresh(sid)!=g.last:
            return
        c.authorize(sid,movement=True)
        self.saved.pop(sid,None)
        await self.save()
        if (not self.current(sid,g) or self.busy(sid) or self.fresh(sid)!=g.last
                or rail in g.blocked and rail not in g.ack):
            return
        # Use only transports with an atomic comparison immediately before
        # the write. A changed position or a newer token vetoes the command.
        intent=c._intent(sid)
        c._forget_alert(sid)
        token=intent.begin({rail:g.targets[rail]},g.until-c.clock())
        proof=VerifiedCorrection(intent,token,g.travel,len(g.last)==2)
        proof.prepare(g.last)
        if proof.invalid:
            self.cancel(sid)
            return
        proof.claimed=True
        intent.correction=proof
        g.blocked.add(rail)
        acknowledged=rail in g.ack
        g.ack.discard(rail)
        g.first=None
        g.changed=c.clock()
        try:
            self.writing.add(sid)
            try:
                await c._move(sid,rail,g.targets[rail],token=token,recovery=True)
            finally:
                self.writing.discard(sid)
            LOG.info("Submitted verified correction for %s %s",sid,rail)
        except SafeExhausted:
            # Positive pre-write failure only. Never reuse the pair of reads.
            if self.current(sid,g) and not acknowledged:
                g.blocked.discard(rail)
                g.retries+=1
                g.changed=c.clock()+min(c.position_poll_seconds,g.travel*2**min(6,g.retries))
        except Exception as exc:
            LOG.warning("Correction stopped for %s (%s)",sid,type(exc).__name__)

    async def watch(self,sid,g):
        c=self.c
        failures=0
        try:
            while self.current(sid,g):
                g.wake.clear()
                quiet=self.interval(sid,g)
                now=c.clock()
                if not self.busy(sid):
                    pos=self.fresh(sid)
                    if pos:
                        if g.missing(pos) is None:
                            return
                        status=g.observe(pos,c.states[sid]["verified_at"],now,quiet)
                        if status in ("expired","manual","confirmed"):
                            return
                        rail=g.missing(pos)
                        if rail in g.blocked and rail not in g.ack:
                            # Existing delivery-aware verifier owns this rail.
                            # Still watch for a late first endpoint if paired.
                            if (rail!="bottom" or "top" not in g.targets or
                                    "top" in g.blocked or matches(pos.get("top"),g.targets["top"])):
                                return
                        elif status=="stationary" and not self.settling(g,rail,now):
                            await self.correct(sid,g,rail)
                            continue
                        elif sid not in self.saved and not g.ack:
                            await self.checkpoint(sid,g)
                delay=max(1.,g.changed+g.travel-now,quiet*2**min(6,failures))
                delay=min(delay,max(c.position_poll_seconds,g.travel),max(0.,g.until-c.clock()))
                try:
                    await asyncio.wait_for(g.wake.wait(),delay)
                    continue
                except asyncio.TimeoutError:
                    pass
                # Timeout and notification can land on the same event-loop turn.
                if g.wake.is_set():
                    continue
                if self.current(sid,g) and not self.busy(sid):
                    # A verifier can publish while it still owns the motor.
                    # That wake is consumed in the busy branch above. Check
                    # its settled result before starting another transaction.
                    pos = self.fresh(sid)
                    if pos and g.missing(pos) is None:
                        return
                    try:
                        await c.read(sid,force=True)
                        failures=0
                    except Exception:
                        failures+=1
            if self.active.get(sid) is g and not self.closed and c.clock()>=g.until:
                LOG.warning("Unconfirmed target expired for %s",sid)
        except Exception as exc:
            LOG.warning("Target verification stopped for %s (%s)",sid,type(exc).__name__)
        finally:
            if self.active.get(sid) is g and not self.closed:
                self.active.pop(sid,None)
                if self.saved.pop(sid,None) is not None:
                    await self.save()

    async def stop(self):
        self.closed=True
        for g in self.active.values():
            g.wake.set()
        if self.workers:
            await asyncio.gather(*self.workers,return_exceptions=True)
