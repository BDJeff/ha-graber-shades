"""Short-lived allocation for concurrent movement requests. No radio I/O."""
import asyncio
from collections import deque
from dataclasses import dataclass
from statistics import median


@dataclass(frozen=True)
class Option:
    source: str
    free: int
    cost: float
    probability: float
    service: float
    # Remaining real work before each slot can serve this batch.
    lanes: tuple = ()
    travel: float = 0.
    paired: bool = False
    premiums: tuple = ()


def forecast(assignment):
    """Return the last estimated finish and total wait-adjusted work.

    Link time occupies a lane. Motor travel happens after acknowledgement,
    so it contributes to completion but never holds up the next command.
    """
    lanes = {}
    last = total = 0.
    # Estimate dependent work behind initial admissions. This is a forecast,
    # never a reservation. The actual follow-up chooses its receiver afresh.
    work = [(o, None) for o in assignment.values()]
    for option, after in work:
        if option.source not in lanes:
            lanes[option.source] = list(option.lanes) or [0.] * max(1, option.free)
        slots = lanes[option.source]
        index = slots.index(min(slots))
        start = max(slots[index], after or 0.)
        load = sum(end > start for end in slots)
        penalty = option.premiums[min(load, len(option.premiums)-1)] if option.premiums else 0.
        finish = start + option.cost + penalty
        slots[index] = finish
        if option.paired and after is None:
            work.append((option, finish))
            continue
        last = max(last, finish + option.travel)
        total += finish
    return last, total


def allocate(plans):
    """Simulate queued work in request order. Only spend actual spare slots.

    Evaluate each possible diversion against the entire remaining group.
    A swap must improve the forecast without slowing the last motor. Prefer
    less reliability loss, then earlier completion and lower aggregate delay.
    Never move a request twice or take another motor's uncontested slot.
    """
    chosen = {k: rows[0] for k, rows in plans.items() if rows}
    spare = {}
    for rows in plans.values():
        for o in rows:
            spare[o.source] = min(spare.get(o.source, o.free), o.free)
    for best in chosen.values():
        spare[best.source] -= 1
    hints = {}
    baseline = forecast(chosen)
    while any(count > 0 for count in spare.values()):
        winner = None
        for index, key in enumerate(chosen):
            best = chosen[key]
            # Compare a costly overlap with a spare even when the physical
            # slot is free. Preserve uncontested slots and proven routes.
            assigned = best.free - spare[best.source]
            costly = (assigned > 1 and best.premiums and
                      best.premiums[min(assigned-1, len(best.premiums)-1)] > 0)
            if key in hints or (spare[best.source] >= 0 and not costly):
                continue
            for rank, alt in enumerate(plans[key][1:]):
                if spare[alt.source] <= 0:
                    continue
                trial = forecast({**chosen, key: alt})
                if trial >= baseline or trial[1] > baseline[1]:
                    continue
                score = (max(0., best.probability - alt.probability), trial, rank, -index)
                if winner is None or score < winner[0]:
                    winner = score, key, alt
        if winner is None:
            break
        (_, baseline, _, _), key, alt = winner
        source = chosen[key].source
        hints[key] = source, alt.source
        spare[source] += 1
        spare[alt.source] -= 1
        chosen[key] = alt
    return hints


