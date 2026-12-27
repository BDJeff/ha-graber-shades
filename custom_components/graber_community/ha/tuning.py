"""Live operator overrides isolated from the entry options and inventory."""
import asyncio

from datetime import timedelta

from ..core.live import Settings, PROXY, SYSTEM


def allowed(manager, src):
    settings = getattr(manager, "settings", None)
    return (settings is None or
            (settings.get(src+"/participating") and settings.get(src+"/allow_recovery")))


class Controls:
    def __init__(self, manager):
        self.m = manager
        self.live = Settings(manager.runtime.position_poll_seconds, manager.signals.interval)
        from homeassistant.helpers.storage import Store
        self.store = Store(manager.hass, 1, "graber_community."+manager.entry.entry_id+".tuning",
                           atomic_writes=True)
        self.lock = asyncio.Lock()
        self.signal = manager.signal+"_settings"
        self.sources = {}

    async def start(self):
        data = await self.store.async_load()
        if data:
            self.live.load(data)
        self.m.settings = self.m.runtime.live = self.m.router.live = self.live
        self.apply()

    def notify(self):
        from homeassistant.helpers.dispatcher import async_dispatcher_send
        async_dispatcher_send(self.m.hass, self.signal)

    def discover(self):
        from homeassistant.components import bluetooth
        for scanner in bluetooth.async_current_scanners(self.m.hass):
            if getattr(scanner,"connector",None) is not None:
                self.sources[scanner.source] = scanner.name or scanner.source
        for src, bridge in getattr(self.m, "bridges", {}).items():
            self.sources[src] = bridge.name
        for src, row in self.m.inventory["receivers"].items():
            self.sources.setdefault(src, row.get("name") or src)
        for (_, src) in self.m.signals.samples:
            self.sources.setdefault(src, src)
        for src, row in self.m.router.statistics.items():
            self.sources.setdefault(src, row.get("name") or src)
        return self.sources

    def report(self):
        result = dict(recent_changes=self.live.data["history"][-10:],
                      active=self.m.router.admission.active)
        rows = {}
        for src, name in self.discover().items():
            gate = self.m.router.queues.get(src)
            count, ok, seconds, links = self.m.router.link_stats.get(src, (0,0,0,0))
            rows[src] = dict(name=name, circuit=self.m.router.policy.breaker.state(src), discovered=gate.advertised if gate else None,
                             configured=self.live.get(src+"/connections"),
                             learned=gate.learned if gate else None,
                             effective=gate.capacity if gate and self.live.get(src+"/participating") else 0,
                             active=gate.active if gate else 0, attempts=count, successes=ok,
                             mean_connect_seconds=round(seconds/links,2) if links else None,
                             recovery_enabled=bool(self.m.recovery and self.m.runtime.mode=="control"
                                                   and allowed(self.m,src)))
        return dict(result, receivers=rows)

    async def change(self, key, value=None):
        async with self.lock:
            if self.m.stopping:
                return
            candidate = Settings(self.m.runtime.position_poll_seconds, self.m.signals.interval,
                                 self.live.clock)
            candidate.defaults = self.live.defaults
            candidate.data = self.live.data
            candidate.change(key, value)
            # Earlier releases expect a null trial on rollback.
            await self.store.async_save(dict(candidate.data, trial=None))
            self.live.data = candidate.data
            if not self.m.stopping:
                self.apply()
                self.notify()

    def apply(self):
        m, get = self.m, self.live.get
        m.router.admission.resize(get("transactions"))
        m.router.policy.cooldown_scale = get("cooldown_percent")/100
        for src, gate in m.router.queues.items():
            gate.ceiling = get(src+"/connections")
        for plan in m.runtime.background.values():
            base, ceiling = get("poll_min_seconds"), get("poll_max_seconds")
            if not plan.busy and not plan.failures and plan.last is not None and (
                plan.base != base or plan.ceiling != ceiling
            ):
                factor = 2 ** (plan.unchanged // 2) * (1 + plan.pressure)
                previous = min(plan.ceiling, plan.base * factor)
                plan.next_at += min(ceiling, base * factor) - previous
            plan.base, plan.ceiling = base, ceiling
            plan.recovery_scale = get("recovery_delay_percent")/100
            plan.next_at = min(plan.next_at, plan.clock()+plan.ceiling)
        interval = get("signal_seconds")
        if interval != m.signals.interval:
            m.signals.set_interval(interval)
            m.router.policy.signal_interval = interval
            m.timer()
            from homeassistant.helpers.event import async_track_time_interval
            m.timer = async_track_time_interval(m.hass, m.scheduled_sample, timedelta(seconds=interval))


def keys(manager):
    yield from SYSTEM
    yield "ha_only"
    yield "restore_defaults"
    for src in sorted(manager.controls.discover()):
        for name in PROXY:
            yield src+"/"+name


def kind(key):
    if key == "restore_defaults":
        return "button"
    if key == "ha_only":
        return "switch"
    return "number" if isinstance((PROXY if "/" in key else SYSTEM)[key.split("/")[-1]],tuple) else "switch"
