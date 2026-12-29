"""One cover entity per confirmed rail, with measured-state semantics."""

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    manager = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for shade in manager.inventory["shades"].values():
        if shade["enrolled"]:
            for rail in ("bottom", "top") if shade["rails"] == "dual" else ("bottom",):
                entities.append(Rail(manager, shade, rail))
    async_add_entities(entities)


class Rail(CoverEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"passive_positions"})
    _attr_device_class = CoverDeviceClass.SHADE

    def __init__(self, manager, shade, rail):
        self.manager, self.shade, self.rail = manager, shade, rail
        self._attr_unique_id = f"{shade['id']}:{rail}"
        self._attr_name = f"{rail.capitalize()} rail"
        bound = getattr(manager, "rail_bindings", {}).get(shade["id"], {}).get(rail)
        if bound:
            self.entity_id = bound
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, shade["id"])},
            name=shade["name"],
            manufacturer="Graber / Springs Window Fashions",
        )

    async def async_added_to_hass(self):
        rails = self.hass.data.setdefault(f"{DOMAIN}_position_rails", set())
        rails.add(self)
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.manager.signal + self.shade["id"], self.async_write_ha_state))
        self.async_on_remove(lambda: rails.discard(self))
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.manager.signal, self.async_write_ha_state)
        )

    @property
    def _state(self):
        return self.manager.runtime.states.get(self.shade["id"], {})

    @property
    def available(self):
        return self._state.get("available", False)

    @property
    def current_cover_position(self):
        return self._state.get("positions", {}).get(self.rail)

    @property
    def is_closed(self):
        pos = self.current_cover_position
        return None if pos is None else pos == 0

    @property
    def supported_features(self):
        try:
            self.manager.runtime.authorize(self.shade["id"], movement=True)
        except PermissionError:
            return CoverEntityFeature(0)
        return CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.SET_POSITION

    @property
    def extra_state_attributes(self):
        state = self._state
        verified = state.get("verified_at", 0)
        inferred = self.rail in state.get("inferred_rails", ())
        endpoint = state.get("top_endpoint_at")
        measured_at = (endpoint if self.rail == "top" and endpoint else verified) if verified and not inferred else 0
        evidence = ("unverified" if not verified else "inferred" if inferred else
                    "reused" if self.rail == "bottom" and endpoint else "measured")
        return {
            "inventory_id": self.shade["id"],
            "passive_positions": self.manager.runtime.passive_display.display(self.shade["id"]),
            "position_source": "Bluetooth" if measured_at else "Inferred" if verified else None,
            "position_evidence": evidence,
            "verification_method": state.get("verification_method") if measured_at else None,
            "full_open_inferred_at": verified if inferred and verified else None,
            "position_verified_at": measured_at,
            "position_pending": self._state.get("pending", False),
            "last_error": self._state.get("error"),
            "operating_mode": self.manager.runtime.mode,
            "position_freshness_seconds": self.manager.runtime.position_freshness_seconds,
            "position_poll_seconds": self.manager.position_poll_seconds,
            "always_validate_position": self.manager.runtime.always_validate_position,
        }

    async def async_set_cover_position(self, **kwargs):
        try:
            await self.manager.runtime.submit([{"shade_id":self.shade["id"], self.rail:kwargs["position"]}], single=True)
        except Exception:
            raise HomeAssistantError(
                self._state.get("error") or "Shade target was not confirmed."
            ) from None

    async def async_open_cover(self, **kwargs):
        await self.async_set_cover_position(position=100)

    async def async_close_cover(self, **kwargs):
        await self.async_set_cover_position(position=0)

    async def async_update(self):
        # Explicit update_entity is still subject to passive/read-only policy.
        await self.manager.runtime.read(self.shade["id"])