class MovementAllocator:
    """One scheduler turn to see ready peers, no timer or retained lease."""

    def __init__(self, policy):
        self.ready = {}
        self.acks = deque(maxlen=policy.max_paths)

    def observe(self, motor, source, seconds, now):
        if seconds > 0:
            self.acks.append((motor, source, seconds, now))

    def service(self, motor, source, estimate, now, horizon):
        # Only time up to acknowledgement and release, never travel or
        # verification. One read/link estimate stabilizes sparse samples.
        samples = [value for sid, src, value, at in self.acks
                   if sid == motor and src == source and 0 <= now - at <= horizon]
        if not samples:
            return estimate
        return (median(samples) * len(samples) + estimate) / (len(samples) + 1)

    async def join(self, options, busy):
        key = object()
        batch = self.ready
        batch[key] = options
        try:
            await asyncio.sleep(0)
            if self.ready is batch:
                self.ready = {}
                plans = {}
                if len(batch) > 1 or busy():
                    for peer, build in batch.items():
                        try:
                            plans[peer] = build()
                        except (ValueError, RuntimeError, LookupError):
                            # A disappearing path must not abort a peer.
                            # Normal dispatch still validates this request.
                            continue
                hints = allocate(plans)
                for peer in batch:
                    batch[peer] = hints.get(peer)
            return batch[key]
        finally:
            batch.pop(key, None)


def options(router, shade, rail, gateway, *, paired=False):
    if gateway and router.choices(shade)[0] == "gateway":
        return []
    rows = router._candidate_rows(shade, movement=True, rail=rail)
    return _ranked_options(router, shade, rows, paired)


def _ranked_options(router, shade, rows, paired=False):
    sid = shade["id"]
    policy = router.policy
    order = policy.order(sid, rows, explore=False)
    by_source = {r["source"]: r for r in rows}
    evidence = policy._route_evidence(sid)
    result = []
    for src in order:
        row = by_source[src]
        gate = router.queues[src]
        h = policy.allocation_health(sid, src, evidence)
        free = max(0, gate.capacity - gate.active - gate.waiting_moves) if row["available"] else 0
        if result and (not free or not policy.proven_movement(src,row,h)):
            continue
        estimate = h["mean_seconds"] or policy.connect_timeout(sid, src)
        service = router.allocator.service(sid, src, estimate, router.clock(), policy.route_limit)
        probability = h["success_probability"]
        if policy.breaker.state(src) == "degraded":
            # Charge for receiver-wide misses in proportion to pair uncertainty.
            recent = [won for at,path,_,won in getattr(policy.breaker,"records",policy.breaker.samples)
                      if path == src and 0 <= policy.clock()-at <= policy.window]
            if recent:
                rate = (sum(recent)+1)/(len(recent)+2)
                probability -= max(0.,probability-rate)/(1+h["effective_samples"])
        # Discount weak, old evidence without changing the receiver's
        # short-term circuit breaker or the single-request rank.
        cost = service / probability
        if h.get("historical_only"):
            # A stale alternative must beat waiting even at the policy's
            # uncertainty-adjusted cost. Never use it merely to fill a slot.
            if h["cost_upper"] is None and result:
                continue
            cost = max(cost, h["cost_upper"] or cost)
        slots = gate.movement_lanes(service)
        # Already-admitted lanes are priced by the existing contention model.
        extra = router.planner.contention(src, gate.active)
        result.append(Option(src, free, cost + extra, probability, service,
                             slots, shade.get("travel_seconds", 0.), paired,
                             () if gate.active else gate.premiums(policy.window)))
    return result


def faster_free(router, shade, rail, source, allowed):
    """Reprice only waiting work. Never move an admitted radio session."""
    policy = router.policy
    sid = shade["id"]
    rows = {r["source"]:r for r in router._candidate_rows(shade,movement=True,rail=rail)}
    current = rows.get(source)
    if not current or current["available"]:
        return None
    h = policy.allocation_health(sid,source)
    service = router.allocator.service(sid,source,h["mean_seconds"] or policy.connect_timeout(sid,source),
                                       router.clock(),policy.route_limit)
    queued_finish = current["queue_seconds"] + service/h["success_probability"]
    choices = []
    for option in _ranked_options(router, shade, list(rows.values())):
        src = option.source
        if src == source or src not in allowed or not option.free or option.cost >= queued_finish:
            continue
        if src in rows and policy.proven_movement(src,rows[src],policy.allocation_health(sid,src)):
            choices.append(option)
    return min(choices,key=lambda opt:opt.cost).source if choices else None
