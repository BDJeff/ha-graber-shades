"""Live operator overrides isolated from the entry options and inventory."""
import asyncio
from copy import deepcopy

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
        self.hours = 0
        self.handle = None
        self.sources = {}

    async def start(self):
        data = await self.store.async_load()
        if data:
            self.live.data = data
            self.live.validate()
            trial = data["trial"]
            if trial:
                trial["interrupted"] = True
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

    def totals(self):
        return {s: list(v) for s,v in self.m.router.link_stats.items()}

    def report(self):
        data = self.live.data
        result = dict(trial=data["trial"], recent_changes=data["history"][-10:],
                      previous_trial=data.get("previous_trial"),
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
            if key == "trial_hours":
                if type(value) is not int or not 0 <= value <= 168 or self.live.data["trial"]:
                    raise ValueError("End current trial or check duration")
                self.hours = value
                self.notify()
                return
            candidate = Settings(self.m.runtime.position_poll_seconds, self.m.signals.interval,
                                 self.live.clock)
            candidate.defaults = self.live.defaults
            candidate.data = deepcopy(self.live.data)
            old = candidate.data["trial"]
            if key == "expire":
                if not old or self.live.clock() < old["until"]:
                    self.schedule()
                    return
                key = "end_trial"
            if key in ("restore_defaults","end_trial") and old:
                before = old["before"]
                after = self.totals()
                during = None if old.get("interrupted") else {
                    s:[round(a-b,3) for a,b in zip(v, before.get(s,[0]*4))]
                    for s,v in after.items()}
                def summarize(sample):
                    n = sum(v[0] for v in sample.values())
                    links = sum(v[3] for v in sample.values())
                    return dict(attempts=n,
                                success_percent=round(100*sum(v[1] for v in sample.values())/n,1) if n else None,
                                mean_link_seconds=round(sum(v[2] for v in sample.values())/links,2) if links else None)
                comparison = None if during is None else dict(before=summarize(before), during=summarize(during))
                candidate.data["previous_trial"] = dict(old, during=during, comparison=comparison,
                                                        ended=self.live.clock())
            hours = 0 if key in ("restore_defaults","end_trial") else self.hours
            candidate.change(key,value,hours)
            if hours:
                candidate.data["trial"]["before"] = self.totals()
            await self.store.async_save(candidate.data)
            self.hours = 0
            self.live.data = candidate.data
            if not self.m.stopping:
                self.apply()
                self.notify()

    def schedule(self):
        if self.handle:
            self.handle.cancel()
            self.handle = None
        t = self.live.data["trial"]
        if t and not self.m.stopping:
            self.handle = asyncio.get_running_loop().call_later(
                max(0, t["until"]-self.live.clock()), self.expire)

    def expire(self):
        if not self.m.stopping:
            self.apply(schedule=False)
            self.m.hass.async_create_task(self.change("expire"))

    def apply(self, schedule=True):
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
        if schedule:
            self.schedule()


def keys(manager):
    yield from SYSTEM
    yield "trial_hours"
    yield "end_trial"
    yield "restore_defaults"
    for src in sorted(manager.controls.discover()):
        for name in PROXY:
            yield src+"/"+name


def kind(key):
    if key in ("end_trial","restore_defaults"):
        return "button"
    if key == "trial_hours":
        return "number"
    return "number" if isinstance((PROXY if "/" in key else SYSTEM)[key.split("/")[-1]],tuple) else "switch"
