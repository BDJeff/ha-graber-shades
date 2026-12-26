"""Explicit operating modes, bounded connection scheduling and measured state.

Passive means advertisements only. Read-only permits explicit reads. Control
additionally requires an enrolled ID in an allowlist and a separate credential.
Only a still-current explicit request that failed before delivery can recover
after a new settled read. Passive/read-only modes never send movement commands.
"""

import asyncio
import math
import time
from functools import wraps

from .inventory import validate
from .movement_shadow import RuntimeShadow
from .commands import validate_requests
from .alert_recovery import FailedRails
from .progress_alert import Progress
from .travel import TravelHistory, Trip
from .protocol import FullOpen, TopEndpoint, at_target, VerificationPending, DeliveryUncertain, matches, SafeExhausted, NotConfirmed
from .position_cache import PositionCacheGuard
from .recovery import IntentRecovery
from .adaptive_poll import VerifiedCorrection, AdaptivePoll, background_read

POSITION_POLL_SECONDS = 300
POSITION_FRESH_SECONDS = 450


def tracked(operation):
    """Let unload revoke new work and drain existing operations before handoff."""

    @wraps(operation)
    async def wrapped(self, *args, **kwargs):
        if self.stopped:
            raise PermissionError("Candidate is stopping")
        task = asyncio.current_task()
        nested = task in self.tasks
        self.tasks.add(task)
        try:
            return await operation(self, *args, **kwargs)
        finally:
            if not nested:
                self.tasks.discard(task)

    return wrapped


from .models import Acknowledged, Measurement, MotorTransport


