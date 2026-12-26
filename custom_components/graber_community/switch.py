from homeassistant.components.switch import SwitchEntity

from . import DOMAIN
from .ha.tuning_entities import TuningEntity, register


class LiveSwitch(TuningEntity, SwitchEntity):
    pass


async def async_setup_entry(hass, entry, async_add_entities):
    register(hass.data[DOMAIN][entry.entry_id], "switch", LiveSwitch, async_add_entities)
