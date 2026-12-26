"""HA boundary for passive discovery, explicit operations and isolated storage."""

import asyncio
import time
from copy import deepcopy
from datetime import timedelta
from statistics import median

import probatio as vol
from homeassistant.components import bluetooth
from homeassistant.core import SupportsResponse, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from . import DOMAIN
from .core.dashboard import generate, reconcile
from .core.command_history import decode_command_paths
from .core.inventory import import_gateway, link, observe_ble, validate
from .core.routing import RoutedTransport, SignalMatrix
from .core.polling import poll_positions
from .core.proxy_health import ProxyHealthManager
from .ha.notifications import publish_alerts
from .ha.batch import register_batch
from .core.controller import POSITION_FRESH_SECONDS, POSITION_POLL_SECONDS, ShadeController
from .core.storage import InventoryStore
from .transport import HABluetoothProvider


class Manager:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.signal = f"{DOMAIN}_{entry.entry_id}_changed"
        self.store = InventoryStore(
            hass.config.path(".storage", f"{DOMAIN}.{entry.entry_id}.inventory.json")
        )
        self.lock = asyncio.Lock()
        self.sample_lock = asyncio.Lock()
        self.tasks = set()
        self.unsubscribes = []
        self.stopping = False
        self._last_seen_saved = {}

        self.sample_task = None
        self.position_poll_task = None
        self.sample_status = {"state": "not_run", "last_completed_at": None}

    async def start(self):
        self.inventory = await self.hass.async_add_executor_job(self.store.load)
        initial=self.entry.data.get("initial_inventory")
        if initial and not self.inventory["revision"] and not self.entry.data.get("migration_digest"):
            self.inventory=await self.hass.async_add_executor_job(
                lambda:self.store.save(validate(initial),expected_revision=0))
        self.sensor_bindings = self.entry.data.get("sensor_bindings", {})
        if self.sensor_bindings:
            from .core.gateway_telemetry import check_sensors
            check_sensors(self.sensor_bindings,er.async_get(self.hass),self.entry.entry_id,DOMAIN)
        self.rail_bindings = self.entry.data.get("rail_bindings", {})
        if self.rail_bindings:
            from .core.migration import check_registry
            check_registry(self.rail_bindings, self.inventory, er.async_get(self.hass),
                           self.entry.entry_id, DOMAIN)
        self.signals = SignalMatrix(self.entry.options.get("signal_interval_seconds", 300))
        self.signals.restore(
            [
                {
                    "shade_id": sid,
                    "source": key[7:],
                    "rssi": item["rssi"],
                    "sample_at": item["seen_at"],
                }
                for sid, shade in self.inventory["shades"].items()
                for key, item in shade["sources"].items()
                if key.startswith("signal:") and (not key.startswith("signal:bridge-")
                    or key[7:] in self.entry.data.get("network_bridges", {}))
            ]
        )
        self.provider = HABluetoothProvider(self.hass)
        self.bridges = {}
        if self.entry.data.get("network_bridges"):
            from homeassistant.helpers.aiohttp_client import async_get_clientsession
            from .transports.network import Bridge, NetworkProvider, HTTPS, validated
            session = async_get_clientsession(self.hass)
            for row in self.entry.data["network_bridges"].values():
                cfg = validated(row)
                bridge = Bridge(cfg, HTTPS(session, cfg))
                if self.entry.data.get("migration_digest") and row.get("history_source"):
                    bridge.source = row["history_source"]
                if bridge.source in self.bridges:
                    raise ValueError("Duplicate network bridge")
                self.bridges[bridge.source] = bridge
            self.provider = NetworkProvider(self.provider, self.bridges.values(),
                                            lambda: self.inventory, self.signals)
        self.router = RoutedTransport(
            self.provider, self.inventory, self.signals, changed=self.changed,
            observations_changed=self.save_observations,
        )
        self.health = ProxyHealthManager(self.router.policy.window, self.signals.interval)
        self.recovery = None
        if self.entry.options.get("automatic_proxy_recovery") is True:
            from .ha.proxy_recovery import Recovery
            self.recovery = Recovery(self)
            await self.recovery.load()
        self.observation_store = Store(self.hass, 1, f"graber_community.{self.entry.entry_id}.receiver_observations", atomic_writes=True)
        saved_observations = await self.observation_store.async_load()
        self.router.planner.restore(saved_observations,set(self.inventory["shades"]))
        if self.entry.options.get("gateway_covers"):
            from .gateway import Gateway
            self.router.gateway = Gateway(self.hass,self.entry.options["gateway_covers"])
        if self.entry.data.get("native_gateways"):
            from homeassistant.helpers.aiohttp_client import async_get_clientsession
            from .transports.native import Gateways
            self.router.gateway = Gateways(async_get_clientsession(self.hass),
                self.entry.data["native_gateways"], lambda: self.inventory, self.router.gateway)
        self.router.restore_receivers(saved_observations, time.time(), set(self.inventory["shades"]))
        self.router.last_command_paths = decode_command_paths((saved_observations if isinstance(saved_observations, dict) else {}).get("last_commands"), set(self.inventory["shades"]), time.time())
        self.runtime = ShadeController(
            self.inventory,
            self.router,
            self.entry.data.get("pins", {}),
            changed=self.changed,
            position_freshness_seconds=self.entry.options.get(
                "position_freshness_seconds", POSITION_FRESH_SECONDS
            ),
            always_validate_position=self.entry.options.get("always_validate_position", False),
            position_poll_seconds=self.entry.options.get("position_poll_seconds", POSITION_POLL_SECONDS),
        )
        from .core.targets import Targets
        if self.entry.options.get("mode") == "control":
            store = Store(self.hass, 1, f"{DOMAIN}.{self.entry.entry_id}.targets", atomic_writes=True)
            # Migration never starts old intents. A new controller starts idle.
            self.runtime.goals = Targets(self.runtime, store,
                lambda sid: self.runtime.command_revisions.get(sid, 0))
        self.runtime.travel_history.restore(
            (saved_observations or {}).get("travel") if isinstance(saved_observations, dict) else None,
            self.inventory["shades"], time.time())
        self.runtime.travel_history.changed = self.save_observations
        self.runtime.configure(
            self.entry.options.get("mode", "passive"),
            self.entry.options.get("allowlist", []),
        )
        for match in (
            {"local_name": "RRBZ_*", "connectable": False},
            {"service_uuid": "de8a5aac-a99b-c315-0c80-60b63a869124", "connectable": False},
        ):
            self.unsubscribes.append(
                bluetooth.async_register_callback(
                    self.hass, self.discovered, match, bluetooth.BluetoothScanningMode.PASSIVE
                )
            )
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=False):
            self.discovered(info, None)
        self.timer = async_track_time_interval(
            self.hass, self.scheduled_sample, timedelta(seconds=self.signals.interval)
        )
        from .ha.tuning import Controls
        self.controls = Controls(self)
        await self.controls.start()
        self.status_timer = async_track_time_interval(
            self.hass, self.observe_health, timedelta(seconds=60)
        )
        self.position_poll_seconds = self.entry.options.get(
            "position_poll_seconds", POSITION_POLL_SECONDS
        )
        if (
            type(self.position_poll_seconds) is not int
            or not 60 <= self.position_poll_seconds <= 86400
        ):
            raise ValueError("Position polling interval must be 60 through 86400 seconds")
        self.position_timer = async_track_time_interval(
            self.hass, self.scheduled_positions, timedelta(seconds=min(15, self.position_poll_seconds))
        )
        self.register_services()
        if self.bridges and self.runtime.mode != "passive":
            self.scheduled_sample(None)

    @callback
    def observe_health(self, _now):
        """Sample existing evidence on the existing status tick, without radio operations."""
        now = time.time()
        self.health.ingest(self.router.policy.history)
        latest = {}
        for (_, src), (_, stamp) in self.signals.samples.items():
            latest[src] = max(stamp, latest.get(src, 0))
        if self.recovery:
            for (_, src), (_, stamp) in self.recovery.fresh.items():
                latest[src] = max(stamp, latest.get(src, 0))
        for scanner in bluetooth.async_current_scanners(self.hass):
            source = scanner.source
            gate = self.router.queues.get(source)
            scanning = getattr(scanner, "scanning", None)
            # HA scanners may expose a monotonic detection timestamp.
            # Use the observed local signal timestamp otherwise.
            last = latest.get(source)
            detected = getattr(scanner, "last_detection", None)
            if type(detected) in (int, float) and 0 < detected <= time.monotonic():
                last = max(last or 0, now - (time.monotonic() - detected))
            age = getattr(scanner, "time_since_last_detection", None)
            if callable(age):
                seconds = age()
                if type(seconds) in (float, int) and 0 <= seconds < now:
                    last = max(last or 0, now - seconds)
            self.health.scanner(source, now, scanning, last,
                                busy=bool(gate and gate.active))
        for src, bridge in self.bridges.items():
            if self.runtime.mode != "passive" and self.settings.get(src+"/participating"):
                self.health.scanner(src, now, bridge.online, latest.get(src), busy=bool(bridge.active))
        self.health.evaluate(now)
        self.controls.notify()
        if (self.runtime.mode != "passive" and not self.stopping and not self.runtime.tasks
                and not self.lock.locked() and not self.sample_lock.locked()
                and (not self.position_poll_task or self.position_poll_task.done())
                and not any(g.holds or g.settle_until > now for g in self.runtime.cache_guards.values())):
            self.router.schedule_verification()
        if self.recovery and self.runtime.mode == "control":
            self.recovery.schedule()
        else:
            self.health.preview(now)
        self.changed()

    @callback
    def save_observations(self):
        self.observation_store.async_delay_save(lambda: dict(self.router.receiver_snapshot(time.time()), travel=self.runtime.travel_history.rows, moves=list(self.router.planner.events), last_commands=dict(self.router.last_command_paths)), 5)

    @callback
    def scheduled_positions(self, _now):
        """Background reads require enrollment and an explicitly enabled read mode."""
        if (
            self.stopping
            or self.runtime.mode == "passive"
            or self.position_poll_task is not None
            and not self.position_poll_task.done()
        ):
            return
        self.position_poll_task = self.entry.async_create_background_task(
            self.hass, self.poll_positions(), "Graber measured position polling"
        )
        self.tasks.add(self.position_poll_task)
        self.position_poll_task.add_done_callback(self.tasks.discard)

    async def poll_positions(self):
        await poll_positions(self.runtime)

    @callback
    def changed(self):
        async_dispatcher_send(self.hass, self.signal)
        if not hasattr(self, "runtime") or self.stopping:
            return
        publish_alerts(self.hass, self.entry.entry_id, self.inventory, self.runtime.alert_changes())

    @callback
    def discovered(self, info, _change):
        if self.stopping:
            return
        # Do not write flash for every advertisement; source evidence is sampled.
        key = (info.address, info.source)
        now = time.time()
        if now - self._last_seen_saved.get(key, 0) < 60:
            return
        self._last_seen_saved[key] = now
        task = self.entry.async_create_background_task(
            self.hass, self.observe(info, now), "Graber passive inventory observation"
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def observe(self, info, now):
        async with self.lock:
            doc, sid = observe_ble(
                self.inventory,
                mac=info.address,
                name=info.name or "",
                source=info.source,
                seen_at=now,
                rssi=info.rssi,
                service_uuids=info.service_uuids,
            )
            if sid:
                await self.commit(doc)
        if sid and self.recovery and self.runtime.mode == "control":
            self.recovery.advertisement(sid, info.source, info.rssi, now)

    async def commit(self, doc):
        """Caller holds the async lock; the store also protects cross-process writes."""
        validate(doc)
        future = self.hass.async_add_executor_job(
            lambda: self.store.save(doc, expected_revision=self.inventory["revision"])
        )
        cancelled = False
        try:
            saved = await asyncio.shield(future)
        except asyncio.CancelledError:
            # Once a disk transaction has started, finish it and synchronize
            # memory before propagating unload cancellation. Never launch a
            # second writer against an unknown committed revision.
            saved = await future
            cancelled = True
        doc = saved
        self.inventory = self.runtime.inventory = doc
        self.router.inventory = doc
        self.changed()
        if cancelled:
            raise asyncio.CancelledError()

    @callback
    def scheduled_sample(self, _now):
        if not self.stopping and (self.sample_task is None or self.sample_task.done()):
            self.sample_task = self.entry.async_create_background_task(
                self.hass, self.sample(), "Graber signal sampling"
            )
            self.tasks.add(self.sample_task)
            self.sample_task.add_done_callback(self.tasks.discard)

    async def sample(self):
        # Configuration, service and timer requests share one listening window.
        async with self.sample_lock:
            if self.stopping:
                return self.proxy_status()
            return await self._sample()

    async def _sample(self):
        """Listen to fresh advertisements only. Do not connect, ping or move motors."""
        samples, unsubs = {}, []
        network_task = None
        interrupted = False
        self.sample_status["state"] = "sampling"
        self.changed()

        def receive(sid, info):
            if self.stopping:
                return
            if type(info.rssi) is int and -127 <= info.rssi < 0:
                samples.setdefault((sid, info.source), []).append((info.rssi, time.time()))

        try:
            if getattr(self, "bridges", None) and self.runtime.mode != "passive":
                network_task = asyncio.create_task(self.provider.sample(
                    lambda source: self.settings.get(source+"/participating")))
            for sid, shade in self.inventory["shades"].items():
                if shade["ble_address"]:

                    def callback_for(info, _sid=sid):
                        receive(_sid, info)

                    unsubs.append(
                        bluetooth.async_register_advertisement_callback(
                            self.hass, callback_for, shade["ble_address"]
                        )
                    )
            for _ in range(self.entry.options.get("signal_window_seconds", 20) * 2):
                await asyncio.sleep(0.5)
                if self.stopping:
                    interrupted = True
                    break
            if network_task and not interrupted:
                samples.update(await network_task)
        finally:
            if network_task and not network_task.done():
                network_task.cancel()
                await asyncio.gather(network_task, return_exceptions=True)
            for unsubscribe in unsubs:
                unsubscribe()
        if interrupted:
            self.sample_status["state"] = "stopped"
        else:
            async with self.lock:
                doc = deepcopy(self.inventory)
                for (sid, source), values in samples.items():
                    signal, at = (
                        int(median(v[0] for v in values)),
                        max(v[1] for v in values),
                    )
                    if sid not in doc["shades"] or not 0 <= time.time() - at <= self.signals.max_age:
                        continue
                    self.signals.remember(sid, source, signal, at)
                    doc["shades"][sid]["sources"][f"signal:{source}"] = {
                        "rssi": signal,
                        "seen_at": at,
                    }
                if samples:
                    await self.commit(doc)
            self.sample_status = {
                "state": "completed",
                "last_completed_at": time.time(),
                "sample_pairs": len(samples),
            }
        self.changed()
        return self.proxy_status()

    def _matrix(self,receivers,choices):
        motors = []
        for sid,shade in self.inventory["shades"].items():
            try:
                self.runtime.authorize(sid,movement=True)
            except PermissionError:
                choice = (None,None)
            else:
                choice = self.router.choices(shade) if choices is None else choices.get(sid,(None,None))
            motors.append((sid,shade["name"],shade["rails"]=="dual",
                           bool(self.settings.get("gateway_enabled") and self.router.gateway and self.router.gateway.available(sid)),choice))
        return self.router.planner.matrix(motors,{k:v["name"] for k,v in receivers.items()},
            {(r["shade_id"],r["source"]):(r["rssi"],r["sample_at"]) for r in self.signals.export()})

    def proxy_status(self,choices=None):
        receivers = {
            scanner.source: {
                "name": scanner.name or scanner.source,
                "connected_to_ha": True,
            }
            for scanner in bluetooth.async_current_scanners(self.hass)
        }
        for source, bridge in getattr(self, "bridges", {}).items():
            receivers[source] = {"name": bridge.name, "connected_to_ha": bridge.online,
                                 "transport_status": getattr(bridge, "link_state", "unverified"),
                                 "last_check": getattr(bridge, "last_check", 0),
                                 "last_error": getattr(bridge, "last_error", None),
                                 "capacity": bridge.capacity}
        for source, item in self.router.status().items():
            receivers.setdefault(source, {"name": item["name"], "connected_to_ha": False}).update(
                item
            )
        for _sid, source in self.signals.samples:
            if source.startswith("bridge-") and source not in getattr(self, "bridges", {}):
                continue
            receivers.setdefault(source, {"name": source, "connected_to_ha": False})
        for source, item in receivers.items():
            item.setdefault(
                "capacity",
                self.inventory["receivers"].get(source, {}).get("capacity", 1),
            )
        return {
            "routing_matrix": self._matrix(receivers,choices),
            "interval_seconds": self.signals.interval,
            "window_seconds": self.entry.options.get("signal_window_seconds", 20),
            "sampling": dict(self.sample_status),
            "receivers": receivers,
            "samples": self.signals.export(),
            "last_command_paths": {sid: dict(row) for sid, row in self.router.last_command_paths.items()},
            "shade_names": {sid: shade["name"] for sid, shade in self.inventory["shades"].items()},
        }

    async def stop(self):
        self.stopping = True
        if hasattr(self,"schedules"):
            await self.schedules.stop()
        if self.controls.handle:
            self.controls.handle.cancel()
        if self.runtime.goals:
            await self.runtime.goals.stop()
        await self.router.stop()
        await self.runtime.stop()
        for unsubscribe in self.unsubscribes:
            unsubscribe()
        self.timer()
        self.status_timer()
        self.position_timer()
        # Finish inventory transactions; cancelling executor work could commit
        # disk bytes without updating the in-memory revision.
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        for name in (
            "refresh",
            "import_gateway",
            "link_identities",
            "generate_dashboard",
            "group_position",
            "set_positions",
            "sample_signals",
        ):
            self.hass.services.async_remove(DOMAIN, name)

    def entity_map(self):
        registry = er.async_get(self.hass)
        result = {}
        for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
            if entity.domain != "cover" or entity.disabled_by is not None:
                continue
            # Unique ID format is ours, based on the stable inventory key.
            sid, rail = entity.unique_id.rsplit(":", 1)
            result.setdefault(sid, {})[rail] = entity.entity_id
        return result

    def metadata(self):
        """Resolve existing HA areas/floors/labels without copying their registries."""
        devices, areas, floors, labels = (
            dr.async_get(self.hass),
            ar.async_get(self.hass),
            fr.async_get(self.hass),
            lr.async_get(self.hass),
        )
        result = {}
        for device in dr.async_entries_for_config_entry(devices, self.entry.entry_id):
            sid = next(
                (value for domain, value in device.identifiers if domain == DOMAIN),
                None,
            )
            if not sid:
                continue
            area = areas.async_get_area(device.area_id) if device.area_id else None
            floor = floors.async_get_floor(area.floor_id) if area and area.floor_id else None
            assigned_labels = set(device.labels) | (set(area.labels) if area else set())
            metadata = {}
            if getattr(device, "name_by_user", None):
                metadata["display_name"] = device.name_by_user
            if area:
                metadata["room"] = area.name
            if area:
                metadata["floor"] = floor.name if floor else ""
            if area or assigned_labels:
                metadata["zones"] = sorted(
                    label.name for lid in assigned_labels if (label := labels.async_get_label(lid))
                )
            result[sid] = metadata
        return result

    def dashboard_document(self, controls=False, *, saved=None):
        registry = er.async_get(self.hass)
        status_entity = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry.entry_id}:proxy_status"
        )
        meta = self.metadata()
        for sid,shade in self.inventory["shades"].items():
            refs = shade["gateway_ids"]
            if len(refs)==1 and refs[0] in getattr(self,"battery_keys",{}):
                eid = registry.async_get_entity_id("sensor",DOMAIN,"gateway:"+self.battery_keys[refs[0]])
                if eid:
                    meta.setdefault(sid,{})["battery"] = eid
        doc, omitted = generate(
            self.inventory, self.entity_map(), metadata=meta,
            controls=controls,
            status_entity=status_entity, entry_id=self.entry.entry_id,
        )
        from .ha.tuning import keys, kind
        cards = [{"type":"markdown", "content":
            "Set **Trial hours** before one change. Zero saves permanently. "
            "Zero limits use automatic capacity and timeout. −1 extra attempts uses all safe alternatives. "
            "Recovery requires installation permission. Refresh the generated view after adding proxies."}]
        groups = {}
        for key in keys(self):
            eid = registry.async_get_entity_id(kind(key), DOMAIN, f"{self.entry.entry_id}:tuning:{key}")
            if eid:
                groups.setdefault(key.rpartition("/")[0], []).append(eid)
        for src, entities in groups.items():
            cards.append({"type":"entities","title":self.controls.sources.get(src,"Live settings"),
                          "show_header_toggle":False,"entities":entities})
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{self.entry.entry_id}:tuning_status")
        if status:
            cards.append({"type":"entities","entities":[status]})
            cards.append({"type":"markdown","content":
                "{% set t = state_attr('" + status + "', 'trial') %}"
                "{% if t %}**Active trial** {{ t.key | e }} until {{ t.until | timestamp_local }}{% endif %}"
                "{% set p = state_attr('" + status + "', 'previous_trial') %}"
                "{% if p and p.comparison %}\n**Prior session baseline / trial** "
                "{{ p.comparison.before.success_percent }}% / {{ p.comparison.during.success_percent }}% "
                "({{ p.comparison.before.attempts }} / {{ p.comparison.during.attempts }} attempts)"
                "{% elif p %}\nTrial interrupted. Comparison unavailable.{% endif %}"})
            cards.append({"type":"markdown","content":
                "{% set rows = state_attr('" + status + "', 'receivers') or {} %}"+
                "\n| Proxy | Circuit | Capacity | Active | Successes / attempts | Mean link (s) |\n|---|---|---|---|---|---|"+
                "{% for r in rows.values() %}\n| {{ r.name | e }} | {{ r.circuit }} | {{ r.effective }} / {{ r.discovered or '—' }} | {{ r.active }} | {{ r.successes }} / {{ r.attempts }} | {{ r.mean_connect_seconds or '—' }} |{% endfor %}"})
        doc["views"].append({"title":"Proxy Recovery","path":"recovery","type":"masonry",
                             "icon":"mdi:bluetooth-connect","cards":cards})
        # A response only: this service does not save/replace any dashboard.
        if saved and any(isinstance(v, dict) and v.get("graber_floor")
                         for v in saved.get("views", [])):
            doc = reconcile(doc, saved)
        return {"dashboard": doc, "omitted_shade_ids": omitted}

    def register_services(self):
        check_permissions = register_batch(self, DOMAIN)
        from .schedules import Schedules
        def dispatch(rows,call):
            c=self.runtime
            keys=[r["shade_id"] for r in rows]
            travel={k:max(1.,float(c.inventory['shades'][k]['travel_seconds'])) for k in keys}
            revisions={}
            async def primary(batch):
                revisions.update((k, c.command_revisions.get(k,0)+1) for k in keys)
                return await c.submit(batch)
            def current(k):
                return not self.stopping and c.command_revisions.get(k,0)==revisions.get(k)
            return primary,current,travel
        self.schedules=Schedules(self.hass,DOMAIN,self.entity_map,dispatch,
                                 profiles=self.entry.data.get("routine_profiles"))
        self.schedules.register()
        async def refresh(call):
            await self.runtime.read(call.data["shade_id"])

        async def gateway(call):
            async with self.lock:
                await self.commit(
                    import_gateway(
                        self.inventory,
                        call.data["snapshot"],
                        gateway_id=call.data["gateway_id"],
                        seen_at=time.time(),
                    )
                )

        async def associate(call):
            async with self.lock:
                await self.commit(
                    link(
                        self.inventory,
                        call.data["keep_id"],
                        call.data["other_id"],
                        confirmed=call.data["confirmed"],
                    )
                )

        async def dashboard(call):
            panel = getattr(self, "managed_panel", None)
            saved = await panel[1].saved_layout() if panel else None
            return self.dashboard_document(call.data.get("controls", False), saved=saved)

        async def group(call):
            await check_permissions(call, [{"shade_id": sid, call.data["rail"]: call.data["position"]}
                                           for sid in call.data["shade_ids"]])
            return await self.runtime.group(
                call.data["shade_ids"], call.data["rail"], call.data["position"]
            )

        async def sample_signals(call):
            if self.sample_task is not None and not self.sample_task.done():
                return await asyncio.shield(self.sample_task)
            self.scheduled_sample(None)
            return await asyncio.shield(self.sample_task)

        self.hass.services.async_register(
            DOMAIN,
            "refresh",
            refresh,
            schema=vol.Schema({vol.Required("shade_id"): str}),
        )
        self.hass.services.async_register(
            DOMAIN,
            "import_gateway",
            gateway,
            schema=vol.Schema({vol.Required("gateway_id"): str, vol.Required("snapshot"): dict}),
        )
        self.hass.services.async_register(
            DOMAIN,
            "link_identities",
            associate,
            schema=vol.Schema(
                {
                    vol.Required("keep_id"): str,
                    vol.Required("other_id"): str,
                    vol.Required("confirmed"): bool,
                }
            ),
        )
        self.hass.services.async_register(
            DOMAIN,
            "generate_dashboard",
            dashboard,
            schema=vol.Schema({vol.Optional("controls", default=False): bool}),
            supports_response=SupportsResponse.ONLY,
        )
        self.hass.services.async_register(
            DOMAIN,
            "group_position",
            group,
            schema=vol.Schema(
                {
                    vol.Required("shade_ids"): [str],
                    vol.Required("rail"): vol.In(["bottom", "top"]),
                    vol.Required("position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
                }
            ),
            supports_response=SupportsResponse.ONLY,
        )
        self.hass.services.async_register(
            DOMAIN,
            "sample_signals",
            sample_signals,
            schema=vol.Schema({}),
            supports_response=SupportsResponse.ONLY,
        )
