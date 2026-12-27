from homeassistant.components.number import NumberEntity, NumberMode

from . import DOMAIN
from .ha.tuning_entities import TuningEntity, register


class LiveNumber(TuningEntity, NumberEntity):
    _attr_mode = NumberMode.BOX


async def async_setup_entry(hass, entry, async_add_entities):
    register(hass.data[DOMAIN][entry.entry_id], "number", LiveNumber, async_add_entities)
