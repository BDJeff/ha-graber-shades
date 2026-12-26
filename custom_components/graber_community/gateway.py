"""Opt-in external HA cover. Never forward motor authorization."""
import asyncio
from homeassistant.helpers import entity_registry as er
from homeassistant.components.cover import CoverEntityFeature


def valid(hass,entity):
    entry = er.async_get(hass).async_get(entity)
    state = hass.states.get(entity)
    return bool(entity.startswith("cover.") and entry and entry.platform not in
                {"graber_community","group","template"} and state and
                state.state not in ("unavailable","unknown") and
                state.attributes.get("supported_features",0) & CoverEntityFeature.SET_POSITION)


class Gateway:
    def __init__(self,hass,covers):
        self.hass,self.covers,self.lock = hass,dict(covers),asyncio.Lock()

    def available(self,sid):
        return sid in self.covers and valid(self.hass,self.covers[sid])

    async def send(self,sid,target):
        await self.hass.services.async_call("cover","set_cover_position",
            {"entity_id":self.covers[sid],"position":target},blocking=True)
