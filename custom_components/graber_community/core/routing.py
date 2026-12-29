"""Receiver-count independent routing with fresh samples and safe fallback.

Transport adapters provide available paths on EACH operation. This avoids a
fixed number of proxies and naturally accepts new/removed HA Bluetooth proxies.
Only connection/pre-write failures and read failures can select another path.
"""

import asyncio
import logging
from contextvars import ContextVar
from collections import deque
from itertools import count

_request = ContextVar("route_request", default=None)
_ids = count(1)
_log = logging.getLogger(__name__)
import time
from contextlib import asynccontextmanager

from .models import Acknowledged
from .route_engine import Planner, alternate, budget, movement_budget, verification_budget
from .protocol import at_target, settle_delay, matches, GattSession, PendingPosition
from .adaptive_poll import recovery_paths, deferred_read, verifying
from .deferred import claim_probe
from .protocol import VerificationPending, DeliveryUncertain, NotConfirmed, SafeExhausted
from .live import Admission, Settings
from .allocation import MovementAllocator, options as movement_options, faster_free
from .receiver_history import receiver_snapshot, restore_receivers
from .receiver_capacity import AdaptiveSlots as PrioritySlots
from .receiver_policy import ReceiverBusy, ReceiverDeferred, ReceiverPolicy
from .command_history import record_successful_command


class SignalMatrix:
    def __init__(self, interval=300, *, clock=time.time):
        self.clock = clock
        self.set_interval(interval)
        self.samples = {}

    def set_interval(self, seconds):
        if type(seconds) is not int or not 60 <= seconds <= 86400:
            raise ValueError("Signal interval must be 60 through 86400 seconds")
        self.interval = seconds

    def remember(self, sid, source, rssi, at):
        if (
            type(rssi) not in (int, float)
            or not -127 <= rssi < 0
            or type(at) not in (int, float)
            or not 0 <= self.clock() - at <= self.max_age
        ):
            raise ValueError("Invalid or stale signal sample")
        self.samples[(sid, source)] = (int(rssi), at)

    @property
    def max_age(self):
        return 2 * self.interval

    def get(self, sid, source):
        sample = self.samples.get((sid, source))
        return sample if sample and 0 <= self.clock() - sample[1] <= self.max_age else None

    def export(self):
        # Preserve original observation timestamps; a restart does not freshen RSSI.
        return [
            {"shade_id": sid, "source": source, "rssi": value[0], "sample_at": value[1]}
            for (sid, source), value in sorted(self.samples.items())
            if self.get(sid, source)
        ]

    def restore(self, rows):
        for row in rows:
            try:
                self.remember(row["shade_id"], row["source"], row["rssi"], row["sample_at"])
            except (KeyError, TypeError, ValueError):
                continue


