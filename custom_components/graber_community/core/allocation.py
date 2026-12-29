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
    follow: "Option | None" = None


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
            work.append((option.follow or option, finish))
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
        self.policy = policy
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
            # After restart, use successful link setup for this pair. Never
            # fold motor travel or delayed position confirmation into service.
            events = self.history(motor, source, now, horizon)
            links = [e["connect_seconds"] for e in events if e["ok"] and e.get("connect_seconds")]
            if not links:
                return estimate
            overhead = [max(0., e["elapsed"] - e["connect_seconds"]) for e in events
                        if e["ok"] and e["read"] and e.get("elapsed") and e.get("connect_seconds")]
            predicted = median(links) + (median(overhead) if overhead else 0.)
            return (predicted * len(links) + estimate) / (len(links) + 1)
        return (median(samples) * len(samples) + estimate) / (len(samples) + 1)

    def history(self, motor, source, now, horizon):
        return [e for e in self.policy.routes.get((motor, source), ())
                if 0 <= now - e["at"] <= horizon]

    def predict(self, motor, source, health=None):
        p = self.policy
        h = health or p.allocation_health(motor, source)
        now = p.clock()
        estimate = h["mean_seconds"] or p.connect_timeout(motor, source)
        service = self.service(motor, source, estimate, now, p.route_limit)
        past = self.history(motor, source, now, p.route_limit)
        durations = tuple(e["elapsed"] for e in past if e.get("elapsed")
                          and (e["read"] or not e["ok"]))
        # Sparse median predictions hide a long tail of slow connections.
        # Include its measured cost without giving a single outlier full weight.
        if durations:
            service = max(service, (service + sum(durations)) / (1 + len(durations)))
        return service, durations

    def _release(self, batch):
        if self.ready is batch:
            self.ready = {}
        live = {key: row for key, row in batch.items() if not row[0].done()}
        try:
            plans = {}
            for key, (_, build, busy) in live.items():
                if len(live) > 1 or busy():
                    try:
                        plans[key] = build()
                    except (ValueError, RuntimeError, LookupError):
                        continue
            hints = allocate(plans)
            order = launch_order(list(live), plans, hints)
        except Exception as exc:
            for future, _, _ in live.values():
                if not future.done():
                    future.set_exception(exc)
            return
        for key in order:
            future = live[key][0]
            if not future.done():
                future.set_result(hints.get(key))

    async def join(self, options, busy):
        key = object()
        batch = self.ready
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        if not batch:
            loop.call_soon(self._release, batch)
        batch[key] = future, options, busy
        try:
            return await future
        finally:
            batch.pop(key, None)


def launch_order(keys, plans, hints):
    """Reorder only contested lanes within this batch, preserving all other turns."""
    order = list(keys)
    groups = {}
    for i, key in enumerate(keys):
        rows = plans.get(key)
        if not rows:
            continue
        # Diversions are hints and may disappear at admission. Compare
        # contested primary paths before the live availability check.
        option = rows[0]
        src = option.source
        groups.setdefault(src, []).append((i, key, option))
    for group in groups.values():
        if sum(key not in hints for _, key, _ in group) <= max(1, group[0][2].free) or any(o.paired for _, _, o in group):
            continue
        def score(seq):
            # Optimize time until the last dispatch, then aggregate latency.
            # No motor travel on the shared connection.
            slots = list(seq[0][2].lanes) or [0.] * max(1, seq[0][2].free)
            total = 0.
            for _, _, option in seq:
                lane = slots.index(min(slots))
                slots[lane] += option.cost
                total += slots[lane]
            return max(slots), total
        trial = sorted(group, key=lambda row: row[2].cost)
        old, new = score(group), score(trial)
        if new[0] <= old[0] + 1e-9 and new[1] < old[1]:
            for (index, _, _), (_, key, _) in zip(group, trial):
                order[index] = key
    return order


def options(router, shade, rail, gateway, *, paired=False):
    rows = router._candidate_rows(shade, movement=True, rail=rail)
    radio = _ranked_options(router, shade, rows, paired)
    sid = shade["id"]
    if (not gateway or rail != "bottom" or not router.live.get("gateway_enabled")
            or not router.gateway or not router.gateway.available(sid)):
        return radio
    busy = router.gateway.lock.locked()
    prior = radio[0].service if radio else shade["travel_seconds"]
    cost, probability, service, proven = router.planner.dispatch_cost(sid, "gateway", prior, .5)
    # A gateway can carry just the bottom command. Any subsequent top
    # request must be allocated independently on a live Bluetooth path.
    follow = None
    if paired:
        top_rows = router._candidate_rows(shade, movement=True, rail="top")
        follow = next(iter(_ranked_options(router, shade, top_rows)), None)
    hub = Option("gateway", int(not busy), cost, probability, service,
                 (service if busy else 0.,), shade["travel_seconds"], paired=bool(follow), follow=follow)
    if not radio or router.choices(shade)[0] == "gateway":
        return [hub]
    if proven and not busy and (not paired or follow):
        radio.append(hub)
    return radio


def diversion_cost(cost, health, row, primary, primary_row, interval):
    """Price weaker overflow paths using the pair's observed timing uncertainty."""
    if not primary or not primary["successes"]:
        return cost
    def signal(item):
        v = item.get("rssi")
        return v if isinstance(v, (int, float)) and -127 <= v < 0 else -float("inf")
    if signal(row) >= signal(primary_row):
        return cost
    # The score already includes decayed samples and a smoothed win rate.
    # An equally well-supported route can still absorb excess work.
    n = health["effective_samples"]
    support = min(1., (1+n)/(1+primary["effective_samples"]))
    win = min(1., health["success_probability"]/primary["success_probability"])
    age = max(0., (row.get("sample_age") or 0) - (primary_row.get("sample_age") or 0))
    freshness = interval/(interval+age) if interval else 1.
    risk = 1. - support * win * freshness
    if risk <= 0:
        return cost
    ceiling = health["cost_upper"]
    if ceiling is None:
        return float("inf")
    return cost + risk * max(0., ceiling-cost)


def _ranked_options(router, shade, rows, paired=False):
    sid = shade["id"]
    policy = router.policy
    order = policy.order(sid, rows, explore=False)
    by_source = {r["source"]: r for r in rows}
    evidence = policy._route_evidence(sid)
    result = []
    primary = None
    for src in order:
        row = by_source[src]
        gate = router.queues[src]
        h = policy.allocation_health(sid, src, evidence)
        free = max(0, gate.capacity - gate.active - gate.waiting_moves) if row["available"] else 0
        if result and (not free or not policy.proven_movement(src,row,h)):
            continue
        service, _ = router.allocator.predict(sid, src, h)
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
        if result:
            cost = diversion_cost(cost, h, row, primary, by_source[result[0].source],
                                  policy.signal_interval)
            if cost == float("inf"):
                continue
        else:
            primary = h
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
    service, _ = router.allocator.predict(sid, source, h)
    queued_finish = current["queue_seconds"] + service/h["success_probability"]
    choices = []
    for option in _ranked_options(router, shade, list(rows.values())):
        src = option.source
        if src == source or src not in allowed or not option.free or option.cost >= queued_finish:
            continue
        if src in rows and policy.proven_movement(src,rows[src],policy.allocation_health(sid,src)):
            choices.append(option)
    return min(choices,key=lambda opt:opt.cost).source if choices else None
