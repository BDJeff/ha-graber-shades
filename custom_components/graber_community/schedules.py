"""Entity-based scheduled goals. Movement and correction stay with one owner."""
import asyncio
import logging
import time
from .core.schedule import endpoints, prepare, profile_order, status, unresolved_mask

_LOG = logging.getLogger(__name__)


class Schedules:
    def __init__(self, hass, domain, inventory, dispatch, profiles=None):
        self.hass, self.domain = hass, domain
        self.inventory, self.dispatch = inventory, dispatch
        self.profiles = profiles
        self.active = 0
        self.tasks = set()
        self.latest = {}
        self.closed = False

    def register(self):
        if self.hass.services.has_service(self.domain, "run_schedule"):
            raise RuntimeError("Duplicate schedule owner")
        self.hass.services.async_register(self.domain, "run_schedule", self.run)

    async def stop(self):
        self.closed = True
        self.hass.services.async_remove(self.domain, "run_schedule")
        workers = list(self.tasks)
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    async def run(self, call):
        from homeassistant.auth.permissions.const import POLICY_CONTROL
        from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
        if self.closed or set(call.data) != {"routine", "targets"}:
            raise HomeAssistantError("Specify routine and explicit rail targets")
        key, targets = call.data["routine"], call.data["targets"]
        if not isinstance(key, str) or not key.replace("_","").isalnum():
            raise HomeAssistantError("Invalid routine key")
        profile = (self.profiles or {}).get(key)
        owned = self.inventory()
        try:
            rows = prepare(targets, owned)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        goals = {r["shade_id"]: endpoints(r, owned) for r in rows}
        if call.context.user_id:
            user = await self.hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)
            for goal in goals.values():
                for e in goal:
                    if not user.permissions.check_entity(e, POLICY_CONTROL):
                        raise Unauthorized(context=call.context, entity_id=e, permission=POLICY_CONTROL)
        if self.closed or self.inventory()!=owned:
            raise HomeAssistantError("Shade ownership changed")
        # The optional external alert tracker has a fixed bit order. Never
        # register an edited routine against a different set of old goals.
        order = profile_order(profile["signature"], targets, rows, owned) if profile else None
        if order:
            profile = dict(profile, order=order)
        else:
            profile = dict(title=key, notification=self.domain+"_schedule_"+key, clear=[],
                           event=True, order=[e for goal in goals.values() for e in goal])
        self.active += 1
        try:
            started = time.time()
            token = object()
            for sid in goals:
                self.latest[sid] = token
            initial = {sid:status(goal,self.hass.states.get,started,started,True)
                       for sid, goal in goals.items()}
            selected = self.dispatch(rows, call)
            if selected is None:
                await self.missed(profile)
                raise HomeAssistantError("Community controller unavailable. No commands sent.")
            primary, revision, travel = selected
            # A change of owner never constitutes evidence of a failed write.
            try:
                outcome = await primary(rows)
            except Exception:
                _LOG.exception("Schedule dispatch incomplete, never replaying")
                await self.missed(profile, uncertain=True)
                raise
            if self.closed:
                return
            watch = self.watch(profile, goals, token, started, initial, revision,
                               travel, outcome)
            task = asyncio.create_task(watch)
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        finally:
            self.active -= 1

    async def watch(self, profile, goals, token, started, initial, current,
                    travel, outcome):
        from homeassistant.helpers.event import async_track_state_change_event
        from homeassistant.core import callback
        wake = asyncio.Event()
        @callback
        def changed(event):
            wake.set()
        missing = set(goals)
        stale = set()
        cached = set()
        stop = async_track_state_change_event(self.hass,
                [e for goal in goals.values() for e in goal], changed)
        # A slow command is not a failed command. Give the existing recovery
        # worker time for travel and two settled observations after dispatch.
        deadline = time.monotonic() + 3 * max(travel.values())
        try:
            while missing:
                wake.clear()
                for sid in list(missing):
                    if self.latest.get(sid) is not token or not current(sid):
                        stale.add(sid)
                        missing.remove(sid)
                        continue
                    reuse = (initial[sid]=='cached' and isinstance(outcome,dict)
                             and bool(outcome.get(sid)) and
                             all(v in ('cached','confirmed') for v in outcome[sid].values()))
                    result = status(goals[sid], self.hass.states.get, started, time.time(), reuse)
                    if result!='pending':
                        if result=='cached':
                            cached.add(sid)
                        missing.remove(sid)
                if not missing:
                    break
                left = deadline-time.monotonic()
                if left <= 0:
                    break
                try:
                    await asyncio.wait_for(wake.wait(), min(left,max(travel.values())))
                except TimeoutError:
                    pass
            stale.update(s for s in goals if self.latest.get(s) is not token or not current(s))
            missing.difference_update(stale)
            if missing:
                failed = {e:v for sid in missing for e,v in goals[sid].items()
                          if status({e:v},self.hass.states.get,started,time.time())!='verified'}
                if failed:
                    await self.failure(profile,failed,goals,missing,token,current)
            elif not stale and not cached:
                await self.success(profile,started)
        except Exception:
            _LOG.exception("Schedule monitor failed")
        finally:
            stop()

    async def missed(self,profile,uncertain=False):
        reason = ("Delivery unknown. Check position before retrying." if uncertain else
                  "Community controller unavailable. No movement sent or queued.")
        msg = dict(title="Shade schedule could not complete",
                   notification_id=profile['notification']+"_dispatch",
                   message=profile['title']+" — "+reason)
        await self.service("persistent_notification.create",msg)
        self.hass.bus.async_fire("graber_schedule_missed",msg)

    async def service(self, name, data):
        domain, service = name.split('.',1)
        try:
            await self.hass.services.async_call(domain,service,data,blocking=True)
        except Exception:
            _LOG.exception("Schedule reporting action %s failed",name)

    async def failure(self, profile, failed, goals, missing, token, current):
        def relevant():
            return all(self.latest.get(s) is token and current(s) for s in missing)
        if not relevant():
            return
        if 'job' in profile:
            payload={'job_key':profile['job']}
            if profile.get('mask'):
                # Implicit full-open top verification belongs to the bottom job.
                mask_entities=set(failed)
                for sid in missing:
                    if not mask_entities.intersection(goals[sid]).intersection(profile['order']):
                        mask_entities.update(goals[sid])
                payload['failed_mask']=unresolved_mask(profile['order'],mask_entities)
            await self.service('script.graber_position_recovery_register',payload)
        if not relevant():
            return
        names=[]
        for e,v in failed.items():
            state=self.hass.states.get(e)
            name=state.attributes.get('friendly_name', e) if state else e
            names.append(f"{name} target {v}%")
        message=dict(notification_id=profile['notification'],
                     title="Shade position not confirmed",
                     message=profile['title']+" — "+", ".join(names))
        await self.service('persistent_notification.create',message)
        if profile['event'] and relevant():
            self.hass.bus.async_fire('graber_shade_command_failed',message)

    async def success(self,profile,started):
        tag=profile['notification']
        if 'job' in profile:
            self.hass.bus.async_fire('graber_position_targets_confirmed',
                dict(job_key=profile['job'],started_at=started))
        await self.service('persistent_notification.dismiss',{'notification_id':tag})
        await self.service('persistent_notification.dismiss',{'notification_id':tag+'_dispatch'})
        for name in profile['clear']:
            await self.service(name,{'message':'clear_notification','data':{'tag':tag}})
