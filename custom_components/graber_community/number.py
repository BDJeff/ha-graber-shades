from homeassistant.components.number import NumberEntity

from . import DOMAIN
from .ha.tuning_entities import TuningEntity, register


class LiveNumber(TuningEntity, NumberEntity):
    pass


async def async_setup_entry(hass, entry, async_add_entities):
    register(hass.data[DOMAIN][entry.entry_id], "number", LiveNumber, async_add_entities)
