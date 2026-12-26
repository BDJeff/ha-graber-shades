"""Generate a NEW dashboard document; never edit an existing HA dashboard.

Entity IDs are supplied by the entity registry, not manufactured from names.
Floor/room/zone metadata can come from HA's registries or inventory overrides.
The renderer is deterministic so regeneration can be reviewed as a normal diff.
"""

import hashlib
import re
from collections import defaultdict
from copy import deepcopy

from .inventory import validate


def path_for(kind, label):
    # Hash suffix prevents collisions for accents, punctuation and duplicate slugs.
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "unnamed"
    return f"{kind}-{slug}-{hashlib.sha256(label.encode()).hexdigest()[:8]}"


def generate(inventory, entity_map, *, metadata=None, controls=False, status_entity=None, entry_id=None):
    """Return (dashboard, omitted IDs). Missing entity mappings are visible errors.

    metadata[sid] may override floor/room/zones using HA area/floor/label names.
    By default the custom card renders telemetry only, even for production IDs.
    """
    validate(inventory)
    metadata = metadata or {}
    floors, omitted = defaultdict(list), []
    for sid, shade in inventory["shades"].items():
        if not shade["enrolled"]:
            continue
        mapping = entity_map.get(sid, {})
        rails = ["bottom", "top"] if shade["rails"] == "dual" else ["bottom"]
        if any(not re.fullmatch(r"cover\.[a-z0-9_]+", mapping.get(rail, "")) for rail in rails):
            omitted.append(sid)
            continue
        placement = {**shade["placement"], **metadata.get(sid, {})}
        card = {
            "type": "custom:graber-community-shade-card",
            "name": placement.get("display_name") or shade["name"],
            "bottom": mapping["bottom"],
            "order_key": hashlib.sha256(sid.encode()).hexdigest()[:24],
            "read_only": not controls,
        }
        if "top" in rails:
            card["top"] = mapping["top"]
        if status_entity:
            card["signal_entity"] = status_entity
        battery = placement.get("battery") or mapping.get("battery")
        if battery and re.fullmatch(r"sensor\.[a-z0-9_]+", battery):
            card["battery"] = battery
        item = (
            placement["room"] or "Unassigned room",
            placement["order"],
            card["name"],
            sid,
            card,
        )
        floors[placement["floor"] or "Unassigned floor"].append(item)

    def view(kind, title, items):
        ordered = sorted(items, key=lambda i: (i[1], i[0].casefold(), i[2].casefold(), i[3]))
        return {"title": title, "path": path_for(kind, title), "type": "sections",
                "graber_floor": True, "max_columns": 3, "dense_section_placement": False,
                "sections": [{"type": "grid", "cards": [item[-1]]} for item in ordered]}

    views = [view("floor", title, floors[title]) for title in sorted(floors, key=str.casefold)]
    if not views:
        views = [
            {
                "title": "Shades",
                "path": "shades",
                "cards": [
                    {
                        "type": "markdown",
                        "content": "No enrolled shades have complete entity mappings yet.",
                    }
                ],
            }
        ]
    if status_entity is None:
        status = {"type": "markdown", "content": "Bluetooth status sensor unavailable. Check enrollment and regenerate this dashboard."}
    else:
        if not re.fullmatch(r"sensor\.[a-z0-9_]+", status_entity):
            raise ValueError("Invalid Bluetooth status sensor")
        status = {"type": "custom:graber-community-proxy-card", "entity": status_entity}
        if entry_id:
            status["entry_id"] = entry_id
    views.append(bluetooth_view(status))
    return {"title": "Graber Shades", "views": views}, sorted(omitted)


def bluetooth_view(card):
    """One final panel, independent of the hardware providing its data."""
    return {"title": "Bluetooth Status", "path": "bluetooth", "icon": "mdi:bluetooth",
            "type": "panel", "cards": [card]}


def reconcile(fresh, saved):
    """Rebuild generated fields around Home Assistant's saved section order.

    A shade owns one grid section. Its opaque key follows registry renames.
    Each floor retains only its own survivors. Never mutate Lovelace storage.
    """
    if not saved:
        return fresh
    previous = saved.get("views", [])
    if not any(isinstance(v, dict) and v.get("graber_floor") for v in previous):
        return saved
    result = deepcopy(fresh)
    floors = {v["path"]: v for v in result["views"] if v.get("graber_floor")}
    extra_views = []
    for old in previous:
        if not old.get("graber_floor"):
            if old.get("path") not in {v.get("path") for v in result["views"]}:
                extra_views.append(deepcopy(old))
            continue
        floor = floors.get(old.get("path"))
        remaining = {s["cards"][0]["order_key"]: s for s in floor["sections"]} if floor else {}
        ordered = []
        for section in old.get("sections", []):
            cards = []
            for card in section.get("cards", []):
                if card.get("type") != "custom:graber-community-shade-card" or not card.get("order_key"):
                    cards.append(deepcopy(card))
                    continue
                current = remaining.pop(card["order_key"], None)
                if current:
                    updated = current["cards"][0]
                    for field in ("grid_options", "visibility"):
                        if field in card:
                            updated[field] = deepcopy(card[field])
                    cards.append(updated)
            if cards or not section.get("cards"):
                ordered.append({**deepcopy(section), "cards": cards})
        if floor:
            floor["sections"] = ordered + list(remaining.values())
        elif ordered:
            extra_views.append({**deepcopy(old), "sections": ordered})
    index = len(floors)
    result["views"][index:index] = extra_views
    return result