class ShadeController:
    def __init__(
        self,
        inventory,
        transport: MotorTransport,
        credentials,
        *,
        clock=time.time,
        background_verification=True,
        changed=lambda: None,
        position_freshness_seconds=POSITION_FRESH_SECONDS,
        always_validate_position=False,
        position_poll_seconds=POSITION_POLL_SECONDS,
    ):
        self.inventory = validate(inventory)
        self.transport, self.credentials = transport, credentials
        self.clock, self.changed = clock, changed
        self.mode = "passive"
        self.allowlist = set()
        self.states = {}
        self.locks = {}
        self.tasks = set()
        self.cache_guards = {}
        self.intents = {}
        self.background = {}
        self.alerts = FailedRails()
        self.background_verification = background_verification
        self.movement_shadow = RuntimeShadow()
        self.receipts = {}
        self.followups = {}
        self.writing_corrections = set()
        self.alert_progress = {}
        self.alert_history = {}
        self.travel_history = TravelHistory()
        self.goals = None
        self.command_revisions = {}
        self.dispatching = {}
        self.alert_waiters = {}
        self.correcting = {}
        self.position_poll_seconds = position_poll_seconds
        self.stopped = False
        if (
            type(position_freshness_seconds) not in (int, float)
            or not math.isfinite(position_freshness_seconds)
            or not 0 <= position_freshness_seconds <= 86400
            or type(always_validate_position) is not bool
            or type(position_poll_seconds) is not int
            or not 60 <= position_poll_seconds <= 86400
        ):
            raise ValueError("Invalid position cache policy")
        self.position_freshness_seconds = position_freshness_seconds
        self.always_validate_position = always_validate_position
        if hasattr(self.transport, 'read_authorize'):
            self.transport.read_authorize = lambda shade: self.authorize(shade['id'])
        # Receiver slots live in the routed transport so different receivers
        # can operate concurrently; the motor lock remains per physical shade.

    def configure(self, mode, allowlist):
        if mode not in ("passive", "read_only", "control"):
            raise ValueError("Unknown operating mode")
        if not set(allowlist) <= set(self.inventory["shades"]):
            raise ValueError("Allowlist contains unknown shades")
        if mode != self.mode or set(allowlist) != self.allowlist:
            if self.goals:
                for sid in tuple(self.goals.active):self.goals.cancel(sid)
            for intent in self.intents.values():
                intent.cancel()
            for sid in tuple(self.alert_progress):
                self._forget_alert(sid)
        if mode == 'passive':
            probe = getattr(self.transport, 'probe_task', None)
            if probe is not None and not probe.done():
                probe.cancel()
        self.mode, self.allowlist = mode, set(allowlist)

    def authorize(self, sid, *, movement=False):
        if self.stopped:
            raise PermissionError("Candidate is stopping")
        shade = self.inventory["shades"][sid]
        if self.mode == "passive" or not shade["enrolled"]:
            raise PermissionError("Enroll this shade and enable explicit reads first")
        if movement and (
            self.mode != "control" or sid not in self.allowlist or not self.credentials.get(sid)
        ):
            raise PermissionError("Movement is disabled for this shade")
        return shade

    def _guard(self, sid):
        return self.cache_guards.setdefault(sid, PositionCacheGuard(clock=lambda: self.clock()))

    def _intent(self, sid):
        return self.intents.setdefault(sid, IntentRecovery(clock=lambda: self.clock()))

    def invalidate_positions(self, ids, *, begin=False, finish=False, preserve_intent=False):
        """Call at a control boundary; invalidation itself opens no connection."""
        ids = list(dict.fromkeys(ids))
        if any(sid not in self.inventory["shades"] for sid in ids) or begin and finish:
            raise ValueError("Invalid position invalidation request")
        if finish and any(self._guard(sid).holds < 1 for sid in ids):
            raise ValueError("No external position change is active")
        for sid in ids:
            if not preserve_intent:
                if self.goals:self.goals.cancel(sid)
                self._intent(sid).cancel()
                self._forget_alert(sid)
            guard = self._guard(sid)
            if begin:
                guard.begin_change()
            elif finish:
                guard.finish_change(settle_seconds=self.inventory["shades"][sid]["travel_seconds"])
            else:
                guard.invalidate()
            if sid in self.background:
                self.background[sid].invalidate()
            self.states.setdefault(sid, {}).update(verified_at=0, dirty=True)
            self.states[sid].pop("target", None)
            self.states[sid]["pending"] = False
        self.changed()

    def _publish(self, sid, positions, *, target=None, generation=None):
        bottom_at = None
        inferred = isinstance(positions, FullOpen)
        if inferred:
            if positions.bottom != 100:
                raise ValueError("Incomplete full-open measurement")
            positions = {"bottom": 100, "top": 0}
        if isinstance(positions, TopEndpoint):
            bottom_at = positions.bottom_at
            positions = {"bottom": 0, "top": positions.top}
        shade = self.inventory["shades"][sid]
        positions = Measurement.from_positions(positions, shade["rails"]).positions()
        guard = self._guard(sid)
        generation = guard.generation if generation is None else generation
        if generation != guard.generation:
            raise ConnectionError("A newer control invalidated this position read")
        state = self.states.setdefault(sid, {})
        pending = target or state.get("target")
        unmet = bool(pending and not at_target(positions, pending[0], pending[1], shade["rails"] == "dual"))
        # Even a still-settling observation can veto a correction.
        intent = self._intent(sid)
        evidence = getattr(intent, "correction", None)
        gate = self.alert_progress.get(sid)
        if gate and gate.closed_bottom_at is not None and bottom_at is None:
            # A conflicting observation permanently retires the shortcut.
            gate.closed_bottom_at = self.clock() if positions.get("bottom") == 0 else None
        if (gate and not inferred and positions.get("bottom") == 100
                and positions.get("top") != 0):
            gate.full_open_generation = None
        trip = gate.trip if gate else None
        now = self.clock()
        if (trip and target is None and state.get("verification") and not guard.holds
                and trip.generation == generation and trip.token == intent.token
                and self.position_freshness_seconds > 0 and not self.stopped
                and trip.at < now <= gate.deadline):
            # A new, exact endpoint measurement can end only its own settle
            # window. A prediction or a near miss can never make the cache clean.
            exact = all(positions.get(k) == v for k, v in gate.targets.items())
            trip.sample(positions, now, exact)
            if exact:
                guard.settle_until = min(guard.settle_until, now)
                gate.trip = None
            gate.wake.set()
        confirmed = guard.confirm(generation)
        if not confirmed and evidence is not None and evidence.token == intent.token:
            evidence.observe(positions, self.clock(), settled=False)
        state.update(
            positions=positions,
            available=True,
            # Both entities expose one timestamp. Never make an unmeasured
            # rail look newer. Progress below uses the actual top sample.
            inferred_rails=("top",) if inferred else (),
            top_endpoint_at=now if bottom_at is not None and confirmed else None,
            verified_at=(bottom_at if bottom_at is not None else now) if confirmed else 0,
            dirty=not confirmed,
            error=None,
            measurement_revision=state.get("measurement_revision", 0) + 1,
        )
        if confirmed and self.goals:self.goals.notify(sid)
        if confirmed and sid in self.background:
            self.background[sid].measured(state["measurement_revision"], positions)
        if confirmed and target is not None and not unmet:
            state["confirmed_command"] = (target[0],target[1],state["measurement_revision"])
        state["pending"] = not confirmed
        gate = self.alert_progress.get(sid)
        try:
            self.movement_shadow.sample(self,sid,generation)
        except Exception:
            self.movement_shadow.pending.pop(sid,None)
        if gate and confirmed:
            gate.observe(positions, now, self.clock(), fresh=self.position_is_fresh(sid))
        if not state["pending"]:
            state.pop("target", None)
        self.changed()
        if target is not None and (unmet or not confirmed):
            raise NotConfirmed("Measured position did not confirm the requested target")

    async def stop(self):
        self.stopped = True
        for sid in tuple(self.alert_progress):
            self._forget_alert(sid)
        for intent in self.intents.values():
            intent.cancel()
        self.mode = "passive"
        self.allowlist.clear()
        self.changed()
        current = asyncio.current_task()
        pending = [task for task in self.tasks if task is not current]
        if pending:
            await asyncio.gather(
                *(asyncio.shield(task) for task in pending), return_exceptions=True
            )

    def position_is_fresh(self, sid):
        """Recovery and alerts always use the original freshness window."""
        return self._valid_measurement(sid, self.position_freshness_seconds)

    def position_reusable(self, sid):
        """Only for skipping a requested endpoint, never for proving movement."""
        live = getattr(self.transport, "live", None)
        seconds = live.get("position_reuse_seconds") if live else 0
        return (not self.always_validate_position and self.position_freshness_seconds > 0
                and self._valid_measurement(sid, seconds or self.position_freshness_seconds))

    def _valid_measurement(self, sid, seconds):
        state = self.states.get(sid, {})
        at = state.get("verified_at", 0)
        return (
            self.position_freshness_seconds > 0
            and state.get("available", False)
            and not state.get("pending", False)
            and not state.get("dirty", False)
            and not self._guard(sid).dirty
            and type(at) in (int, float)
            and math.isfinite(at)
            and at > 0
            and 0 <= (age := self.clock() - at) and (seconds == -1 or age <= seconds)
        )

    def _full_open_current(self, sid, gate, generation, receipt):
        guard = self._guard(sid)
        return bool(receipt and receipt[:2] == ("bottom", 100)
                    and gate.targets == {"bottom": 100, "top": 0}
                    and self.alert_progress.get(sid) is gate and not gate.corrected
                    and gate.full_open_generation == generation == guard.generation
                    and self.states[sid].get("verification") == receipt
                    and (self._intent(sid).current(receipt[3])
                         or (gate.paired_progress == self._intent(sid).token
                             and not self._intent(sid).targets
                             and self.states[sid].get("positions", {}).get("top") == 0))
                    and not guard.holds and not self.stopped and sid not in self.followups
                    and not self.always_validate_position and self.position_freshness_seconds > 0
                    and gate.start <= self.clock() <= min(gate.deadline, gate.start + self.position_freshness_seconds))

    def _endpoint_proof(self, sid, gate, generation, receipt):
        # Recheck after connecting and reading. No stale companion may
        # authorize correction, prove a paired move or outlive its intent.
        def proof(top):
            at = gate.closed_bottom_at
            guard = self._guard(sid)
            if (at is not None and receipt and receipt[:2] == ("top", top)
                    and self.states[sid].get("verification") == receipt
                    and self.alert_progress.get(sid) is gate and not gate.corrected
                    and self._intent(sid).current(receipt[3]) and not self.stopped
                    and guard.generation == generation and not guard.holds
                    and sid not in self.followups and not self.always_validate_position
                    and gate.start <= at <= self.clock() <= min(gate.deadline, at + self.position_freshness_seconds)
                    and self.position_freshness_seconds > 0):
                return at
            return None
        return proof

    @tracked
    async def read(self, sid, *, force=True, verifier=None):
        self.authorize(sid)
        queued_revision = self.states.get(sid, {}).get("measurement_revision", 0)
        # Give already-runnable commands first access before a standalone
        # read claims a motor or receiver. Never interrupt an active session
        # or defer the safety read inside a movement transaction.
        if self.mode == "control":
            await asyncio.sleep(0)
        async with self.locks.setdefault(sid, asyncio.Lock()):
            shade = self.authorize(sid)  # Policy can change while queued.
            # Both rail entities share a shade lock and one pair of measurements.
            # Explicit/background reads bypass age reuse but can share a newer
            # read that completed while this request was queued.
            state = self.states.get(sid, {})
            if verifier is not None and (self.alert_progress.get(sid) is not verifier
                                         or verifier.status in ("confirmed", "stalled")):
                return state
            if self.position_is_fresh(sid) and (
                not force or (state.get("measurement_revision", 0) > queued_revision
                              and not state.get("inferred_rails"))
            ):
                return state
            generation = self._guard(sid).generation
            plan = self.background.get(sid)
            started = plan.clock() if plan else None
            try:
                async with self.transport.session(shade) as session:
                    proof = None
                    receipt = state.get("verification")
                    def full_open():
                        return verifier is not None and self._full_open_current(sid, verifier, generation, receipt)
                    if hasattr(session, "read_full_open") and full_open():
                        measured = await session.read_full_open(full_open)
                    elif (verifier is not None and verifier.closed_bottom_at is not None
                            and hasattr(session, "read_endpoint")):
                        proof = self._endpoint_proof(sid, verifier, generation, state.get("verification"))
                        measured = await session.read_endpoint(proof)
                    else:
                        measured = await session.read()
                if isinstance(measured, FullOpen) and not full_open():
                    return state
                if isinstance(measured, TopEndpoint) and (proof is None or proof(measured.top) != measured.bottom_at):
                    return state
                # A normal paired rise can invalidate permission to correct
                # the motor. Keep an independent, read-only receipt only for
                # observed forward travel with a measured closed top.
                intent = self._intent(sid)
                evidence = getattr(intent, "correction", None)
                coordinated = (isinstance(measured, dict) and full_open()
                               and receipt[3] == intent.token and evidence is not None
                               and evidence.token == receipt[3] and evidence.initial
                               and evidence.initial.get("top", 0) > 0
                               and measured.get("top") == 0
                               and evidence.initial["bottom"] < measured["bottom"] < 100)
                self._publish(sid, measured, generation=generation)
            except Exception as error:
                if (isinstance(error, SafeExhausted) and generation == self._guard(sid).generation
                        and not self.stopped and hasattr(self.transport, "_candidate_rows")):
                    if plan is None:
                        plan = self.background[sid] = AdaptivePoll(self.position_poll_seconds)
                        started = plan.clock()
                    plan.deferred.arm(self.transport.policy, self.transport._candidate_rows(shade))
                if plan is not None and not plan.busy and generation == self._guard(sid).generation:
                    plan.failed(started)
                self.states.setdefault(sid, {}).update(
                    available=False, error=(self.states[sid].get("error") if self.states[sid].get("pending")
                                            and self.states[sid].get("error") else "Position read failed")
                )
                self.changed()
                raise
        # A command can register its intent while this read owns the motor
        # lock. The measurement may satisfy its first rail, but only dispatch
        # can consume that result and continue the paired command. No await
        # separates lock release from this check. A newer command still wins.
        if sid not in self.dispatching.values():
            self._consider_recovery(sid)
        if (coordinated and evidence.invalid and not intent.targets
                and self.alert_progress.get(sid) is verifier):
            verifier.paired_progress = intent.token
        return self.states[sid]

    def _consider_recovery(self, sid):
        # Control authorization is checked both now and immediately before write.
        if (self.mode != 'control' or not self._intent(sid).targets
                or sid not in self.allowlist or not self.credentials.get(sid)
                or not self.position_is_fresh(sid)):
            return
        if (self.states[sid].get("inferred_rails")
                and self._intent(sid).targets != {"bottom": 100}):
            return
        self.authorize(sid, movement=True)
        policy = getattr(self.transport, 'policy', None)
        source = policy.active.get(sid) if policy is not None else None
        intent = self._intent(sid)
        evidence = getattr(intent, "correction", None)
        if evidence is not None and evidence.token == intent.token:
            state = self.states[sid]
            stamp = state["verified_at"]
            if state.get("top_endpoint_at") and evidence.rail == "top":
                stamp = state["top_endpoint_at"]
            claim = evidence.observe(state["positions"], stamp, settled=True)
        else:
            claim = intent.observe(self.states[sid]["positions"], source, self.clock(), settled=True)
        gate = self.alert_progress.get(sid)
        if (self.background_verification and gate and gate.status == "stalled"
                and evidence and evidence.token == intent.token and evidence.armed
                and not evidence.invalid and not evidence.claimed and evidence.started is not None
                and intent.current(evidence.token) and evidence.due < gate.deadline):
            # Do not report a stall while the correction guard needs another
            # distinct settled sample. The guard alone can authorize correction.
            gate.status = "progress"
            gate.due = evidence.due
        if claim is not None:
            self._record_receipt(sid, False)
            token, targets = claim
            rail, target = next(iter(targets.items()))
            self._queue_correction(sid, rail, target, token)

    def _queue_correction(self, sid, rail, target, token):
        task = asyncio.create_task(self._recover(sid, rail, target, token))
        self.correcting[sid] = task
        def finished(done):
            self.writing_corrections.discard(done)
            if self.correcting.get(sid) is done:
                self.correcting.pop(sid, None)
        task.add_done_callback(finished)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _recover(self, sid, rail, target, token):
        try:
            await self._move(sid, rail, target, token=token, recovery=True)
        except asyncio.CancelledError:
            self._intent(sid).block(token)
            raise
        except Exception:
            # Existing state/error exposes the missed target; no unhandled task
            # exception and no timer-created follow-up movement.
            pass

    def alert_changes(self):
        for sid, state in self.states.items():
            active = self.alerts.update(sid, state, self.position_is_fresh(sid))
            if active is not None:
                yield sid, active

    async def submit(self, requests, *, single=False):
        """One revision per external request. Internal corrections keep it."""
        plans = validate_requests(requests, self.authorize)
        if single and (len(plans) != 1 or len(next(iter(plans.values()))) != 1):
            raise ValueError("Expected one rail")
        for sid in plans:
            self.command_revisions[sid] = self.command_revisions.get(sid, 0) + 1
        if self.goals:
            return await self.goals.request(requests, single=single)
        if single:
            sid = next(iter(plans))
            return await self.move(sid, *plans[sid][0])
        return await self.set_positions(requests)

    async def set_positions(self, requests):
        """Preflight the whole batch. Serialize paired rails on each motor."""
        plans = validate_requests(requests, self.authorize)

        # Capture all tokens before gather yields. A newer user request may
        # supersede a member even before its dispatch coroutine first runs.
        tokens = {sid: self._intent(sid).token for sid in plans}

        async def run(sid, targets):
            result = {}
            expected = tokens[sid]
            for rail, value in targets:
                if rail == "top" and value == 0 and ("bottom", 100) in targets:
                    # Full open is a single motor command. Report the measured
                    # second endpoint without ever dispatching a top movement.
                    result[rail] = "confirmed" if matches(state["positions"].get("top"), 0) else "NotConfirmed"
                    break
                if self._intent(sid).token != expected:
                    break
                expected += 1
                try:
                    if rail == "bottom" and value != 100 and len(targets) == 2:
                        state = await self.move(sid, rail, value, targets[1][1])
                    else:
                        state = await self.move(sid, rail, value)
                    if state.get("verification"):
                        if rail == "bottom" and state["verification"][0] == "top":
                            # Same-session continuation. The top execute already
                            # happened. Never create another follow-up.
                            result.update(bottom="pending", top="pending")
                            break
                        result[rail] = "pending"
                        if rail == "bottom" and len(targets) > 1:
                            if value == 100:
                                result["top"] = "pending"
                            else:
                                self.followups[sid] = targets[1]
                                result["top"] = "queued"
                        break
                    if not (self.position_is_fresh(sid) or self.position_reusable(sid)) or not matches(state["positions"].get(rail), value):
                        raise NotConfirmed("Position unconfirmed")
                except Exception as exc:
                    failed = self.states.get(sid, {}).get("failed_command")
                    if rail == "bottom" and failed and failed[0] == "top" and failed[-1] == expected:
                        result.update(bottom="pending", top=type(exc).__name__)
                        break
                    result[rail] = type(exc).__name__
                    # Preserve only a known pre-write failure, never an
                    # uncertain movement. The watcher requires a fresh
                    # settled endpoint before it can issue the second command.
                    if (rail == "bottom" and value != 100 and len(targets) == 2
                            and isinstance(exc, SafeExhausted)
                            and self._intent(sid).token == expected
                            and sid in getattr(self, "alert_waiters", {})
                            and not self.alert_waiters[sid].done()):
                        self.followups[sid] = targets[1]
                        result["top"] = "queued"
                    break
                result[rail] = "confirmed"
                if self._intent(sid).token != expected:
                    break
            for rail, value in targets:
                if rail not in result:
                    result[rail] = "skipped"
                elif (result[rail] == "confirmed" and not self.position_is_fresh(sid)
                      and self.position_reusable(sid) and matches(self.states[sid]["positions"].get(rail), value)):
                    result[rail] = "cached"
                elif result[rail] == "confirmed" and (
                    not self.position_is_fresh(sid)
                    or not matches(self.states[sid]["positions"].get(rail), value)
                ):
                    # The second movement intentionally dirties the first
                    # measurement until both rails are read back together.
                    result[rail] = "pending" if result.get("top") == "pending" else "unconfirmed"
            return result

        return dict(zip(plans, await asyncio.gather(*(run(sid, t) for sid, t in plans.items()))))

    @tracked
    async def move(self, sid, rail, target, _next_top=None):
        shade = self.authorize(sid, movement=True)
        # Reject invalid requests before creating a pending target. In particular,
        # a group top-rail request must not poison a single-rail motor's state.
        if rail not in ("bottom", "top") or rail == "top" and shade["rails"] != "dual":
            raise ValueError("Unsupported rail")
        if type(target) is not int or not 0 <= target <= 100:
            raise ValueError("Position must be an integer from 0 through 100")
        interrupt = getattr(self.transport, "interrupt_read_wait", None)
        if interrupt is not None:
            interrupt(sid)
        policy = getattr(self.transport, 'policy', None)
        provider = getattr(self.transport, 'provider', None)
        paths = len(list(provider.paths(shade))) if provider is not None else len(self.inventory['receivers'])
        lifetime = min(getattr(policy, 'window', self.position_poll_seconds),
                       self.position_poll_seconds * max(1, paths))
        if sid in self.background:
            self.background[sid].deferred.reset()
        self._forget_alert(sid)
        token = self._intent(sid).begin({rail: target}, lifetime)
        try:
            done = asyncio.Event()
            self.dispatching[done] = sid
            try:
                return await self._move(sid, rail, target, token=token, next_top=_next_top)
            finally:
                self.dispatching.pop(done, None)
                done.set()
        except DeliveryUncertain:
            intent = self._intent(sid)
            evidence = getattr(intent, "correction", None)
            if (not intent.current(token) or evidence is None or evidence.token != token
                    or evidence.started is not None or not evidence.claimed):
                raise
            # A paired precheck can have advanced to the top rail.
            rail, target = evidence.rail, evidence.target
            if self.background_verification:
                self._queue_correction(sid, rail, target, token)
                raise
            return await self._move(sid, rail, target, token=token, recovery=True)

    async def _move(self, sid, rail, target, *, token, recovery=False, next_top=None):
        async with self.locks.setdefault(sid, asyncio.Lock()):
            shade = self.authorize(sid, movement=True)
            intent = self._intent(sid)
            evidence = getattr(intent, "correction", None)
            if not recovery and not intent.current(token):
                raise PermissionError("Superseded while waiting for the motor")
            fast = (recovery and evidence is not None and evidence.token == token
                    and evidence.started is None and evidence.claimed)
            if fast and (not intent.current(token) or self._guard(sid).holds):
                raise PermissionError("Correction superseded")
            if recovery and not fast and (not intent.current(token) or not self.position_is_fresh(sid)):
                return self.states.get(sid, {})
            try:
                self.movement_shadow.start(self,sid,rail,target,token,recovery,next_top is not None)
            except Exception:
                self.movement_shadow.pending.pop(sid,None)
            motion = None if recovery else VerifiedCorrection(intent, token, shade["travel_seconds"], shade["rails"] == "dual")
            state = self.states.setdefault(sid, {})
            if (
                rail not in state.get("inferred_rails", ())
                and self.position_reusable(sid) and (not recovery or self.position_is_fresh(sid))
                and at_target(state.get("positions", {}), rail, target, shade["rails"] == "dual")
            ):
                # Preserve the original timestamp: a cache hit is not a read.
                return state
            gate = self.alert_progress.get(sid)
            if recovery and gate:
                gate.correction(self.clock())
            else:
                expected = {rail: target}
                if rail == "bottom" and target == 100 and shade["rails"] == "dual":
                    expected["top"] = 0
                initial = (state.get("positions") if self.position_is_fresh(sid)
                           and not state.get("inferred_rails") else None)
                gate = Progress(expected, shade["travel_seconds"], self.clock(), initial,
                                poll=self.position_poll_seconds, history=self.alert_history.setdefault(sid, {}))
                self.alert_progress[sid] = gate
            self.invalidate_positions([sid], preserve_intent=True)
            generation = self._guard(sid).generation
            state.update(pending=True, target=(rail, target), verified_at=0, error=None)
            self.changed()
            try:
                async with self.transport.session(shade) as session:
                    def check():
                        self._authorize_intent(sid, token, recovery)
                        if recovery:
                            # The transport may start a write immediately after this check.
                            self.writing_corrections.add(asyncio.current_task())
                    check.background_verification = self.background_verification
                    check.clock = self.clock
                    check.closed_bottom_at = None
                    # Only native sessions that measured both rails can
                    # advance this intent in place, before starting any write.
                    check.paired_check = not recovery and next_top is not None
                    check.paired_work = (not recovery and next_top is not None and
                                         (not initial or not matches(initial.get("top"), next_top)))
                    evidence = getattr(intent, "correction", None)
                    if (check.paired_check and self.background_verification and rail == "bottom"
                            and target != 100 and shade["rails"] == "dual"):
                        def continue_top(measured):
                            nonlocal rail, target, gate, motion
                            check()
                            guard = self._guard(sid)
                            if guard.generation != generation or guard.holds or not guard.can_confirm(generation):
                                raise PermissionError("Position changed during paired check")
                            rail, target = "top", next_top
                            intent.targets = {rail: target}
                            motion = VerifiedCorrection(intent, token, shade["travel_seconds"], True)
                            check.motion = motion
                            check.continued = (rail, target)
                            gate = Progress(intent.targets, shade["travel_seconds"], self.clock(), measured,
                                            poll=self.position_poll_seconds, history=self.alert_history[sid])
                            self.alert_progress[sid] = gate
                            state["target"] = (rail, target)
                            if self.goals:
                                self.goals.attempted(sid, rail)
                        check.next_top = next_top
                        check.continue_top = continue_top
                    if motion is not None:
                        check.motion = motion
                    if recovery and evidence is not None and evidence.token == token:
                        evidence.guard(check)
                    if self.goals:
                        self._authorize_intent(sid,token,recovery)
                        self.goals.attempted(sid,rail)
                    measured = await session.move(
                        rail,
                        target,
                        self.credentials[sid],
                        authorize=check,
                    )
                if self.alert_progress.get(sid) is not gate or self.stopped:
                    raise PermissionError("Superseded during dispatch")
                if isinstance(measured, Acknowledged):
                    # Publish no estimated positions. The read is routed afresh
                    # after all write leases and the motor lock have been released.
                    if motion is not None:
                        motion.arm()
                        if self.goals and measured.delay>0 and motion.started is None and not motion.armed:
                            self.goals.acknowledged(sid,rail)
                        if motion.initial:
                            gate.initial = gate.previous = gate.snapshot(motion.initial)
                    gate.due = self.clock() + measured.delay
                    gate.deadline = gate.due + 2 * gate.travel
                    guard = self._guard(sid)
                    now = self.clock()
                    inherited = guard.holds or guard.settle_until > now
                    guard.invalidate(settle_seconds=measured.delay)
                    if measured.delay > 0 and not recovery and not inherited:
                        if rail == "bottom" and target == 100 and shade["rails"] == "dual":
                            gate.full_open_generation = guard.generation
                        gate.closed_bottom_at = check.closed_bottom_at
                        start = gate.initial[0] if gate.initial else None
                        gate.trip = Trip(self.travel_history, sid, rail, target, start, now,
                                         gate.travel, guard.generation, token)
                    self.receipts[sid] = (rail, measured)
                    state["verification"] = (rail, target, state.get("measurement_revision", 0), token)
                    self._watch(sid, gate)
                    self.changed()
                    return state
                self._publish(sid, measured, target=(rail, target), generation=generation)
            except BaseException as error:
                if self.alert_progress.get(sid) is not gate or self.stopped:
                    raise
                if recovery and getattr(getattr(intent, "correction", None), "token", None) == token:
                    intent.block(token)
                elif motion is not None and isinstance(error, (DeliveryUncertain, NotConfirmed)):
                    motion.arm(error)
                elif isinstance(error, SafeExhausted):
                    intent.safe_failure(token)
                    if self.goals and not recovery and intent.current(token):
                        self.goals.unsent(sid,rail)
                else:
                    intent.block(token)
                if (isinstance(error, NotConfirmed) and generation == self._guard(sid).generation
                        and getattr(error, "measured_at", None) is not None):
                    # The transport raised instead of returning its final fresh read.
                    # Use it for notification timing only, never to authorize a write.
                    now = self.clock()
                    gate.observe(error.measured, error.measured_at, now,
                                 fresh=0 <= now - error.measured_at <= self.position_freshness_seconds)
                if not self.position_is_fresh(sid):
                    immediate = motion is not None and motion.claimed and motion.started is None
                    self._guard(sid).invalidate(settle_seconds=0 if immediate else shade['travel_seconds'])
                    state.update(pending=True, dirty=True, verified_at=0)
                state["failed_command"] = (rail,target,state.get("measurement_revision",0),token)
                state.update(
                    error=("Command sent, verification pending" if isinstance(error, VerificationPending)
                           else "Delivery uncertain, verification pending" if isinstance(error, DeliveryUncertain)
                           else "Movement failed before delivery" if isinstance(error, SafeExhausted)
                           else "Target not confirmed"),
                )
                if ((isinstance(error, (DeliveryUncertain, NotConfirmed)) or
                     self.background_verification and isinstance(error, SafeExhausted)) and
                        self.alert_progress.get(sid) is gate and not self.stopped):
                    state["deferred_alert"] = state["failed_command"]
                    self._watch(sid, gate)
                self.changed()
                raise
            else:
                if recovery and intent.current(token):
                    intent.cancel()
                else:
                    intent.block(token)
        return self.states[sid]

    def _watch(self, sid, gate):
        waiter = self.alert_waiters.get(sid)
        if waiter is None or waiter.done():
            waiter = asyncio.create_task(self._verify_alert(sid, gate))
            self.alert_waiters[sid] = waiter
            self.tasks.add(waiter)
            waiter.add_done_callback(self.tasks.discard)

    def _record_receipt(self, sid, confirmed):
        entry = self.receipts.pop(sid, None)
        record = getattr(self.transport, "record_verification", None)
        if entry and record:
            record(sid, *entry, confirmed)

    def _forget_alert(self, sid):
        self.receipts.pop(sid, None)
        self.followups.pop(sid, None)
        correction = self.correcting.pop(sid, None)
        if (correction and not correction.done() and correction not in self.writing_corrections
                and correction is not asyncio.current_task()):
            # Abort queue/connection waits. Never cancel a possible motor write.
            # Token checks still fence every subsequent write in that session.
            correction.cancel()
        self.alert_progress.pop(sid, None)
        waiter = self.alert_waiters.pop(sid, None)
        if waiter and not waiter.done() and waiter is not asyncio.current_task():
            waiter.cancel()
        state = self.states.get(sid, {})
        state.pop("verification", None)
        if state.pop("deferred_alert", None) is not None:
            state.pop("failed_command", None)

    async def _yield_dispatch(self, sid, gate):
        pending = [event for event, motor in self.dispatching.items() if motor != sid]
        budget = min(gate.travel, gate.deadline - self.clock() - gate.travel)
        if not pending or budget <= 0:
            return
        # Count each admitted movement once, on its real receiver. For
        # requests still choosing a path, reserve their prospective capacity.
        candidates = getattr(self.transport, "_candidate_rows", None)
        if candidates is not None:
            try:
                demand = {}
                for motor in map(self.dispatching.get, pending):
                    if motor in self.transport.moving:
                        continue
                    for row in candidates(self.inventory["shades"][motor], movement=True):
                        src = row["source"]
                        demand[src] = demand.get(src, 0) + 1
                available = set()
                for row in candidates(self.inventory["shades"][sid]):
                    src = row["source"]
                    slot = self.transport.queues[src]
                    if (row["available"] and not getattr(slot, "waiting_moves", 0)
                            and self.transport.policy.allowed(src, True)
                            and slot.capacity > slot.active + demand.get(src, 0)):
                        available.add(src)
                if available:
                    return available
            except (AttributeError, KeyError, RuntimeError, ValueError):
                return
        try:
            async with asyncio.timeout(budget):
                for event in pending:
                    await event.wait()
        except TimeoutError:
            pass

    async def _verify_alert(self, sid, gate):
        def current():
            return not self.stopped and self.alert_progress.get(sid) is gate

        async def measure():
            # Yield before taking a motor lock or any radio capacity. A
            # prerequisite read can itself unblock movement. Never wait on
            # new arrivals or spend the last travel interval of recovery.
            available = None
            if sid not in self.followups:
                stamp = gate.stamp
                available = await self._yield_dispatch(sid, gate)
                if not current() or gate.stamp != stamp:
                    return
            lock = self.locks[sid]
            if lock.locked():
                async with lock:
                    return  # Consume the in-flight result before deciding to read again.
            try:
                if available:
                    with background_read(sid, available):
                        await self.read(sid, force=True, verifier=gate)
                else:
                    await self.read(sid, force=True, verifier=gate)
            except Exception:
                # Communication failures provide no evidence of a stationary motor.
                return

        await asyncio.sleep(0)
        await gate.verify(current, self.clock, measure, lambda: self.correcting.get(sid),
                          lambda: self._guard(sid).settle_until)
        if not current():
            return
        state = self.states[sid]
        verified = (gate.status == "confirmed" and self.position_is_fresh(sid) and
                    all(matches(state["positions"].get(k), v) for k, v in gate.targets.items()))
        if verified or (gate.status == "stalled" and self.position_is_fresh(sid)):
            self._record_receipt(sid, verified)
        else:
            # Loss of verification telemetry does not prove the write path failed.
            self.receipts.pop(sid, None)
        receipt = state.pop("verification", None)
        if receipt:
            if verified:
                state["confirmed_command"] = (*receipt[:2], state["measurement_revision"])
            elif state.get("deferred_alert") is None:
                state["failed_command"] = state["deferred_alert"] = receipt
        failure = state.pop("deferred_alert", None)
        if failure and failure == state.get("failed_command"):
            if verified:
                state.pop("failed_command", None)
            else:
                state["error"] = ("Measured position stopped outside target"
                                  if gate.status == "stalled" and self.position_is_fresh(sid)
                                  else "Position verification timed out")
        self.changed()
        followup = self.followups.pop(sid, None)
        if verified and followup and current():
            # A paired request's second rail depends on the first endpoint.
            # Claim it synchronously before yielding to any newer request.
            try:
                await self.move(sid, *followup)
            except Exception:
                # The normal movement path handles alerts and safe recovery.
                pass

    def _authorize_intent(self, sid, token, recovery):
        self.authorize(sid, movement=True)
        if not self._intent(sid).current(token) or recovery and self._guard(sid).holds:
            raise PermissionError('Recovery superseded by a newer request')

    async def group(self, ids, rail, target):
        """Best effort, per-member results. No all-or-nothing retry or broadcast."""
        ids = list(dict.fromkeys(ids))
        async def dispatch(sid):
            state = await self.submit([{"shade_id":sid,rail:target}], single=True)
            # Freeze each dispatch outcome before another member yields. Live
            # state can change during the remaining dispatches in this group.
            return bool(state.get("verification") or state.get("pending"))

        results = await asyncio.gather(*(dispatch(sid) for sid in ids), return_exceptions=True)
        return {
            sid: {
                "confirmed": result is False,
                "pending": result is True,
                "error": type(result).__name__ if isinstance(result, BaseException) else None,
            }
            for sid, result in zip(ids, results)
        }
