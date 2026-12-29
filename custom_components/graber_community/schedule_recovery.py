"""Persistent schedule exceptions. Never submit movement or replay a command."""
import asyncio
import logging
import time
from copy import deepcopy

from .core.schedule import status

_LOG = logging.getLogger(__name__)


class ScheduleRecovery:
    def __init__(self, owner, controller, store, interval):
        self.owner = owner
        self.controller = controller
        self.store = store
        self.interval = interval
        self.pending = {}
        self.revisions = {}
        self.due = {}
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.unsub = None
        self.worker = None
        self.closed = False
        self.dismissed = set()

    def revision(self, sid):
        return self.controller.command_revisions.get(sid, 0)

    async def start(self):
        from homeassistant.components import persistent_notification as pn
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_state_change_event

        self.pending = await self.store.async_load() or {}
        for tag, record in self.pending.items():
            for sid in record["motors"]:
                self.revisions[tag, sid] = self.revision(sid)
                self.due[sid] = time.monotonic() + self.interval

        @callback
        def removed(kind, notifications):
            if kind == pn.UpdateType.REMOVED:
                for tag in notifications:
                    if tag in self.pending:
                        self.dismissed.add(tag)
                        self.wake.set()

        @callback
        def changed(event):
            self.wake.set()

        self.unsubscribe_notifications = pn.async_register_callback(self.owner.hass, removed)
        self.listen = lambda entities: async_track_state_change_event(
            self.owner.hass, entities, changed)
        self.worker = asyncio.create_task(self.run())

    async def stop(self):
        self.closed = True
        if self.worker:
            self.unsubscribe_notifications()
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        if self.unsub:
            self.unsub()
        async with self.lock:
            if self.pending:
                await self.store.async_save(self.pending)

    async def record(self, profile, failed, goals, started, relevant):
        async with self.lock:
            if self.closed or not relevant():
                return
            inventory = self.owner.inventory()
            tag = profile["notification"]
            motors = {}
            for sid, targets in goals.items():
                rails = {rail: failed[e] for rail,e in inventory.get(sid, {}).items()
                         if e in targets and e in failed}
                if rails:
                    motors[sid] = rails
                    self.revisions[tag, sid] = self.revision(sid)
                    self.due[sid] = time.monotonic() + self.interval
            if not motors:
                return
            self.dismissed.discard(tag)
            self.pending[tag] = {"motors": motors, "started": started,
                                 "title": profile["title"], "tag": tag}
            try:
                await self.store.async_save(self.pending)
            except Exception:
                _LOG.exception("Could not persist schedule exceptions. Keeping them in memory.")
            self.wake.set()
            return self.pending[tag]

    def remaining(self, record, inventory, now):
        missing = {}
        for sid, rails in record["motors"].items():
            if self.revisions.get((record["tag"], sid)) != self.revision(sid):
                continue
            for rail, target in rails.items():
                entity = inventory.get(sid, {}).get(rail)
                if not entity or status({entity:target}, self.owner.hass.states.get,
                                         record["started"], now) != "verified":
                    missing.setdefault(sid, {})[rail] = target
        return missing

    async def reconcile(self, restore=False):
        async with self.lock:
            if not self.pending:
                return
            inventory = self.owner.inventory()
            previous = deepcopy(self.pending)
            for tag, record in list(self.pending.items()):
                record["motors"] = self.remaining(record, inventory, time.time())
                if tag in self.dismissed or not record["motors"]:
                    del self.pending[tag]
            if self.pending != previous:
                await self.store.async_save(self.pending)
            for tag, old in previous.items():
                record = self.pending.get(tag)
                if not record:
                    if tag not in self.dismissed:
                        await self.owner.service("persistent_notification.dismiss",
                                                 {"notification_id": tag})
                    self.owner.hass.bus.async_fire("graber_schedule_alert_cleared",
                        {"notification_id":tag, "title":old["title"], "message":""})
                elif restore or record != old:
                    labels = []
                    for sid,rails in record["motors"].items():
                        for rail,target in rails.items():
                            entity = inventory.get(sid, {}).get(rail)
                            state = self.owner.hass.states.get(entity) if entity else None
                            name = state.attributes.get("friendly_name",entity) if state else rail
                            labels.append(f"{name} target {target}%")
                    msg = {"title":"Shade position not confirmed", "notification_id":tag,
                           "message":record["title"]+" — "+", ".join(labels)}
                    await self.owner.service("persistent_notification.create",msg)
                    if not restore:
                        self.owner.hass.bus.async_fire("graber_schedule_alert_updated",msg)
            self.dismissed.difference_update(set(previous)-set(self.pending))
            active = {s for rec in self.pending.values() for s in rec["motors"]}
            entities = {e for sid in active for e in inventory.get(sid, {}).values()}
            if self.unsub:
                self.unsub()
            self.unsub = self.listen(list(entities)) if entities else None
            for sid in set(self.due)-active:
                self.due.pop(sid)
            for tag,sid in list(self.revisions):
                if sid not in self.pending.get(tag, {}).get("motors", {}):
                    del self.revisions[tag,sid]

    async def poll(self):
        for sid, due in list(self.due.items()):
            if self.closed or self.owner.active or self.controller.mode != "control":
                return
            if time.monotonic() < due:
                continue
            owned = self.owner.inventory()
            if not any(tag not in self.dismissed and sid in self.remaining(rec,owned,time.time())
                       for tag,rec in self.pending.items()):
                continue
            self.due[sid] = time.monotonic()+self.interval
            if sid not in owned or any(
                    item and (item.state in ("opening","closing") or
                              item.attributes.get("position_pending"))
                    for item in (self.owner.hass.states.get(e) for e in owned[sid].values())):
                continue
            try:
                await self.controller.read(sid)
            except Exception:
                _LOG.warning("Schedule verification read failed. Retaining unresolved target.")
            self.wake.set()

    async def run(self):
        restore = True
        while not self.closed:
            self.wake.clear()
            try:
                await self.reconcile(restore)
                restore = False
                await self.poll()
                delay = max(1, min(self.due.values())-time.monotonic()) if self.due else None
                if self.controller.mode != "control":
                    delay = None
                await asyncio.wait_for(self.wake.wait(), delay)
            except TimeoutError:
                continue
            except Exception:
                _LOG.exception("Schedule verification tracker error")
                await asyncio.sleep(10)
