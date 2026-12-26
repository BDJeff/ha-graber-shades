"""Configuration entities use registry IDs, including user renames."""
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .tuning import PROXY, SYSTEM, keys, kind


class TuningEntity:
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, manager, key):
        self.manager, self.key = manager, key
        self._attr_unique_id = f"{manager.entry.entry_id}:tuning:{key}"
        src, _, label = key.rpartition("/")
        label = label.replace("_"," ")
        label = {"connections":"connection ceiling", "transactions":"transaction ceiling",
                 "allow_recovery":"permit automatic recovery", "extra_attempts":"extra safe attempts",
                 "trial_hours":"trial hours for next change"}.get(key.split("/")[-1],label)
        if key == "position_reuse_seconds":
            label = "position reuse seconds (-1 unlimited, 0 default)"
        if src:
            label = manager.controls.sources[src]+" "+label
        self._attr_name = "Graber "+label
        if kind(key) == "number":
            spec = (0,168,0) if key=="trial_hours" else (PROXY if src else SYSTEM)[key.split("/")[-1]]
            self._attr_native_min_value, self._attr_native_max_value = spec[:2]
            self._attr_native_step = 1

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.manager.controls.signal, self.async_write_ha_state))

    @property
    def native_value(self):
        if self.key == "trial_hours":
            return self.manager.controls.hours
        return self.manager.settings.get(self.key)

    @property
    def is_on(self):
        return self.native_value

    async def async_set_native_value(self, value):
        if not float(value).is_integer():
            raise ValueError("Whole numbers only")
        await self.manager.controls.change(self.key, int(value))

    async def async_turn_on(self, **kwargs):
        await self.manager.controls.change(self.key, True)

    async def async_turn_off(self, **kwargs):
        await self.manager.controls.change(self.key, False)

    async def async_press(self):
        await self.manager.controls.change(self.key)


def register(manager, platform, entity, add):
    seen = set()

    @callback
    def update():
        pending = [k for k in keys(manager) if kind(k)==platform and k not in seen]
        if pending:
            seen.update(pending)
            add([entity(manager,k) for k in pending])
    manager.unsubscribes.append(async_dispatcher_connect(manager.hass, manager.controls.signal, update))
    update()
