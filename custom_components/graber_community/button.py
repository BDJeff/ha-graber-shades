from homeassistant.components.button import ButtonEntity

from . import DOMAIN
from .ha.tuning_entities import TuningEntity, register


class LiveButton(TuningEntity, ButtonEntity):
    pass


async def async_setup_entry(hass, entry, async_add_entities):
    register(hass.data[DOMAIN][entry.entry_id], "button", LiveButton, async_add_entities)
