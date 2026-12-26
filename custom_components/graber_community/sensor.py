"""Discovery visibility without polling or GATT connections."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    manager = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([InventoryCount(manager), ProxyStatus(manager), TuningStatus(manager)])
    if entry.data.get("native_gateways"):
        from .gateway_reports import setup
        await setup(manager,async_add_entities)


class InventoryCount(SensorEntity):
    _attr_should_poll = False
    _attr_name = "Graber Community discovered shades"
    _attr_icon = "mdi:blinds"

    def __init__(self, manager):
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}:inventory_count"

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.manager.signal, self.async_write_ha_state)
        )

    @property
    def native_value(self):
        return len(self.manager.inventory["shades"])

    @property
    def extra_state_attributes(self):
        return {
            "account_check": getattr(self.manager,"account_check",None),
            "enrolled": sum(s["enrolled"] for s in self.manager.inventory["shades"].values()),
            "mode": self.manager.runtime.mode,
            "inventory_revision": self.manager.inventory["revision"],
        }


class ProxyStatus(InventoryCount):
    _unrecorded_attributes = frozenset({"routing_matrix"})
    _attr_name = "Graber Community Bluetooth proxies"
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, manager):
        super().__init__(manager)
        self._attr_unique_id = f"{manager.entry.entry_id}:proxy_status"
        if manager.sensor_bindings.get("proxy_status"):
            self.entity_id=manager.sensor_bindings["proxy_status"]

        self._view = {}
        self._removed = self._running = False

    async def async_added_to_hass(self):
        from datetime import timedelta
        from homeassistant.helpers.event import async_track_time_interval
        self.async_on_remove(lambda:setattr(self,"_removed",True))
        self.async_on_remove(async_track_time_interval(self.hass,self._refresh,timedelta(seconds=30)))
        self.hass.async_create_task(self._refresh())

    async def _refresh(self, _now=None):
        if self._running or self._removed:
            return
        self._running = True
        try:
            import asyncio
            choices = {}
            for sid,shade in tuple(self.manager.inventory["shades"].items()):
                await asyncio.sleep(.15)
                if self._removed:
                    return
                try:
                    self.manager.runtime.authorize(sid,movement=True)
                except PermissionError:
                    continue
                choices[sid] = self.manager.router.choices(shade)
            self._view = self.manager.proxy_status(choices)
            self.async_write_ha_state()
        finally:
            self._running = False

    @property
    def native_value(self):
        return len(self._view.get("receivers",{}))

    @property
    def extra_state_attributes(self):
        return self._view


class TuningStatus(InventoryCount):
    _unrecorded_attributes = frozenset({"receivers","trial","recent_changes","previous_trial"})

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.manager.controls.signal, self.async_write_ha_state))

    _attr_name = "Graber tuning status"
    _attr_icon = "mdi:tune"

    def __init__(self, manager):
        super().__init__(manager)
        self._attr_unique_id = f"{manager.entry.entry_id}:tuning_status"

    @property
    def native_value(self):
        return "trial" if self.manager.settings.data["trial"] else "normal"

    @property
    def extra_state_attributes(self):
        return self.manager.controls.report()
