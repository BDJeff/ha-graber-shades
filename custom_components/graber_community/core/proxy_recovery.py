"""One-shot recovery decisions. No HA dependencies or transport commands."""


def outage_choice(health, ledger, now, started, available):
    """Fail closed on isolated motor failures, recent working links or missing history."""
    from math import prod
    from .proxy_health import bounds

    affected = set()
    ranked = []
    cutoff = now - health.window
    for src, events in health.events.items():
        if not events:
            continue
        last, _, ok = events[-1]
        success = health.command_success.get(src, 0)
        if ok and last >= now - health.cadence:
            return None
        if ok or not 0 <= now - last <= health.cadence:
            continue
        prior = ledger.get(src)
        since = max(started, cutoff, success, prior.get("verified", 0) if prior else 0)
        failed = []
        for stamp, motor, won in reversed(events):
            if won or stamp <= since:
                break
            failed.append((stamp, motor))
        motors = {motor for _, motor in failed}
        if len(motors) < 2:
            if any(won and stamp >= now-health.cadence for stamp, _, won in events):
                return None
            continue
        affected.add(src)
        report = health.report.get(src, {})
        if (src not in available or report.get("busy", True)
                or report.get("scan") != "running"
                or not 0 <= now - health.last_seen.get(src, float("-inf")) <= health.cadence
                or prior and (not prior.get("verified") or now - prior["sent"] < health.window)):
            continue
        onset = failed[-1][0]
        trials = {(motor, int((stamp-onset)/health.cadence)) for stamp, motor in failed}
        if last-onset < health.cadence or len(trials) < 4:
            continue
        baseline = [(motor, won) for stamp, motor, won in events if cutoff <= stamp < onset]
        wins = [motor for motor, won in baseline if won]
        if len(set(wins) & motors) < 2:
            continue
        # Uniform beta prior. Screen for a surprising zero-success run under
        # the receiver's own earlier performance. Group repeated failures above.
        # Correlated BLE samples make this a heuristic, not a statistical guarantee.
        miss_run = prod((len(baseline)-len(wins)+j+1)/(len(baseline)+j+2)
                        for j in range(len(trials)))
        if miss_run > 0.05:
            continue
        # Prefer observed reliability with sample-size uncertainty, never receiver identity.
        score = (bounds(len(wins), len(baseline))[0], len(set(wins) & motors), last)
        ranked.append((score, src))
    if len(affected) < 2 or not ranked:
        return None
    best = max(score for score, _ in ranked)
    leaders = [src for score, src in ranked if score == best]
    return leaders[0] if len(leaders) == 1 else None


def choose(health, ledger, now, started, available, *, allow_outage=True):
    """Rank current incidents only. Never act on a latched diagnostic alone."""
    if any(now - item["sent"] < health.cadence or
           (not item.get("verified") and now - item["sent"] < health.window)
           for item in ledger.values()):
        return None
    if allow_outage and not any(now - stamp <= health.cadence
                                for stamp in health.command_success.values()):
        selected = outage_choice(health, ledger, now, started, available)
        if selected is not None:
            return selected
    candidates = []
    for src, report in health.report.items():
        if src not in available or report["busy"]:
            continue
        prior = ledger.get(src)
        if prior and (not prior.get("verified") or now - prior["sent"] < health.window):
            continue
        since = max(started, now-health.window, health.command_success.get(src, 0), prior["verified"] if prior else 0)
        fresh = {s for s, stamp in health.last_seen.items()
                 if s != src and 0 <= now-stamp <= health.cadence
                 and health.report.get(s, {}).get("scan") == "running"
                 and health.report[s]["reads"] != "degraded"}
        if not fresh:
            continue
        if report["scan"] == "silent":
            onset = health.silent_since[src]
            if now > onset >= max(started, health.command_success.get(src, 0)) and now-health.last_seen.get(src, now) >= health.cadence:
                candidates.append((src, now-onset))
            continue
        if report["scan"] != "running" or not report["current_degradation"]:
            continue
        # Require fresh live corroboration even if a historical run remains flagged.
        peers = {motor for s in fresh for t, motor, ok in health.events.get(s, ())
                 if ok and t >= now-health.window}
        failures = []
        for t, motor, ok in reversed(health.events[src]):
            if ok or t < since:
                break
            if motor in peers:
                failures.append((t, motor))
        if (len({m for _, m in failures}) >= 2
                and failures[0][0]-failures[-1][0] >= health.cadence
                and now-failures[0][0] <= health.cadence):
            candidates.append((src, now-failures[-1][0]))
    return max(candidates, key=lambda item: item[1], default=(None,))[0]


def progress(health, src, item, now):
    """Only credit a fresh post-intervention read through the affected receiver."""
    if item.get("verified"):
        return "verified"
    after = item["sent"]
    if (health.report.get(src, {}).get("scan") == "running"
            and health.last_seen.get(src, 0) > after):
        successes = [t for t, _, ok in health.events.get(src, ()) if after < t <= now and ok]
        if successes:
            item["verified"] = max(successes)
            return "verified"
        if not item.get("error") and not item.get("probed") and now-after < health.window:
            return "probe"
    return "inspect" if now-after >= health.window or item.get("error") else "waiting"


def restart_button(entities, parent, *, radio=False):
    """Device class alone also matches reset and safe-mode buttons."""
    matches = [e for e in entities if e.device_id == parent and e.platform == "esphome"
               and e.entity_id.startswith("button.") and e.disabled_by is None
               and e.original_device_class == "restart"
               and (e.original_name or "").strip().casefold() in (
                   {"cycle bluetooth radio"} if radio else {"restart", "restart proxy"})]
    return matches[0].entity_id if len(matches) == 1 else None


def choose_radio(health, ledger, now, started, controls):
    """Only post-restart evidence can support an independently authorized cycle."""
    from .proxy_health import ProxyHealthManager

    for src, item in ledger.items():
        if (src not in controls or item.get("radio") or item.get("verified")
                or item.get("error") or not item.get("accepted")
                or item["sent"] < started or now-item["sent"] < health.cadence
                or health.report.get(src, {}).get("scan") != "running"):
            continue
        if any(other["sent"] > item["sent"] for other in ledger.values()):
            continue
        recent = ProxyHealthManager(health.window, health.cadence)
        for s, events in health.events.items():
            for stamp, motor, ok in events:
                if item["sent"] < stamp <= now:
                    recent.attempt(s, motor, stamp, ok)
        for s, stamp in health.last_check.items():
            recent.scanner(s, stamp, health.scans[s], health.last_seen.get(s), s in health.busy)
        recent.command_success.update(health.command_success)
        recent.evaluate(now)
        others = {s:record for s,record in ledger.items() if s != src}
        if choose(recent, others, now, item["sent"], {src}, allow_outage=False) == src:
            return src
    return None
