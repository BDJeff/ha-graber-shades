"""Gateway telemetry identities. A dimmer report is not a rail measurement."""
import hashlib
import re


def items(serial, snapshot):
    devices = {d["_id"]:d for d in snapshot["devices"] if d.get("_id")}
    rows = {}
    for item in snapshot["items"]:
        device = devices.get(item.get("deviceId"))
        if not device or not item.get("_id"):
            continue
        if item.get("name") == "battery" and device.get("batteryPowered") is True:
            kind = "battery"
        elif item.get("name") == "dimmer" and device.get("category") == "window_cov":
            kind = "position"
        else:
            continue
        key = hashlib.sha256(f"{serial}_{kind}_{item['_id']}".encode()).hexdigest()
        if key in rows:
            raise ValueError("Duplicate gateway telemetry identity")
        value = item.get("value")
        rows[key] = dict(kind=kind, name=device.get("name") or kind,
                         reference=f"{serial}/{device['_id']}",
                         value=value if type(value) is int and 0<=value<=100 else None)
    return rows


def check_sensors(mapping, registry, entry_id, domain):
    if not isinstance(mapping,dict) or len(set(mapping.values())) != len(mapping):
        raise ValueError("Ambiguous sensor mapping")
    for key,eid in mapping.items():
        if not re.fullmatch(r"proxy_status|[a-f0-9]{64}",key) or not re.fullmatch(r"sensor\.[a-z0-9_]+",eid):
            raise ValueError("Invalid sensor binding")
        uid = f"{entry_id}:proxy_status" if key=="proxy_status" else "gateway:"+key
        old=registry.async_get(eid)
        current=registry.async_get_entity_id("sensor",domain,uid)
        if (current and current!=eid) or (old and (old.platform!=domain or old.unique_id!=uid
                or old.config_entry_id!=entry_id or old.disabled_by is not None)):
            raise ValueError(f"Sensor ID is still reserved: {eid}")

def disabled_keys(keys, bindings):
    if (not isinstance(keys,list) or any(not isinstance(k,str) or not re.fullmatch(
            "[a-f0-9]{64}",k) for k in keys) or len(set(keys))!=len(keys)
            or set(keys).intersection(bindings)):
        raise ValueError("Invalid disabled battery identities")
    return frozenset(keys)


def visible_reports(rows, disabled):
    return {k:r for k,r in rows.items() if not (r["kind"]=="battery" and k in disabled)}
