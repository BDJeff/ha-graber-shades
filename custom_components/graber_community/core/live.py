"""Validated runtime settings. No HA, I/O, route selection or device actions."""
import asyncio
import time
from contextlib import asynccontextmanager
from copy import deepcopy

# Zero means no additional operator ceiling. Each bound is installation-neutral.
SYSTEM = {
    # -1 permits a clean matching target indefinitely; 0 follows freshness.
    "position_reuse_seconds": (-1, 31536000, 0),
    "transactions": (0, 64, 0),
    "poll_min_seconds": (60, 86400, 300),
    "poll_max_seconds": (60, 86400, 3600),
    "signal_seconds": (60, 86400, 300),
    "connect_ceiling_seconds": (0, 120, 0),
    "extra_attempts": (-1, 64, -1),
    "cooldown_percent": (50, 200, 100),
    "recovery_delay_percent": (50, 200, 100),
    "gateway_enabled": True,
    "diagnostic_logging": False,
}
PROXY = {"connections": (0, 64, 0), "participating": True, "allow_recovery": True}


def check(key, value):
    source, sep, name = key.rpartition("/")
    spec = (PROXY if source else SYSTEM).get(name)
    if spec is None or (sep and not source) or "/" in source:
        raise ValueError("Unknown setting")
    if isinstance(spec, tuple):
        if type(value) is not int or not spec[0] <= value <= spec[1]:
            raise ValueError("Outside supported integer range")
        if name == "connect_ceiling_seconds" and 0 < value < 5:
            raise ValueError("Use automatic (0) or at least five seconds")
    elif type(value) is not bool:
        raise ValueError("Expected a boolean")


class Settings:
    def __init__(self, poll=300, signal=300, clock=time.time):
        self.clock = clock
        self.defaults = dict(poll_min_seconds=poll, poll_max_seconds=max(poll, 3600),
                             signal_seconds=signal)
        self.data = {"values": {}, "trial": None, "history": []}

    def get(self, key):
        trial = self.data["trial"]
        if trial and trial["key"] == key and self.clock() < trial["until"]:
            return trial["value"]
        spec = (PROXY if "/" in key else SYSTEM)[key.rsplit("/", 1)[-1]]
        default = spec[2] if isinstance(spec, tuple) else spec
        return self.data["values"].get(key, self.defaults.get(key, default))

    def validate(self):
        for key, value in self.data["values"].items():
            check(key, value)
        if self.data["trial"]:
            t = self.data["trial"]
            check(t["key"], t["value"])
            if not 0 < t["until"] - t["start"] <= 168 * 3600:
                raise ValueError("Invalid expiry")
        if self.get("poll_min_seconds") > self.get("poll_max_seconds"):
            raise ValueError("Minimum exceeds maximum polling interval")

    def change(self, key, value=None, hours=0):
        if type(hours) is not int or not 0 <= hours <= 168:
            raise ValueError("Invalid duration")
        now = self.clock()
        previous = self.data
        self.data = deepcopy(previous)
        try:
            t = self.data["trial"]
            if key in ("restore_defaults", "end_trial"):
                self.data["trial"] = None
                if key == "restore_defaults":
                    self.data["values"].clear()
            else:
                check(key, value)
                if t:
                    raise ValueError("End the current experiment first")
                if hours:
                    self.data["trial"] = dict(key=key, value=value, start=now,
                                              until=now+hours*3600)
                else:
                    self.data["values"][key] = value
            self.validate()
            event = dict(at=now, key=key, value=value, hours=hours)
            self.data["history"] = (self.data["history"] + [event])[-50:]
        except Exception:
            self.data = previous
            raise


class Admission:
    """Resize without revoking holders. Movement gets the next free slot."""
    def __init__(self):
        self.limit = self.active = self.moves = 0
        self.changed = asyncio.Event()

    def resize(self, limit):
        self.limit = limit
        self.changed.set()

    @asynccontextmanager
    async def enter(self, movement):
        self.moves += int(movement)
        try:
            while (self.limit and self.active >= self.limit) or (not movement and self.moves):
                self.changed.clear()
                await self.changed.wait()
        finally:
            self.moves -= int(movement)
            self.changed.set()
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
            self.changed.set()
