"""Explicit owned-rail requests, including temporarily unreadable entities.

The named rail is an action argument, not a general HA target selector. Targets,
areas, devices, groups and exclusion blocks are intentionally not accepted.
Every call checks the HA user's control permission and the backend's existing
enrollment/credential policy. Availability is still measured, never fabricated.
"""
import probatio
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv


def register_position_action(hass, domain):
    rails = hass.data.setdefault(f'{domain}_position_rails', set())

    async def request(call):
        if (set(call.data) != {'rail_entity', 'position'}
                or type(call.data['position']) is not int or not 0 <= call.data['position'] <= 100):
            raise HomeAssistantError('Specify one owned rail and an integer position from 0 to 100')
        entity_id = call.data['rail_entity']
        rail = next((r for r in rails if r.entity_id == entity_id), None)
        if rail is None:
            raise HomeAssistantError('Select a loaded rail belonging to this integration')
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)
            if not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise Unauthorized(context=call.context, entity_id=entity_id, permission=POLICY_CONTROL)
        rail.async_set_context(call.context)
        await rail.async_request_call(rail.async_set_cover_position(position=call.data['position']))

    hass.services.async_register(domain, 'request_position', request,
        schema=probatio.Schema({probatio.Required('rail_entity'): cv.entity_id,
            probatio.Required('position'): probatio.All(int, probatio.Range(min=0, max=100))},
            extra=probatio.PREVENT_EXTRA))
