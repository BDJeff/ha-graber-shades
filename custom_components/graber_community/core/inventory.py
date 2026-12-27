"""Persistent identity and conservative, gateway-independent discovery.

Discovery adds evidence, never authorizes a motor, deletes a device, overwrites a
manual name, or guesses that two equally named devices are the same motor.
Secrets belong to the integration's private config entry, not this document.
"""

from __future__ import annotations

import re
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5
from .identity import normalize_address

SCHEMA = 1
PRIMARY_SERVICE = "de8a5aac-a99b-c315-0c80-60b63a869124"
_SECRET = {
    "pin",
    "access_code",
    "password",
    "token",
    "secret",
    "credentials",
    "authorization",
}


def reject_secrets(value):
    """Reject credential-bearing imports instead of silently copying them."""
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in _SECRET:
                raise ValueError("Credentials must not be included in inventory")
            reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            reject_secrets(item)


def address(value):
    """Use the address actually observed on the radio; never derive a MAC."""
    normalized = normalize_address(value)
    if normalized is None:
        raise ValueError("A colon-separated Bluetooth address is required")
    return normalized


def empty():
    return {"schema": SCHEMA, "revision": 0, "shades": {}, "receivers": {}}


def identity(kind, value):
    return str(uuid5(NAMESPACE_URL, f"graber-community/{kind}/{value}"))


def _number(value, low, high, what):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Invalid {what}")


def validate(doc):
    """Validate on load AND before save so unknown schemas cannot be overwritten."""
    reject_secrets(doc)
    if not isinstance(doc, dict) or set(doc) != {
        "schema",
        "revision",
        "shades",
        "receivers",
    }:
        raise ValueError("Invalid inventory envelope")
    if type(doc["schema"]) is not int or doc["schema"] != SCHEMA:
        raise ValueError("Unsupported inventory schema; original file preserved")
    if type(doc["revision"]) is not int or doc["revision"] < 0:
        raise ValueError("Invalid revision")
    if not isinstance(doc["shades"], dict) or not isinstance(doc["receivers"], dict):
        raise ValueError("Inventory tables must be objects")
    seen_ble, seen_gateway = set(), set()
    required = {
        "id",
        "name",
        "ble_address",
        "peripheral",
        "gateway_ids",
        "enrolled",
        "rails",
        "travel_seconds",
        "calibration",
        "placement",
        "sources",
    }
    for sid, shade in doc["shades"].items():
        if not isinstance(shade, dict) or set(shade) - {"name_source"} != required or shade["id"] != sid:
            raise ValueError("Invalid shade record")
        if (
            not isinstance(sid, str)
            or not sid
            or not isinstance(shade["name"], str)
            or not shade["name"]
        ):
            raise ValueError("Shade ID and name are required")
        if "name_source" in shade and shade["name_source"] not in ("gateway","cloud","manual"):
            raise ValueError("Unknown display name source")
        if shade["ble_address"] is not None:
            mac = address(shade["ble_address"])
            if mac != shade["ble_address"] or mac in seen_ble:
                raise ValueError("Duplicate or non-normalized Bluetooth identity")
            seen_ble.add(mac)
        if shade["peripheral"] is not None and not isinstance(shade["peripheral"], str):
            raise ValueError("Invalid peripheral name")
        if not isinstance(shade["gateway_ids"], list) or any(
            not isinstance(v, str) or not v or v in seen_gateway for v in shade["gateway_ids"]
        ):
            raise ValueError("Duplicate or invalid gateway identity")
        if len(shade["gateway_ids"]) != len(set(shade["gateway_ids"])):
            raise ValueError("Duplicate gateway identity")
        seen_gateway.update(shade["gateway_ids"])
        if type(shade["enrolled"]) is not bool or shade["rails"] not in (
            "unknown",
            "single",
            "dual",
        ):
            raise ValueError("Invalid capability/enrollment")
        if shade["enrolled"] and (shade["rails"] == "unknown" or shade["ble_address"] is None):
            raise ValueError("Enrollment requires confirmed capabilities and observed address")
        _number(shade["travel_seconds"], 1, 120, "settling time")
        if not isinstance(shade["calibration"], dict) or set(shade["calibration"]) != {
            "bottom",
            "top",
        }:
            raise ValueError("Invalid calibration table")
        for mapping in shade["calibration"].values():
            if not isinstance(mapping, dict):
                raise ValueError("Invalid calibration mapping")
            for raw, corrected in mapping.items():
                if (
                    not isinstance(raw, str)
                    or not re.fullmatch(r"\d{1,3}", raw)
                    or not 0 <= int(raw) <= 100
                ):
                    raise ValueError("Invalid calibration input")
                _number(corrected, 0, 100, "calibration output")
                if type(corrected) is not int:
                    raise ValueError("Calibration positions must be integers")
                if abs(int(raw) - corrected) > 2:
                    raise ValueError("Calibration corrections are limited to two percentage points")
        place = shade["placement"]
        if not isinstance(place, dict) or set(place) != {
            "floor",
            "room",
            "zones",
            "order",
        }:
            raise ValueError("Invalid placement")
        if (
            any(not isinstance(place[k], str) for k in ("floor", "room"))
            or not isinstance(place["zones"], list)
            or any(not isinstance(z, str) or not z for z in place["zones"])
            or type(place["order"]) is not int
        ):
            raise ValueError("Invalid room/floor/zone metadata")
        if not isinstance(shade["sources"], dict):
            raise ValueError("Invalid discovery evidence")
        for source, sample in shade["sources"].items():
            if (
                not isinstance(source, str)
                or not isinstance(sample, dict)
                or set(sample) != {"seen_at", "rssi"}
            ):
                raise ValueError("Invalid source evidence")
            _number(sample["seen_at"], 0, 1e12, "observation timestamp")
            if sample["rssi"] is not None:
                _number(sample["rssi"], -127, 20, "RSSI")
    for key, receiver in doc["receivers"].items():
        if not isinstance(receiver, dict) or set(receiver) != {
            "capacity",
            "validated_capacity",
        }:
            raise ValueError("Invalid receiver")
        cap, validated = receiver["capacity"], receiver["validated_capacity"]
        if (
            not isinstance(key, str)
            or not key
            or type(cap) is not int
            or type(validated) is not int
            or not 1 <= cap <= validated <= 16
        ):
            raise ValueError("Receiver cap must not exceed validated hardware capacity")
    return doc


