"""One pinned, read-only gateway poll per hub for battery and dimmer reports."""
import logging
from datetime import timedelta
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.components.sensor import SensorEntity, SensorDeviceClass
from .core.gateway_telemetry import items, disabled_keys, visible_reports
from .transports.native import exchange
from . import DOMAIN


class Report(CoordinatorEntity, SensorEntity):
    _attr_native_unit_of_measurement = "%"
    _attr_has_entity_name = True

    def __init__(self, manager, coordinator, key, row):
        super().__init__(coordinator)
        self.key=key
        self._attr_unique_id="gateway:"+key
        if key in manager.sensor_bindings:
            self.entity_id=manager.sensor_bindings[key]
        sid=next((i for i,s in manager.inventory["shades"].items()
                  if row["reference"] in s["gateway_ids"]),None)
        # Gateway telemetry shares the enrolled cover device. Keep its display name.
        name = manager.inventory["shades"][sid]["name"] if sid else row["name"]
        self._attr_device_info={"identifiers":{(DOMAIN,sid or row["reference"])},"name":name}
        if row["kind"]=="battery":
            self._attr_device_class=SensorDeviceClass.BATTERY
            self._attr_name="Battery"
        else:
            self._attr_name="Reported position"
            self._attr_entity_registry_visible_default=False

    @property
    def native_value(self):
        return self.coordinator.data.get(self.key,{}).get("value")


async def setup(manager, add):
    if manager.runtime.mode=="passive":
        return
    manager.battery_keys = {}
    disabled = disabled_keys(manager.entry.data.get("disabled_batteries",[]), manager.sensor_bindings)
    for serial,cfg in manager.entry.data.get("native_gateways",{}).items():
        async def refresh(config=cfg, gateway_id=serial):
            try:
                async with manager.router.gateway.lock:
                    data=await exchange(async_get_clientsession(manager.hass),config)
                return visible_reports(items(gateway_id,data), disabled)
            except Exception:
                raise UpdateFailed("Gateway telemetry unavailable") from None
        coordinator=DataUpdateCoordinator(manager.hass,logging.getLogger(__name__),
            config_entry=manager.entry,name="Graber gateway telemetry",
            update_method=refresh,update_interval=timedelta(seconds=manager.signals.interval))
        await coordinator.async_config_entry_first_refresh()
        for k,row in coordinator.data.items():
            if row["kind"] == "battery":
                manager.battery_keys[row["reference"]] = k
        add([Report(manager,coordinator,k,row) for k,row in coordinator.data.items()])
