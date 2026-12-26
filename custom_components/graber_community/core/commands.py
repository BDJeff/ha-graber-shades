"""Validation has no I/O. A malformed batch cannot partly execute."""


def validate_requests(requests, authorize):
    if not isinstance(requests, list) or not requests:
        raise ValueError("An explicit list of targets is required")
    plans = {}
    for row in requests:
        if not isinstance(row, dict) or set(row) - {"shade_id", "top", "bottom"}:
            raise ValueError("Unknown target field")
        sid = row.get("shade_id")
        if not isinstance(sid, str) or sid in plans or len(row) < 2:
            raise ValueError("Specify each shade once with at least one rail")
        shade = authorize(sid, movement=True)
        if "top" in row and shade["rails"] != "dual":
            raise ValueError("Single-rail motor")
        targets = [(r, row[r]) for r in ("bottom", "top") if r in row]
        if any(type(v) is not int or not 0 <= v <= 100 for _, v in targets):
            raise ValueError("Invalid position")
        if sum(v for _, v in targets) > 100:
            raise ValueError("Incompatible rail positions")
        plans[sid] = targets
    return plans