def _name_source(shade):
    source = shade.get("name_source")
    if source:
        return source
    if shade["name"] == "Unidentified shade" or shade["name"].upper() == shade.get("peripheral"):
        return "radio"
    # Old records without provenance may be hand-named. Keep those intact.
    return "manual"


def apply_name(shade, name, source):
    priority = {"radio": 0, "gateway": 1, "cloud": 2, "manual": 3}
    if not isinstance(name, str) or not name.strip():
        return
    if priority[source] >= priority[_name_source(shade)]:
        shade["name"] = name.strip()
        shade["name_source"] = source


def _new(sid, name, mac=None, gateway_id=None, peripheral=None):
    return {
        "id": sid,
        "name": name or "Unidentified shade",
        "ble_address": mac,
        "peripheral": peripheral,
        "gateway_ids": [gateway_id] if gateway_id else [],
        "enrolled": False,
        "rails": "unknown",
        "travel_seconds": 28,
        "calibration": {"bottom": {}, "top": {}},
        "placement": {"floor": "", "room": "", "zones": [], "order": 0},
        "sources": {},
    }


def peripheral_code(name):
    value = (name or "").upper()
    return value if re.fullmatch(r"RRBZ_[0-9A-F]{6}", value) else None


def observe_ble(doc, *, mac, name, source, seen_at, rssi=None, service_uuids=()):
    """Accept a candidate, not a capability claim. No gateway is consulted."""
    validate(doc)
    mac = address(mac)
    if (
        not isinstance(name, str)
        or not isinstance(source, str)
        or not source
        or not isinstance(service_uuids, (list, tuple))
        or any(not isinstance(u, str) for u in service_uuids)
    ):
        raise ValueError("Invalid Bluetooth discovery metadata")
    if not (
        re.fullmatch(r"RRBZ_[0-9A-Fa-f]{6}", name or "")
        or PRIMARY_SERVICE in [u.lower() for u in service_uuids]
    ):
        return deepcopy(doc), None
    out = deepcopy(doc)
    existing = next((s for s in out["shades"].values() if s["ble_address"] == mac), None)
    code = peripheral_code(name)
    matches = [s for s in out["shades"].values()
               if code and peripheral_code(s["peripheral"]) == code]
    # Only an unbound cloud identity may adopt an observed address. Never
    # overwrite another address, enrollment or pending authorization.
    if len(matches) == 1:
        candidate = matches[0]
        if (not candidate["ble_address"] and not candidate["enrolled"]
                and any(k.startswith("cloud:") for k in candidate["sources"])):
            if existing and not existing["enrolled"] and not existing["peripheral"] and not existing["gateway_ids"]:
                candidate["sources"].update(existing["sources"])
                del out["shades"][existing["id"]]
                existing = None
            if existing is None:
                candidate["ble_address"] = mac
                existing = candidate
    if existing is None:
        sid = identity("motor", code) if code and not matches else identity("ble", mac)
        if sid in out["shades"]:
            raise ValueError("Conflicting Bluetooth identity")
        existing = _new(sid, code or name, mac=mac, peripheral=code or None)
        out["shades"][sid] = existing
    elif code and not matches and not existing["peripheral"] and not existing["enrolled"]:
        existing["peripheral"] = code
        if existing["name"] == "Unidentified shade":
            existing["name"] = code
    # Never replace a user's chosen name, capability, calibration or placement.
    existing["sources"][f"ble:{source}"] = {"seen_at": seen_at, "rssi": rssi}
    validate(out)
    return out, existing["id"]


