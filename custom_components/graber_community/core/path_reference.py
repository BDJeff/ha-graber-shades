"""Read-path references for receiver health. Never select movement targets."""
from statistics import median
from math import isfinite


def signal(value):
    return type(value) in (int, float) and isfinite(value) and -127 <= value < 0


def reference(policy, motor, source, now):
    """Anchor to the last success so the current miss streak cannot erase it."""
    rows = [r for r in policy.routes.get((motor, source), ())
            if r['read'] and 0 <= now - r['at'] <= policy.route_limit]
    while rows and not rows[-1]['ok']:
        rows.pop()
    wins = [r for r in rows if r['ok']]
    if not wins:
        return None
    signals = [r['rssi'] for r in wins if signal(r.get('rssi'))]
    times = [r['elapsed'] for r in wins if r.get('elapsed')]
    return ((len(wins)+1)/(len(rows)+2), min(signals) if signals else None,
            median(times) if times else None, len(wins))


def credible(ref, rssi):
    if not ref or ref[0] <= .5:
        return False
    # A loss of signal relative to successful reads is a path issue.
    return ref[1] is None or (signal(rssi) and rssi >= ref[1])


def assess(policy, motor, source, event):
    """Separate path-only misses from evidence that the receiver regressed."""
    now = event['at']
    rssi = event.get('rssi')
    ref = reference(policy, motor, source, now)
    if event['ok']:
        # A slow read can request verification, never vote for isolation.
        if ref and ref[3] >= 3 and ref[2] and event.get('elapsed') and event['elapsed'] > 2*ref[2]:
            event["slow_check"] = True
            policy.breaker.request_check(source, now)
        return
    has_reference = ref is not None or any(
        src == source and reference(policy, sid, src, now)
        for sid, src in policy.routes)
    if has_reference and not credible(ref, rssi):
        event['path_only'] = True
    if not event.get("probe") or policy.breaker.state(source) == "degraded":
        policy.breaker.request_check(source, now)


def rank(policy, motor, source, now, rssi, peer):
    ref = reference(policy, motor, source, now)
    # Prefer reachable, previously successful paths. A fresh, peer-confirmed
    # alternative can establish the first baseline for a new receiver.
    usable = credible(ref, rssi)
    return (usable and peer, usable, peer, rssi, ref[0] if ref else 0,
            -(ref[2] or 0) if ref else 0)
