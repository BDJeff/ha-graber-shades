"""Shared receiver observation storage for standalone and handoff owners."""


def receiver_snapshot(router, wall):
    limits = {src: dict(row, at=wall-(router.clock()-row["at"])) for src, row in router._saved_limits.items()
              if 0 <= router.clock()-row["at"] < router.policy.window}
    for src, gate in router.queues.items():
        row = gate.snapshot()
        if row:
            age = row.pop("age")
            limits[src] = dict(row, at=wall-age)
    return dict(router.policy.export(wall), limits=limits)

def restore_receivers(router, saved, wall, motors, startup=None):
    """Keep route evidence across handoff. Live startup owns current incidents."""
    data = saved if isinstance(saved, dict) and saved.get("version") == 1 else {}
    if startup is not None:
        # The startup policy can already include older samples. Take
        # only distinct observations and validate age/ownership on restore.
        merged = dict(startup)
        for field in ("events", "routes"):
            old = data.get(field, [])
            live = startup.get(field, [])
            seen = {(e["shade"], e["source"], round(e["at"], 3)) for e in live}
            if not isinstance(old, list):
                continue
            merged[field] = [e for e in old[-router.policy.max_paths*router.policy.max_outcomes:]
                if isinstance(e, dict)
                and isinstance(e.get("shade"), str) and isinstance(e.get("source"), str)
                and type(e.get("at")) in (float,int) and 0 <= e["at"] <= wall
                and (e["shade"], e["source"], round(e["at"], 3)) not in seen] + live
    else:
        merged = data
    router.policy.restore(merged, wall, motors)
    limits = data.get("limits")
    if isinstance(limits, dict):
        for src, row in list(limits.items())[:router.policy.max_paths]:
            if (isinstance(src,str) and isinstance(row,dict)
                    and type(row.get("at")) in (int,float) and 0 <= wall-row["at"] < router.policy.window):
                router._saved_limits[src] = dict(row, at=router.clock()-(wall-row["at"]))
