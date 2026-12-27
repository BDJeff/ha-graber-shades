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
        self.data = {"values": {}, "history": []}

    def load(self, saved):
        # A former timed override was never a permanent preference.
        values = dict(saved["values"])
        history = [e for e in saved.get("history", []) if not e.get("hours")
                   and e.get("key") != "end_trial"][-50:]
        candidate = dict(values=values, history=history)
        if "previous_reuse" in saved:
            candidate["previous_reuse"] = saved["previous_reuse"]
        self._validate(candidate)
        self.data = candidate

    def get(self, key):
        if key == "ha_only":
            return self.get("position_reuse_seconds") == -1
        spec = (PROXY if "/" in key else SYSTEM)[key.rsplit("/", 1)[-1]]
        default = spec[2] if isinstance(spec, tuple) else spec
        return self.data["values"].get(key, self.defaults.get(key, default))

    def _validate(self, data):
        values = data["values"]
        for key, value in values.items():
            check(key, value)
        previous = data.get("previous_reuse", 0)
        check("position_reuse_seconds", previous)
        if previous < 0:
            raise ValueError("Invalid previous cache duration")
        if (values.get("poll_min_seconds", self.defaults["poll_min_seconds"]) >
                values.get("poll_max_seconds", self.defaults["poll_max_seconds"])):
            raise ValueError("Minimum exceeds maximum polling interval")

    def change(self, key, value=None):
        updated = deepcopy(self.data)
        values = updated["values"]
        if key == "restore_defaults":
            values.clear()
            updated.pop("previous_reuse", None)
        else:
            if key == "ha_only":
                if type(value) is not bool:
                    raise ValueError("Expected a boolean")
                if value == self.get(key):
                    return
                key = "position_reuse_seconds"
                value = -1 if value else updated.get("previous_reuse", 0)
            check(key, value)
            if key == "position_reuse_seconds":
                if value == -1 and self.get(key) >= 0:
                    updated["previous_reuse"] = self.get(key)
                elif value >= 0:
                    updated.pop("previous_reuse", None)
            values[key] = value
        self._validate(updated)
        event = dict(at=self.clock(), key=key, value=value)
        updated["history"] = (updated["history"] + [event])[-50:]
        self.data = updated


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
