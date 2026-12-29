"""Batch schedules. No Home Assistant, network or device dependencies."""
import hashlib
import json
import math
from .commands import validate_requests
from .protocol import matches


def expand_targets(targets):
    """Accept individual entities and nonempty lists in the same batch."""
    if not isinstance(targets, list) or not targets:
        raise ValueError("An explicit list of rail targets is required")
    for row in targets:
        if not isinstance(row, dict) or set(row) != {"entity_id", "position"}:
            raise ValueError("Specify entity_id and position")
        entities = row["entity_id"]
        if isinstance(entities, str):
            entities = [entities]
        if not isinstance(entities, list) or not entities:
            raise ValueError("Specify one or more rail entities")
        for entity in entities:
            if not isinstance(entity, str) or not entity:
                raise ValueError("Invalid rail entity")
            yield {"entity_id": entity, "position": row["position"]}


def profile_order(signature, targets, rows, owned):
    """Only use a saved failure mask when its exact source order is proven."""
    expanded = list(expand_targets(targets))
    paired = [{"entity_id": owned[row["shade_id"]][rail], "position": row[rail]}
              for row in rows for rail in ("bottom", "top") if rail in row]
    for candidate in (expanded, paired):
        if hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest() == signature:
            return [item["entity_id"] for item in candidate]
    return None


def prepare(targets, owned):
    """Resolve current, enabled rail entities only. Preflight the whole batch."""
    index = {}
    for motor, rails in owned.items():
        for rail, entity in rails.items():
            if rail not in ('bottom', 'top') or not entity:
                continue
            if entity in index:
                raise ValueError("Ambiguous rail identity")
            index[entity] = (motor, rail)
    grouped = {}
    for row in expand_targets(targets):
        entity = row['entity_id']
        if not isinstance(entity, str) or entity not in index:
            raise ValueError("Unknown or disabled rail")
        motor, rail = index[entity]
        group = grouped.setdefault(motor, {'shade_id': motor})
        if rail in group:
            raise ValueError("Duplicate rail")
        group[rail] = row['position']
    rows = list(grouped.values())
    validate_requests(rows, lambda sid, movement: {
        'rails': 'dual' if 'top' in owned[sid] else 'single'})
    return rows


def endpoints(row, owned):
    rails = owned[row['shade_id']]
    goal = {rails[r]: row[r] for r in ('bottom','top') if r in row}
    if row.get('bottom') == 100 and 'top' in rails:
        goal[rails['top']] = 0
    return goal


def _full_open_proof(attrs, goal, state):
    """Only the companion of the same full-open measurement can share proof."""
    stamp = attrs.get("full_open_inferred_at")
    sid = attrs.get("inventory_id")
    if not sid or type(stamp) not in (float, int) or attrs.get("current_position") != 0:
        return None
    for entity, target in goal.items():
        if target != 100:
            continue
        item = state(entity)
        if not item:
            continue
        bottom = item.attributes
        if (bottom.get("inventory_id") == sid and bottom.get("current_position") == 100
                and bottom.get("position_evidence") == "measured"
                and bottom.get("position_verified_at") == stamp):
            # The main loop independently checks this bottom for freshness,
            # pending, dirty and availability. Never authorize a top-only goal.
            return stamp
    return None


def status(goal, state, started, now, allow_cached=False):
    """A settled full bottom opening also proves its companion endpoint."""
    oldest = now
    for entity, target in goal.items():
        item = state(entity)
        if not item or item.state not in ('closed','open'):
            return 'pending'
        attrs = item.attributes
        at = attrs.get('position_verified_at')
        if attrs.get("position_evidence") == "inferred":
            at = _full_open_proof(attrs, goal, state) if target == 0 else None
        if (type(at) not in (float,int) or not math.isfinite(at) or not 0 < at <= now
                or attrs.get('position_pending') is not False
                or attrs.get('position_dirty', False)
                or attrs.get('command_sent_pending_verification')
                or not matches(attrs.get('current_position'), target)):
            return 'pending'
        oldest = min(oldest, at)
    if oldest >= started:
        return 'verified'
    return 'cached' if allow_cached else 'pending'


def unresolved_mask(ordered, missing):
    return sum(1 << i for i, entity in enumerate(ordered) if entity in missing)