def import_gateway(doc, payload, *, gateway_id, seen_at):
    """Import a READ-ONLY gateway snapshot using only explicit device IDs.

    This accepts the gateway devices/items form used by the earlier inventory
    reader. It does not copy credentials or infer BLE addresses from names.
    Gateway records remain candidates until linked to observed BLE identities.
    """
    validate(doc)
    if not isinstance(payload, dict) or not isinstance(payload.get("devices"), list):
        raise ValueError("Expected a gateway snapshot with a devices array")
    out = deepcopy(doc)
    _number(seen_at, 0, 1e12, "gateway timestamp")
    if not isinstance(gateway_id, str) or not gateway_id:
        raise ValueError("Gateway identity and timestamp are required")
    for row in payload["devices"]:
        if not isinstance(row, dict) or row.get("category") != "window_cov":
            continue
        device_id = row.get("_id")
        if not isinstance(device_id, str) or not device_id:
            raise ValueError("Gateway device lacks a stable ID")
        ref = f"{gateway_id}/{device_id}"
        found = next((s for s in out["shades"].values() if ref in s["gateway_ids"]), None)
        if found is None:
            sid = identity("gateway", ref)
            found = _new(sid, "Unidentified shade", gateway_id=ref)
            out["shades"][sid] = found
        apply_name(found, row.get("name"), "gateway")
        found["sources"][f"gateway:{gateway_id}"] = {"seen_at": seen_at, "rssi": None}
    return validate(out)


def link(doc, keep_id, other_id, *, confirmed):
    """Explicit association only; keep the enrolled record's ID and all overrides."""
    validate(doc)
    if confirmed is not True or keep_id == other_id:
        raise ValueError("Two different identities and explicit confirmation are required")
    out = deepcopy(doc)
    keep, other = out["shades"][keep_id], out["shades"][other_id]
    if other["enrolled"] or other["rails"] != "unknown":
        raise ValueError("Cannot discard a configured identity; keep it or resolve manually")
    if keep["ble_address"] and other["ble_address"] and keep["ble_address"] != other["ble_address"]:
        raise ValueError("Different observed BLE addresses cannot be merged")
    keep["ble_address"] = keep["ble_address"] or other["ble_address"]
    keep["peripheral"] = keep["peripheral"] or other["peripheral"]
    keep["gateway_ids"] = sorted(set(keep["gateway_ids"] + other["gateway_ids"]))
    other_source = _name_source(other)
    if other_source in ("cloud", "gateway") and other_source != _name_source(keep):
        apply_name(keep, other["name"], other_source)
    keep["sources"].update(other["sources"])
    del out["shades"][other_id]
    return validate(out)
