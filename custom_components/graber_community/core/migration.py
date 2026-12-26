"""Offline reconciliation. Do not alter the HA registry or enable control."""
from .inventory import validate
from .command_history import decode_command_paths


def reconcile(rails, inventory, history, now):
    shades = validate(inventory)["shades"]
    identity = {}
    for sid, shade in shades.items():
        key = shade.get("peripheral")
        if key:
            identity.setdefault(key, []).append(sid)
    entities, mapping, missing = {}, {}, []
    seen = set()
    for row in rails:
        key, entity, rail = row["graber_peripheral"], row["entity_id"], row["rail"]
        if entity in seen or rail not in ("bottom", "top") or not entity.startswith("cover."):
            raise ValueError("Invalid entity binding")
        seen.add(entity)
        candidates = identity.get(key, [])
        if len(candidates) != 1:
            missing.append(entity)
            continue
        sid = candidates[0]
        shade = shades[sid]
        if not shade["ble_address"] or shade["rails"]=="unknown" or (rail=="top" and shade["rails"]!="dual"):
            missing.append(entity)
            continue
        if rail in entities.setdefault(sid, {}):
            raise ValueError("Ambiguous rail mapping")
        entities[sid][rail] = entity
        mapping[key] = sid
    # Never restore an old movement, authorization, pending state or dirty cache.
    saved = {"version":1, "moves":[], "last_commands":{}}
    for kind in ("events","probes"):
        saved[kind] = [dict(row, shade=mapping[row["shade"]]) for row in history.get(kind, [])
                       if row.get("shade") in mapping]
    for row in history.get("moves", []):
        if len(row)==6 and row[0] in mapping:
            saved["moves"].append([mapping[row[0]], *row[1:]])
    for key, row in decode_command_paths(history.get("last_commands"), mapping, now).items():
        saved["last_commands"][mapping[key]] = row
    return dict(mode="passive", entities=entities, unresolved=missing, observations=saved)

from copy import deepcopy
from .travel import TravelHistory


def prepare_transfer(rails, inventory, history, now, *, aliases=None):
    """Offline plan. Only learned observations, never a live intent or position."""
    if history.get("version") != 1:
        raise ValueError("Unknown observation version")
    plan = reconcile(rails, inventory, history, now)
    if plan["unresolved"]:
        raise ValueError("Unresolved rail")
    enrolled = {s for s,v in inventory["shades"].items() if v["enrolled"]}
    if set(plan["entities"]) != enrolled:
        raise ValueError("Inventory and registered motors differ")
    for sid, pair in plan["entities"].items():
        expected = {"bottom", "top"} if inventory["shades"][sid]["rails"] == "dual" else {"bottom"}
        if set(pair) != expected:
            raise ValueError("Incomplete rail set")
    mapping = {inventory["shades"][sid]["peripheral"]:sid for sid in enrolled}
    aliases = aliases or {}
    if len(set(aliases.values())) != len(aliases) or not all(
            isinstance(s, str) and s for s in (*aliases, *aliases.values())):
        raise ValueError("Ambiguous receiver mapping")
    def source(s):
        return aliases.get(s,s)
    out = plan["observations"]
    out["routes"] = [dict(row, shade=mapping[row["shade"]]) for row in history.get("routes", history.get("events", []))
                     if row.get("shade") in mapping]
    for row in out["events"] + out["routes"] + list(out["last_commands"].values()):
        row["source"] = source(row["source"])
    for row in out["moves"]:
        row[2] = source(row[2])
    out["limits"] = {source(k):deepcopy(v) for k,v in history.get("limits",{}).items()}
    breaker = history.get("breaker",{})
    out["breaker"] = {"samples":[[t,source(s),mapping[m],ok] for t,s,m,ok in breaker.get("samples",[]) if m in mapping],
                          "incidents":{source(k):deepcopy(v) for k,v in breaker.get("incidents",{}).items()}}
    out["read_shadow"] = [[t,r,d,ok] for t,r,d,ok in history.get("read_shadow",[])]
    travel = TravelHistory()
    travel.restore({mapping[k]:v for k,v in history.get("travel",{}).items() if k in mapping},enrolled,now)
    out["travel"] = travel.rows
    return plan


def check_bindings(bindings, inventory):
    """Validate the exact requested registry before creating any entity."""
    import re
    if not isinstance(bindings, dict):
        raise ValueError("Invalid bindings")
    used = set()
    for sid,pair in bindings.items():
        motor = inventory["shades"].get(sid)
        if not motor or not motor["enrolled"] or not isinstance(pair,dict):
            raise ValueError("Unenrolled binding")
        if set(pair) != ({"bottom","top"} if motor["rails"]=="dual" else {"bottom"}):
            raise ValueError("Missing rail binding")
        for eid in pair.values():
            if not isinstance(eid,str) or not re.fullmatch(r"cover\.[a-z0-9_]+",eid) or eid in used:
                raise ValueError("Invalid or duplicate rail binding")
            used.add(eid)
    return used


def check_registry(bindings, inventory, registry, entry_id, domain):
    check_bindings(bindings, inventory)
    for sid, pair in bindings.items():
        for rail, eid in pair.items():
            uid = f"{sid}:{rail}"
            existing = registry.async_get(eid)
            current = registry.async_get_entity_id("cover",domain,uid)
            if (current and current != eid) or (existing and (
                    existing.platform != domain or existing.config_entry_id != entry_id
                    or existing.unique_id != uid or existing.disabled_by is not None)):
                raise ValueError(f"Rail ID is still reserved: {eid}")