class RoutedTransport:
    def __init__(self, provider, inventory, signals, *, clock=time.time, changed=lambda: None,
                 observations_changed=lambda: None):
        self.provider, self.inventory, self.signals, self.clock = (
            provider,
            inventory,
            signals,
            clock,
        )
        self.policy = ReceiverPolicy(clock=clock, signal_interval=self.signals.interval)
        self.policy.sample = self.signals.get
        self.queues, self.statistics = {}, {}
        self._saved_limits = {}
        self.moving = set()
        self.cooldowns = self.policy.cooldowns
        self.observations_changed = observations_changed
        self.active = 0
        self.generation = 0
        self.changed = changed
        self.enabled = True
        self.pending = 0
        self.probe_task = None
        self.last_command_paths = {}
        self.read_authorize = None
        self.planner = Planner(self.policy, clock)
        self.gateway = None
        self.live = Settings()
        self.admission = Admission()
        self.allocator = MovementAllocator(self.policy)
        self.movement_log = deque(maxlen=self.policy.max_paths)
        self.settling = {}
        self.read_waiters = {}
        self.link_stats = {}

    @asynccontextmanager
    async def session(self, shade):
        yield RoutedSession(self, shade)

    def status(self):
        return {
            source: {
                **stats,
                "active": self.queues[source].active if source in self.queues else 0,
                "capacity": self.queues[source].capacity if source in self.queues else 1,
            }
            for source, stats in self.statistics.items()
        }

    def _candidate_rows(self, shade, *, movement=False, rail=None, correction=False):
        candidates = []
        for path in self.provider.paths(shade):
            if rail and rail not in path.get("move_rails", ("bottom", "top")):
                continue
            if correction and not path.get("atomic_correction", True):
                continue
            source = path['source']
            if not self.live.get(source+'/participating'):
                continue
            sample = self.signals.get(shade['id'], source)
            slots = self._gate(path)
            connector = path.get('connector')
            candidates.append({'source': source, 'rssi': sample[0] if sample else None,
                'sample_age': self.clock()-sample[1] if sample else None,
                 'available': slots.active < slots.capacity and (connector is None or connector.can_connect()),
                'queueable': slots.active > 0,
                'queue_seconds': self.planner.contention(source,slots.active) + slots.expected_wait(budget(self.policy,shade['id'],source,movement), movement=movement),
                'load': slots.active/slots.capacity if slots else 0, '_path': path})
        return candidates

    def trace_move(self, sid, rail, source, reason, phase, result, candidates, preferred=None):
        # Never store exception messages, command bytes or credentials.
        self.movement_log.append(dict(at=self.clock(), shade=sid, rail=rail,
            source=source, reason=reason, preferred=preferred, phase=phase, result=result,
            candidates=candidates))
        try:
            self.observations_changed()
        except Exception:
            _log.warning("Movement diagnostics could not be saved")

    def receiver_snapshot(self, wall):
        return receiver_snapshot(self, wall)

    def restore_receivers(self, saved, wall, motors, startup=None):
        restore_receivers(self, saved, wall, motors, startup)

    def _gate(self, path):
        source = path['source']
        config = self.inventory['receivers'].get(source, {'capacity':path.get('capacity',1)})
        capacity = min(config['capacity'],path.get('capacity',config['capacity']))
        gate = self.queues.get(source)
        if gate is None:
            gate = self.queues[source] = PrioritySlots(capacity)
            if source in self._saved_limits:
                row = self._saved_limits.pop(source)
                gate.resume(row, self.clock()-row["at"], self.policy.window)
        else:
            gate.configure(capacity)
        gate.set_health(self.policy.breaker.state(source))
        gate.ceiling = self.live.get(source+"/connections")
        gate.reassess(self.policy.window)
        return gate

    async def stop(self):
        self.enabled = False
        for event in self.read_waiters.values():
            event.set()
        if self.probe_task is not None and not self.probe_task.done():
            self.probe_task.cancel()
            try:
                await self.probe_task
            except asyncio.CancelledError:
                pass

    def _yield_one(self, gate=None):
        for event, owner in self.settling.items():
            if not event.is_set() and (gate is None or owner is gate):
                event.set()
                break

    async def _release_on_demand(self, slots, delay, sleep):
        # Also handle demand already queued before execute was acknowledged.
        if self.admission.moves or slots.waiting_moves:
            return True
        event = asyncio.Event()
        self.settling[event] = slots
        timer = asyncio.create_task(sleep(delay))
        signal = asyncio.create_task(event.wait())
        try:
            await asyncio.wait((timer, signal), return_when=asyncio.FIRST_COMPLETED)
            if timer.done():
                timer.result()
            return event.is_set()
        finally:
            del self.settling[event]
            timer.cancel()
            signal.cancel()
            await asyncio.gather(timer, signal, return_exceptions=True)

    def interrupt_read_wait(self, sid):
        event = self.read_waiters.get(sid)
        if event is not None:
            event.set()

    async def _wait_for_link(self, event, delay):
        try:
            async with asyncio.timeout(delay):
                await event.wait()
        except TimeoutError:
            return

    async def _read_with_recheck(self, shade, *args, **kwargs):
        sid = shade["id"]
        event = asyncio.Event()
        previous = self.read_waiters.get(sid)
        if previous is not None:
            previous.set()
        self.read_waiters[sid] = event
        attempted = set()
        try:
            async with self.admission.enter(False):
                try:
                    return await self._admitted(shade, "read", *args, _tried=attempted, **kwargs)
                except SafeExhausted:
                    pass
            if deferred_read(sid):
                raise SafeExhausted("Deferred read exhausted")
            selected = recovery_paths(sid, True)
            rows = [r for r in self._candidate_rows(shade)
                    if selected is None or r["source"] in selected]
            delay = self.policy.read_delay(rows, attempted, self.live.get("connect_ceiling_seconds"))
            limit = self.live.get("extra_attempts")
            if (delay is None or not self.enabled or event.is_set()
                    or (limit >= 0 and len(attempted) > limit)):
                raise SafeExhausted("No eligible receiver for position read")
            # No connection, slot or global permit is held during this wait.
            await self._wait_for_link(event, delay)
            async with self.admission.enter(False):
                if event.is_set() or not self.enabled:
                    raise SafeExhausted("Read recheck superseded")
                return await self._admitted(shade, "read", *args, _tried=attempted,
                                            _recheck=True, **kwargs)
        finally:
            if self.read_waiters.get(sid) is event:
                del self.read_waiters[sid]

    async def perform(self, shade, operation, *args, **kwargs):
        request = (next(_ids), count(1), time.monotonic())
        token = _request.set(request)
        outcome = "cancelled"
        try:
            result = await self._dispatch(shade, operation, *args, **kwargs)
            outcome = "ack" if isinstance(result, Acknowledged) else "measured"
            return result
        except Exception as error:
            outcome = type(error).__name__
            raise
        finally:
            _request.reset(token)
            _log.info("request=%s motor=%s op=%s rail=%s result=%s total=%.3f",
                      request[0], shade["id"], operation,
                      getattr(kwargs.get("authorize"), "continued", args or ("-",))[0],
                      outcome, time.monotonic() - request[2])

    async def _dispatch(self, shade, operation, *args, **kwargs):
        if operation == "read":
            if self.allocator.ready:
                await asyncio.sleep(0)
            return await self._read_with_recheck(shade, *args, **kwargs)
        if operation == "move" and self.admission.limit and self.admission.active >= self.admission.limit:
            self._yield_one()
        async with self.admission.enter(operation == "move"):
            result = await self._admitted(shade, operation, *args, **kwargs)
        if not isinstance(result, PendingPosition):
            return result

        # Outside both admission and receiver leases, and outside write fallback.
        # Caller still owns the motor lock and the original intent.
        async def fresh_position():
            kwargs["authorize"]()
            position = await self.perform(shade, "read")
            kwargs["authorize"]()
            return position

        try:
            measured = await result.verify(fresh_position)
        except NotConfirmed:
            self._record_move(shade["id"], result.source, args, result.started, {})
            raise
        self._record_move(shade["id"], result.source, args, result.started, measured)
        return measured

    async def _admitted(self, shade, operation, *args, **kwargs):
        self.pending += 1
        try:
            if self.probe_task is not None and not self.probe_task.done() and self.probe_task is not asyncio.current_task():
                self.probe_task.cancel()
                try:
                    await self.probe_task
                except asyncio.CancelledError:
                    pass
            auth = kwargs.get("authorize")
            gateway = (operation == "move" and args and args[0] == "bottom"
                       and self.gateway and getattr(auth, "motion", None) is not None)
            if (operation == "move" and args and getattr(auth, "background_verification", False)
                    and getattr(auth, "correction", None) is None):
                kwargs["_allocation"] = await self.allocator.join(
                    lambda: movement_options(self, shade, args[0], gateway,
                                             paired=getattr(auth, "paired_work", False)),
                    lambda: self.active > 0)
            if gateway:
                return await self._bottom(shade, *args, **kwargs)
            return await self._perform(shade, operation, *args, **kwargs)
        finally:
            self.pending -= 1

    def choices(self,shade,excluded=()):
        rows = self._candidate_rows(shade, movement=True, rail="bottom")
        bottom, top = self.planner.choices(shade["id"],rows,
            bool(self.live.get("gateway_enabled") and self.gateway and self.gateway.available(shade["id"])),shade["travel_seconds"],
            bool(self.gateway and self.gateway.lock.locked()),excluded)
        if getattr(self.provider, "bridges", None):
            top_rows = self._candidate_rows(shade, movement=True, rail="top")
            _, top = self.planner.choices(shade["id"], top_rows, False, shade["travel_seconds"], False, excluded)
        return bottom, top

    async def _bottom(self,shade,rail,target,pin,*,authorize,_allocation=None):
        sid = shade["id"]
        excluded = set()
        attempts = 1 + len(self._candidate_rows(shade))
        limit = self.live.get("extra_attempts")
        for _ in range(attempts if limit < 0 else min(attempts, limit + 1)):
            source,_ = self.choices(shade,excluded)
            if source is None:
                raise SafeExhausted("No available bottom route")
            preferred = source
            reason = "fallback" if excluded else "rank"
            if _allocation and not excluded and source == _allocation[0]:
                alternatives = movement_options(self, shade, rail, True)
                if any(opt.source == _allocation[1] and opt.free for opt in alternatives):
                    source = _allocation[1]
                    reason = "batch_capacity"
            excluded.add(source)
            if source!="gateway":
                # A selected bottom path used to be pinned until its queue
                # drained. Reconsider spare radios only before admission, keeping
                # the gateway comparison and the original retry budget.
                remaining = {r["source"] for r in self._candidate_rows(shade,movement=True,rail=rail)} - excluded
                while True:
                    try:
                        return await self._perform(shade,"move",rail,target,pin,authorize=authorize,
                                                   _only=source,_spare=remaining, _first=len(excluded) == 1,
                                                   _reason=reason, _preferred=preferred)
                    except ReceiverDeferred as change:
                        if not remaining or getattr(change,"destination",None) not in remaining:
                            raise
                        excluded.discard(source)
                        source = change.destination
                        reason = "shorter_queue"
                        remaining.remove(source)
                        excluded.add(source)
                    except SafeExhausted:
                        break
                continue
            started = self.clock()
            confirmed = False
            async with self.gateway.lock:
                if not self.live.get("gateway_enabled") or not self.gateway.available(sid):
                    continue
                authorize()
                sent = False
                try:
                    req = _request.get()
                    _log.info("request=%s motor=%s op=move rail=%s attempt=%s via=gateway queue=%.3f",
                              req[0] if req else "-", sid, rail, next(req[1]) if req else "-",
                              self.clock() - started)
                    send_started = time.monotonic()
                    if hasattr(self.gateway, "send_checked"):
                        await self.gateway.send_checked(sid, target, authorize)
                    else:
                        await self.gateway.send(sid,target)
                    sent = True
                    self.planner.acknowledge(sid, source, time.monotonic() - send_started)
                    if getattr(authorize, "background_verification", False):
                        record_successful_command(self.last_command_paths, sid, source, self.clock())
                        return Acknowledged(shade["travel_seconds"], source, started)
                    delay, previous = shade["travel_seconds"], None
                    for attempt in range(3):
                        await asyncio.sleep(delay)
                        authorize()
                        measured = await self._perform(shade, "read")
                        confirmed = at_target(measured, rail, target, shade.get("rails") == "dual")
                        if confirmed or type(measured.get(rail)) is not int:
                            return measured
                        distance = abs(target - measured[rail])
                        delay = settle_delay(shade["travel_seconds"], distance, previous, attempt)
                        if delay is None:
                            return measured
                        previous = distance
                except SafeExhausted as exc:
                    # Verification reads may themselves exhaust routes. Only a
                    # failure proven before sending can switch movement paths.
                    if sent:
                        raise DeliveryUncertain("Gateway verification unavailable") from exc
                    continue
                except Exception as exc:
                    raise DeliveryUncertain("Gateway movement unconfirmed") from exc
                finally:
                    self.trace_move(sid,rail,"gateway",reason,"gateway",
                                    "sent" if sent else "unconfirmed",[],preferred)
                    if not (sent and getattr(authorize, "background_verification", False)):
                        self.planner.observe(sid,rail,source,confirmed,self.clock()-started)
                    self.observations_changed()

        raise SafeExhausted("Bottom routes exhausted")

    async def _perform(self, shade, operation, *args, _endpoint=None, _full_open=None, **kwargs):
        sid = shade['id']
        selected = recovery_paths(sid, operation == "read")
        refresh = deferred_read(sid) if operation == "read" else None
        if refresh:
            # Re-rank after waiting for the motor lock and global admission.
            selected = {refresh()}
        allocation = kwargs.pop("_allocation", None)
        reason = kwargs.pop("_reason", "rank")
        preferred = kwargs.pop("_preferred", None)
        only = kwargs.pop("_only", None)
        first = kwargs.pop("_first", True)
        spare = kwargs.pop("_spare", None)
        exclude = kwargs.pop("_exclude", None)
        tried = kwargs.pop("_tried", set())
        recheck = kwargs.pop("_recheck", False)
        prior = frozenset(tried)
        rail = args[0] if operation == "move" and args else None
        correction = getattr(kwargs.get("authorize"), "correction", None) is not None
        provide = lambda: [row for row in self._candidate_rows(shade, movement=operation == "move",
                                                              rail=rail, correction=correction)
                           if row["source"] not in prior and (only is None or row["source"]==only) and row["source"] != exclude and (selected is None or row["source"] in selected)]
        attempts = 0
        limit = self.live.get("extra_attempts")
        for row in self.policy.attempts(sid, provide, read=operation == "read", allocation=allocation):
            path = row['_path']
            if not self.enabled:
                raise PermissionError("Candidate receiver routing is stopping")
            source = path["source"]
            slots = self._gate(path)
            stats = self.statistics.setdefault(
                source,
                {
                    "name": path.get("name", source),
                    "successes": 0,
                    "safe_failures": 0,
                    "uncertain_failures": 0,
                    "busy_deferrals": 0,
                },
            )
            session = None
            timings = path["_timings"] = {}
            concurrency = 1
            choices = []
            if operation == "move":
                try:
                    options_now = self._candidate_rows(shade, movement=True, rail=rail)
                    choices = [dict(source=r["source"], rssi=r.get("rssi"),
                        age=r.get("sample_age"), queue=r.get("queue_seconds"),
                        available=r.get("available"), selected=r["source"] == source) for r in
                        options_now]
                except Exception:
                    # Diagnostics must not strand an admitted session.
                    choices = []
            queued = started = time.monotonic()
            try:
                def reconsider():
                    if operation != "move" or correction:
                        return self.policy.should_defer(sid,source,row,provide)
                    if not row.get("_can_defer") or slots.active < slots.capacity:
                        return False
                    allowed = spare if spare is not None else row["_untried"] - {source}
                    if not allowed:
                        return False
                    dest = faster_free(self,shade,rail,source,allowed)
                    if dest is None:
                        return False
                    row["_redirect"] = dest
                    return True
                if operation == "move" and slots.active >= slots.capacity:
                    self._yield_one(slots)
                if refresh and (slots.active or slots.waiting_moves or self.admission.moves
                                or self.pending > 1):
                    continue
                prediction = None
                if operation == "move" and not correction:
                    prediction = self.allocator.predict(sid, source)
                async with slots.slot(movement=operation == "move", reconsider=reconsider,
                                      forecast=prediction) as lease:
                    if not self.live.get(source+"/participating") or not self.policy.dispatchable(row):
                        continue
                    if not self.enabled:
                        raise PermissionError("Candidate receiver routing is stopping")
                    if recheck:
                        limit = self.live.get("extra_attempts")
                        if attempts or (limit >= 0 and len(prior) > limit):
                            break
                    if limit >= 0 and attempts > limit:
                        break
                    attempts += 1
                    tried.add(source)
                    concurrency = slots.active
                    alternatives = operation == "move" and alternate(
                        self.policy, sid, source, self._candidate_rows(shade))
                    path["connect_timeout"] = budget(self.policy, sid, source, alternatives, load=concurrency)
                    if (operation == "move" and path.get("connector") is not None
                            and first and not correction and attempts == 1 and not prior
                            and limit != 0
                            and (only is None or spare)):
                        options = (r for r in self._candidate_rows(shade, movement=True, rail=rail)
                                   if r["source"] not in tried and r["source"] != exclude
                                   and (selected is None or r["source"] in selected)
                                   and (only is None or r["source"] in spare))
                        path["connect_timeout"] = movement_budget(
                            self.policy, sid, source, concurrency, path["connect_timeout"], options)
                    self._limit_timeout(path)
                    if operation == "read" and verifying(sid) and not recheck and (limit < 0 or attempts <= limit):
                        # Only this detached GET may use a shorter budget.
                        # Never leak it onto a provider's cached path object.
                        bound = verification_budget(self.policy, sid, source, concurrency,
                                                    (r for r in provide() if r["source"] not in tried),
                                                    progressing=getattr(verifying(sid), "status", None) == "progress")
                        if bound is not None:
                            path = dict(path, read_timeout=bound,
                                        connect_timeout=min(bound, path["connect_timeout"]))
                    self.active += 1
                    if operation == 'move':
                        self.moving.add(sid)
                    self.generation += 1
                    self.changed()
                    started = time.monotonic()
                    req = _request.get()
                    attempt = next(req[1]) if req else attempts
                    outcome = "cancelled"
                    try:
                        if operation == 'read' and self.read_authorize is not None:
                            self.read_authorize(shade)
                        if refresh:
                            claim_probe(self.policy, source)
                            refresh(claimed=True)
                        async with self.provider.open(path, shade) as session:
                            if operation == "move" and isinstance(session, GattSession):
                                session.allow_top_continuation = "top" in path.get("move_rails", ("bottom", "top"))
                                session.release_on_demand = lambda delay, sleep: self._release_on_demand(slots, delay, sleep)
                            if operation == "read" and isinstance(session, GattSession):
                                if _full_open is not None:
                                    result = await session.read_full_open(_full_open)
                                elif _endpoint is not None:
                                    result = await session.read_endpoint(_endpoint)
                                else:
                                    result = await session.read(*args, **kwargs)
                            else:
                                result = await getattr(session, operation)(*args, **kwargs)
                    except (PermissionError, ValueError, NotConfirmed, DeliveryUncertain, ReceiverBusy, asyncio.CancelledError) as exc:
                        outcome = type(exc).__name__
                        raise
                    except Exception as exc:
                        outcome = type(exc).__name__
                        if session is None or not getattr(session,'write_started',False):
                            lease.observe(False)
                        raise
                    else:
                        lease.observe(True)
                        outcome = ("read" if operation == "read" else
                                   "measured_skip" if not getattr(session, "write_started", True)
                                   else "sent")
                    finally:
                        continued = getattr(kwargs.get("authorize"), "continued", None)
                        if continued:
                            rail = continued[0]
                            args = (*continued, *args[2:])
                        if operation == "move":
                            why = ("verified_correction" if correction else "fallback" if attempts > 1
                                   else "batch_capacity" if row.get("_allocated") else
                                   "queue_rank" if reason == "rank" and any(
                                       r["queue"] for r in choices) else reason)
                            if (isinstance(session, GattSession) and outcome == "DeliveryUncertain"
                                    and getattr(session, "setup_interrupted", False)):
                                outcome = "pre_execute_disconnect"
                            self.trace_move(sid,rail,source,why,
                                getattr(session,"phase",timings.get("phase","connect")),outcome,
                                choices,preferred or (allocation[0] if allocation else None))
                        _log.info("request=%s motor=%s op=%s rail=%s attempt=%s via=%s queue=%.3f link=%.3f result=%s write_started=%s precheck=%.3f "
                                  "budget=%.3f load=%d peak=%d connect=%.3f session=%.3f cleanup=%.3f "
                                  "phase=%s cleanup_error=%s bottom_read=%.3f top_read=%.3f",
                                  req[0] if req else "-", sid, operation, rail, attempt, source,
                                  started - queued, time.monotonic() - started, outcome,
                                  getattr(session, "write_started", False),
                                  getattr(session, "precheck_seconds", 0.0),
                                  path["connect_timeout"], concurrency, lease.peak,
                                  timings.get("connect_seconds", -1.), timings.get("session_seconds", -1.),
                                  timings.get("cleanup_seconds", -1.),
                                  getattr(session, "phase", timings.get("phase", "unknown")),
                                  timings.get("cleanup_error", "none"),
                                  getattr(session, "rail_seconds", {}).get("bottom", -1.),
                                  getattr(session, "rail_seconds", {}).get("top", -1.))
                        self.active -= 1
                        if operation == 'move':
                            self.moving.discard(sid)
                        item = self.link_stats.setdefault(source, [0, 0, 0.0, 0])
                        if lease.outcome is not None:
                            item[0] += 1
                            item[1] += int(lease.outcome)
                        elapsed = timings.get("connect_seconds")
                        if isinstance(elapsed, (int, float)) and timings.get("connection_established"):
                            item[2] += elapsed
                            item[3] += 1
                        if self.live.get("diagnostic_logging"):
                            import logging
                            logging.getLogger(__name__).info(
                                "Graber %s active=%s completed=%s elapsed=%.2f",
                                operation, concurrency, lease.outcome, time.monotonic()-started)
                        self.changed()
            except NotConfirmed:
                self._record_move(sid,source,args,started,{})
                raise
            except (PermissionError, ValueError, asyncio.CancelledError):
                raise
            except VerificationPending:
                # The original lease is released. Only the read operation can
                # run across other paths after an acknowledged execute.
                if operation != "move":
                    raise
                record_successful_command(self.last_command_paths, sid, source, self.clock())
                stats["uncertain_failures"] += 1
                try:
                    result = await self._perform(shade, "read", _exclude=source)
                    self._record_move(sid,source,args,started,result)
                    return result
                except (SafeExhausted, ConnectionError):
                    raise VerificationPending("Command sent, verification pending") from None
            except DeliveryUncertain as failure:
                self._record_move(sid,source,args,started,{})
                if getattr(failure, "unexecuted_target", None) is not None or getattr(getattr(kwargs.get("authorize"), "motion", None), "started", None) is not None:
                    self.policy.failure(sid, source, load=concurrency, elapsed=time.monotonic() - started,
                                        read=False, connection_established=True)
                    self.observations_changed()
                stats["uncertain_failures"] += 1
                raise
            except ReceiverBusy as error:
                if operation == "move" and session is not None and getattr(session, "write_started", False):
                    stats["uncertain_failures"] += 1
                    raise DeliveryUncertain(
                        "Movement may have been sent; alternate receiver was not tried"
                    ) from None
                stats["busy_deferrals"] += 1
                if isinstance(error,ReceiverDeferred):
                    if spare is not None and session is None and row.get("_redirect") in spare:
                        error.destination = row["_redirect"]
                        raise
                    row['_deferred'] = True
                continue
            except Exception as error:
                if (
                    operation == "move"
                    and session is not None
                    and getattr(session, "write_started", False)
                ):
                    stats["uncertain_failures"] += 1
                    raise DeliveryUncertain(
                        "Movement may have been sent; alternate receiver was not tried"
                    ) from None
                if operation=="move":
                    self._record_move(sid,source,args,started,{})
                # Connection/read failed before a possibly effective write.
                stats["safe_failures"] += 1
                self.policy.failure(sid, source, load=concurrency, elapsed=time.monotonic() - started,
                                    setup_failure=operation == "move" and (
                                        timings.get("connect_failed") is True or
                                        isinstance(session, GattSession) and session.precheck_failed),
                                    connect_seconds=timings.get("connect_seconds"),
                                    read=operation == "read", timed_out=isinstance(error, TimeoutError),
                                    connection_established=timings.get("connection_established"))
                self.observations_changed()
                continue
            self.planner.link(source,concurrency,timings.get("connect_seconds"))
            stats["successes"] += 1
            if operation == "move":
                if isinstance(result, Acknowledged):
                    elapsed = time.monotonic() - started
                    if rail == "bottom" and getattr(session, "write_started", True):
                        self.planner.acknowledge(sid, source, elapsed)
                    if result.delay > 0:
                        self.allocator.observe(sid, source, elapsed, self.clock())
                    result = Acknowledged(result.delay, source, self.clock() - elapsed)
                elif isinstance(result, PendingPosition):
                    result.source, result.started = source, started
                elif getattr(session,"write_started",True):
                    self._record_move(sid,source,args,started,result)
                record_successful_command(self.last_command_paths, sid, source, self.clock())
            self.policy.success(sid, source, load=concurrency, fallback=len(tried) > 1, elapsed=time.monotonic() - started,
                                connect_seconds=timings.get("connect_seconds"), read=operation == "read",
                                connection_established=timings.get("connection_established", True))
            self.observations_changed()
            if operation == "read" and selected is None and (self.probe_task is None or self.probe_task.done()):
                self.probe_task = asyncio.create_task(self._idle_probe(shade))
            return result
        raise SafeExhausted("All available Bluetooth receivers failed safely")


    def record_verification(self, sid, rail, receipt, confirmed):
        if receipt.source is not None and receipt.started is not None:
            self.planner.observe(sid, rail, receipt.source, confirmed, max(0., self.clock() - receipt.started))
            self.observations_changed()

    def _record_move(self,sid,source,args,started,result):
        if len(args)>=2 and args[0] in ("bottom","top"):
            confirmed = isinstance(result,dict) and matches(result.get(args[0]),args[1])
            self.planner.observe(sid,args[0],source,confirmed,time.monotonic()-started)
            self.observations_changed()

    def schedule_verification(self):
        """Single low-priority opportunity even if no demand read can succeed."""
        if (not self.enabled or self.pending or self.active or not self.read_authorize
                or self.probe_task and not self.probe_task.done()):
            return
        breaker = self.policy.breaker
        from .path_reference import rank, signal
        due = [src for src in breaker.incidents.keys() | breaker.checks.keys() if breaker.verification_due(src)
               and self.live.get(src+"/participating")]
        def priority(src):
            if breaker.isolated(src):
                return (0, breaker.incidents[src]["due"], src)
            return (1, breaker.checks[src], src)
        for src in sorted(due, key=priority):
            if self.policy.outage(src) and not breaker.isolated(src):
                continue
            candidates = []
            for sid, shade in self.inventory["shades"].items():
                sample = self.signals.get(sid, src)
                if not sample or not signal(sample[0]) or not 0 <= self.clock()-sample[1] <= self.signals.interval:
                    continue
                try:
                    self.read_authorize(shade)
                except PermissionError:
                    continue
                # Prefer a motor another path has just read successfully.
                confirmed = any(other != src and motor == sid and won and
                                0 <= self.clock()-at <= self.policy.window
                                for at,other,motor,won in reversed(breaker.samples))
                if not breaker.isolated(src) and self.policy.remaining(sid, src):
                    continue
                score = rank(self.policy, sid, src, self.clock(), sample[0], confirmed)
                if not breaker.isolated(src) and not (confirmed or score[1]):
                    continue
                # Rotate away from a recent failed verification if another
                # known-good shade can independently check this receiver.
                past = self.policy.routes.get((sid, src), ())
                missed = (past and past[-1].get("probe") and not past[-1]["ok"]
                          and self.clock()-past[-1]["at"] < self.policy.window)
                candidates.append(((not bool(missed), *score), shade))
            for _, shade in sorted(candidates, key=lambda item:item[0], reverse=True):
                rows = self._candidate_rows(shade)
                if any(r["source"]==src and r["available"] and not r["load"] for r in rows):
                    self.probe_task = asyncio.create_task(self._probe_link(shade,rows,src))
                    return

    async def _idle_probe(self, shade):
        await asyncio.sleep(0)
        if not self.enabled or self.pending or self.active:
            return
        try:
            if self.read_authorize is not None:
                self.read_authorize(shade)
        except PermissionError:
            return
        rows = self._candidate_rows(shade)
        source = self.policy.probe_source(shade['id'], rows)
        if source is None:
            return
        if self.policy.breaker.isolated(source):
            return await self._probe_link(shade, rows, source)
        if self.policy.outage(source) is not None:
            self.policy.checking.add(source)
            try:
                return await self._probe_link(shade, rows, source)
            finally:
                self.policy.checking.discard(source)
        return await self._probe_link(shade, rows, source)

    def _count_probe(self, source, ok):
        item = self.link_stats.setdefault(source, [0, 0, 0.0, 0])
        item[0] += 1
        item[1] += int(ok)
        breaker = self.policy.breaker
        if not breaker.isolated(source):
            breaker.checks.pop(source, None)

    def _limit_timeout(self, path):
        cap = self.live.get("connect_ceiling_seconds")
        if cap:
            path["connect_timeout"] = min(path["connect_timeout"], cap)

    async def _probe_link(self, shade, rows, source, *, after_restart=False):
        breaker = self.policy.breaker
        if not breaker.isolated(source):
            return await self._probe_once(shade, rows, source)
        if source in self.policy.checking or not (after_restart or breaker.due(source)):
            return
        self.policy.checking.add(source)
        try:
            await self._probe_once(shade, rows, source, reserved=True)
        finally:
            self.policy.checking.discard(source)

    async def _probe_once(self, shade, rows, source, *, reserved=False):
        path = next(r['_path'] for r in rows if r['source'] == source)
        slots = self._gate(path)
        timings = path['_timings'] = {}
        path['connect_timeout'] = self.policy.connect_timeout(shade['id'], source, load=1)
        started = time.monotonic()
        try:
            async with self.admission.enter(False), slots.slot() as lease:
                if not self.live.get(source+"/participating"):
                    return
                if self.policy.breaker.isolated(source) and not reserved:
                    return
                self._limit_timeout(path)
                if not self.enabled or self.pending or self.active:
                    return
                try:
                    if self.read_authorize is not None:
                        self.read_authorize(shade)
                except PermissionError:
                    return
                self.active += 1
                try:
                    async with self.provider.open(path, shade) as session:
                        await session.read()
                except (PermissionError,ReceiverBusy,asyncio.CancelledError):
                    raise
                except Exception:
                    lease.observe(False)
                    raise
                else:
                    lease.observe(True)
                finally:
                    self.active -= 1
        except (asyncio.CancelledError, PermissionError):
            raise
        except ReceiverBusy:
            return
        except Exception as error:
            if not self.enabled:
                return
            self._count_probe(source, False)
            self.policy.failure(shade['id'], source, probe=True, elapsed=time.monotonic()-started,
                connect_seconds=timings.get('connect_seconds'), read=True, timed_out=isinstance(error, TimeoutError),
                connection_established=timings.get('connection_established'))
        else:
            self._count_probe(source, True)
            self.policy.success(shade['id'], source, probe=True, elapsed=time.monotonic()-started,
                connect_seconds=timings.get('connect_seconds'), read=True,
                connection_established=timings.get('connection_established', True))
        self.observations_changed()
        self.changed()


class RoutedSession:
    def __init__(self, router, shade):
        self.router, self.shade = router, shade

    async def read(self):
        return await self.router.perform(self.shade, "read")

    async def read_full_open(self, current):
        return await self.router.perform(self.shade, "read", _full_open=current)

    async def read_endpoint(self, proof):
        return await self.router.perform(self.shade, "read", _endpoint=proof)

    async def move(self, *args, **kwargs):
        return await self.router.perform(self.shade, "move", *args, **kwargs)
