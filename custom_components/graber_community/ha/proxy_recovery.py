"""Opt-in, single-flight receiver maintenance. No shade control services."""
import asyncio
import logging
import time

from homeassistant.components import bluetooth, persistent_notification
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store

from ..core.proxy_recovery import choose, choose_radio, progress, restart_button

_LOG = logging.getLogger(__name__)


def waiting(runtime):
    """Only known pre-write failures can wait across maintenance."""
    now = time.time()
    return {sid for sid, intent in runtime.intents.items()
            if intent.targets and intent.expires > now and getattr(intent, "safe", False)}


def idle(manager):
    router, runtime = manager.router, manager.runtime
    safe = waiting(runtime)
    return (not manager.stopping and runtime.mode == "control" and not runtime.stopped
            and not router.active and not router.pending and not runtime.tasks
            and not manager.lock.locked() and not manager.sample_lock.locked()
            and all(t is None or t.done() for t in (router.probe_task, manager.position_poll_task))
            and not any(lock.locked() for lock in runtime.locks.values())
            and not any(g.holds or g.settle_until > time.time()
                        for g in getattr(runtime, "cache_guards", {}).values())
            and not any(state.get("pending") and sid not in safe
                        for sid, state in runtime.states.items())
            and not any(intent.targets and intent.expires > time.time() and sid not in safe
                        for sid, intent in runtime.intents.items())
            and not any(gate.active for gate in router.queues.values()))


def free(scanner):
    getter = getattr(scanner, "get_allocations", None)
    allocation = getter() if callable(getter) else None
    return bool(allocation and allocation.slots > 0 and allocation.free == allocation.slots
                and not allocation.allocated)


def bindings(hass, *, radio=False):
    devices, registry = dr.async_get(hass), er.async_get(hass)
    bindings = {}
    for scanner in bluetooth.async_current_scanners(hass):
        if not free(scanner):
            continue
        dev = devices.async_get_device(connections={(dr.CONNECTION_BLUETOOTH, scanner.source)})
        if not dev or not dev.via_device_id:
            continue
        parent = devices.async_get(dev.via_device_id)
        if not parent or parent.disabled_by is not None:
            continue
        entities = er.async_entries_for_device(registry, parent.id)
        # A deliberately paused scanner must stay paused.
        if any(e.entity_id.startswith("switch.") and
               (e.original_name or "").strip().casefold() in {"scanning", "bluetooth scanning"}
               and not hass.states.is_state(e.entity_id, "on") for e in entities):
            continue
        button = restart_button(entities, parent.id, radio=radio)
        state = hass.states.get(button) if button else None
        if state is not None and state.state != "unavailable":
            bindings[scanner.source] = button
    return {s: b for s, b in bindings.items() if list(bindings.values()).count(b) == 1}


