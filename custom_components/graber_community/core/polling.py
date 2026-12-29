"""Background opportunities use the same motor locks as commands."""
import asyncio
import time
from .adaptive_poll import AdaptivePoll
from .protocol import SafeExhausted

async def poll_positions(controller):
    # Bound background work globally as well as by each receiver's existing
    # priority queue. A read can complete only an existing safe failed intent
    # in control mode; passive/read-only modes never send movements.
    slots = asyncio.Semaphore(2)

    def priority(sid):
        intent = controller.intents.get(sid)
        return bool(controller.states.get(sid, {}).get("pending") or
                    (intent and intent.safe and intent.targets))

    async def read(sid):
        plan = controller.background.get(sid)
        if plan is None:
            plan = controller.background[sid] = AdaptivePoll(controller.position_poll_seconds)

        live = getattr(controller, "live", None)
        if live is not None:
            plan.base = live.get("poll_min_seconds")
            plan.ceiling = live.get("poll_max_seconds")
            plan.recovery_scale = live.get("recovery_delay_percent") / 100

        def urgent():
            return priority(sid)

        evidence = getattr(controller.intents.get(sid), "correction", None)
        if evidence is not None:
            evidence.expedite(plan)
        if not plan.failures and not plan.due(urgent()):
            return
        started = time.monotonic()
        revision = controller.states.get(sid, {}).get("measurement_revision", 0)
        async with slots:
            if (controller.states.get(sid, {}).get("measurement_revision", 0) != revision
                    and controller.position_is_fresh(sid)):
                return
            if controller.stopped or controller.mode == "passive":
                return
            shade = controller.inventory["shades"].get(sid)
            if not shade or not shade["enrolled"]:
                return
            try:
                with plan.opportunity(sid, controller.transport.policy, lambda: controller.transport._candidate_rows(shade),
                                      urgent=urgent(), blocked=bool(plan.failures and controller.transport.pending)) as go:
                    if not go:
                        return
                    generation = controller._guard(sid).generation
                    try:
                        state = await controller.read(sid, force=True)
                    except (asyncio.CancelledError, PermissionError):
                        raise
                    except SafeExhausted:
                        # Cold discovery can precede every scanner or bridge.
                        # With no path and no attempt, keep the first poll due.
                        if not revision and not urgent() and not plan.failures and not controller.transport._candidate_rows(shade):
                            return
                        state = None
                    except Exception:
                        state = None
                    if generation == controller._guard(sid).generation:
                        ok = bool(state and state.get("available") and not state.get("dirty"))
                        plan.finish(started, ok=ok, urgent=urgent())
                        if not ok and not revision and plan.failures == 1:
                            # One cold retry at the learned failure interval,
                            # then the normal backoff for sustained failures.
                            plan.next_at = min(plan.next_at, plan.retry_at)
            except PermissionError:
                return

    enrolled = [sid for sid, shade in controller.inventory["shades"].items() if shade["enrolled"]]
    await asyncio.gather(*(read(sid) for sid in sorted(enrolled, key=priority, reverse=True)))

