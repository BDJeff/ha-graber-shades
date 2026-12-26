"""Only owned, authorized entities may be used in explicit batches."""
import probatio as vol
from homeassistant.core import SupportsResponse
def register_batch(manager, domain):
    hass = manager.hass

    async def check_permissions(call, targets):
        from homeassistant.auth.permissions.const import POLICY_CONTROL
        from homeassistant.exceptions import Unauthorized, UnknownUser, HomeAssistantError
        user = None
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)
        owned = manager.entity_map()
        for row in targets:
            for rail in ("bottom", "top"):
                if rail not in row:
                    continue
                entity = owned.get(row["shade_id"], {}).get(rail)
                if not entity:
                    raise HomeAssistantError("Unknown or disabled rail")
                if user and not user.permissions.check_entity(entity, POLICY_CONTROL):
                    raise Unauthorized(context=call.context, entity_id=entity, permission=POLICY_CONTROL)
    async def execute(call):
        await check_permissions(call, call.data["targets"])
        return await manager.runtime.submit(call.data["targets"])

    row = vol.Schema({vol.Required("shade_id"): str, vol.Optional("bottom"): int,
                      vol.Optional("top"): int}, extra=vol.PREVENT_EXTRA)
    hass.services.async_register(domain, "set_positions", execute,
        schema=vol.Schema({vol.Required("targets"): [row]}, extra=vol.PREVENT_EXTRA),
        supports_response=SupportsResponse.ONLY)
    return check_permissions