class Recovery:
    def __init__(self, manager):
        self.m = manager
        self.started = time.time()
        self.store = Store(manager.hass, 1, f"graber_community.{manager.entry.entry_id}.recovery",
                           atomic_writes=True)
        self.ledger = {}
        self.task = None
        self.unsupported = set()
        self.fresh = {}

    def advertisement(self, sid, source, rssi, stamp):
        """Wake verification on fresh inventory evidence without changing RSSI polling."""
        item = self.ledger.get(source)
        if (not item or not item.get("accepted") or item.get("verified") or item.get("probed")
                or self.m.stopping or not 0 < stamp-item["sent"] < self.m.health.window
                or type(rssi) not in (int, float) or not -127 <= rssi < 0):
            return
        self.fresh[sid, source] = (rssi, stamp)
        if idle(self.m):
            self.refresh()

    async def load(self):
        self.ledger = await self.store.async_load() or {}

    def schedule(self):
        if self.m.stopping or (self.task and not self.task.done()):
            return
        self.task = self.m.hass.async_create_task(self.tick(), "Graber receiver health")
        self.m.tasks.add(self.task)
        self.task.add_done_callback(self.m.tasks.discard)

    async def tick(self):
        try:
            await self.run()
        except Exception:
            _LOG.exception("Receiver recovery paused after a maintenance error")

    def alert(self, src, state):
        tag = f"{self.m.entry.entry_id}_proxy_{src}"
        if state == "inspect":
            persistent_notification.async_create(self.m.hass,
                f"Receiver {src} has no verified recovery. Check its scanner and Bluetooth connection.",
                title="Check Bluetooth proxy", notification_id=tag)
        elif state == "verified":
            persistent_notification.async_dismiss(self.m.hass, tag)

    async def run(self):
        m = self.m
        from .tuning import allowed
        now = time.time()
        for row in m.health.report.values():
            row["mode"] = "automatic"
        for src, item in self.ledger.items():
            if src in m.health.report:
                m.health.report[src]["recovery"] = "verified" if item.get("verified") else "pending"
            if item.get("verified"):
                continue
            state = progress(m.health, src, item, now)
            if src in m.health.report:
                m.health.report[src]["recovery"] = state
            if state == "verified":
                self.fresh = {k:v for k,v in self.fresh.items() if k[1] != src}
                _LOG.info("Proxy recovery verified by a read on the affected receiver")
                self.alert(src, state)
                await self.store.async_save(self.ledger)
                if waiting(m.runtime) and idle(m):
                    # Existing controller measures and revalidates token, settlement
                    # and target. Maintenance never dispatches a movement.
                    for sid in waiting(m.runtime):
                        plan = m.runtime.background.get(sid)
                        if plan and not plan.busy:
                            plan.retry_at = plan.next_at = plan.clock()
                    m.scheduled_positions(None)
                    return
            elif state == "inspect" and not item.get("alerted"):
                self.alert(src, state)
                item["alerted"] = True
                await self.store.async_save(self.ledger)
            elif state == "probe" and allowed(m,src) and idle(m):
                if await self.verify(src, item):
                    return
        if not idle(m):
            return
        # Recheck fresh evidence and hardware ownership after every await.
        # Only receivers with observed shade traffic in this installation.
        participants = set(m.health.events) | {src for _, src in m.signals.samples}
        participants = {s for s in participants if allowed(m,s)}
        controls = {s:b for s,b in bindings(m.hass).items() if s in participants}
        src = choose(m.health, self.ledger, time.time(), self.started, controls)
        # Diagnose capability gaps separately from a busy receiver.
        for source, status in m.health.report.items():
            if "recovery" not in status and status["review"].startswith("inspect") and source not in controls:
                status["recovery"] = "no_idle_restart_control"
                if (source in participants and source not in self.unsupported
                        and choose(m.health, self.ledger, time.time(), self.started, {source})):
                    _LOG.warning("Proxy %s needs review, no idle normal restart control available", source)
                    self.unsupported.add(source)
            elif source in controls or status["review"] == "none":
                self.unsupported.discard(source)
        radio = False
        if m.entry.options.get("automatic_radio_recovery") is True:
            extra = bindings(m.hass, radio=True)
            escalation = choose_radio(m.health, self.ledger, time.time(), self.started,
                                      controls.keys() & extra.keys())
            if escalation is not None:
                src, controls, radio = escalation, extra, True
        if src is None:
            return
        button = controls[src]
        previous = dict(self.ledger)
        item = {"sent": time.time()}
        if radio:
            item.update(radio=True, bridge_sent=previous[src]["sent"])
        self.ledger[src] = item
        # A crash or ambiguous service timeout must never replay this restart.
        await self.store.async_save(self.ledger)
        if idle(m):
            m.health.ingest(m.router.policy.history)
            m.health.evaluate(time.time())
            for row in m.health.report.values():
                row["mode"] = "automatic"
            scanner = next((s for s in bluetooth.async_current_scanners(m.hass)
                            if s.source == src), None)
            current = bindings(m.hass, radio=radio)
            decide = choose_radio if radio else choose
            if (allowed(m,src) and scanner and scanner.scanning is m.health.scans[src]
                    and (not radio or src in bindings(m.hass))
                    and current.get(src) == button and decide(
                    m.health, previous, time.time(), self.started, current.keys() & participants) == src):
                _LOG.warning("Requesting one recovery through %s after sustained proxy failure", button)
                try:
                    async with asyncio.timeout(m.health.cadence):
                        await m.hass.services.async_call("button", "press",
                            {"entity_id": button}, blocking=True)
                except Exception:
                    item["error"] = item["alerted"] = True
                    self.alert(src, "inspect")
                else:
                    item["accepted"] = True
                await self.store.async_save(self.ledger)
                return
        self.ledger = previous
        await self.store.async_save(previous)

    async def verify(self, src, item):
        m = self.m
        candidates = []
        for sid, shade in m.inventory["shades"].items():
            try:
                m.runtime.authorize(sid)
            except PermissionError:
                continue
            sample = max((s for s in (m.signals.get(sid, src), self.fresh.get((sid, src))) if s),
                         key=lambda s: s[1], default=None)
            if (sample and sample[1] > item["sent"]
                    and 0 <= time.time()-sample[1] <= m.health.cadence):
                candidates.append((sample[0], shade))
        for _, shade in sorted(candidates, key=lambda pair: pair[0], reverse=True):
            rows = m.router._candidate_rows(shade)
            if not any(r["source"] == src and r["available"] for r in rows):
                continue
            if idle(m) and any(s.source == src and free(s) and s.scanning
                               for s in bluetooth.async_current_scanners(m.hass)):
                # Same low-priority read as ordinary probes. Demand cancels it.
                item["probed"] = True
                breaker = getattr(m.router.policy, "breaker", None)
                kwargs = {"after_restart": True} if breaker and breaker.isolated(src) else {}
                m.router.probe_task = asyncio.create_task(m.router._probe_link(shade, rows, src, **kwargs))
                m.router.probe_task.add_done_callback(self.probe_done)
                await self.store.async_save(self.ledger)
            return True
        return False


    def probe_done(self, task):
        """Re-evaluate immediately after a directed read, even between status ticks."""
        if not task.cancelled() and not self.m.stopping:
            if task.exception() is not None:
                _LOG.warning("Directed receiver verification failed")
                return
            if self.task and not self.task.done():
                self.task.add_done_callback(lambda _: self.refresh())
            else:
                self.refresh()

    def refresh(self):
        if not self.m.stopping:
            self.m.observe_health(None)
