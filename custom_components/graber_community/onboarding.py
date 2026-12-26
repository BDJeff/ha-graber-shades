"""Guided commissioning. No movement or automatic enrollment."""
import time
import re
from .core.inventory import validate, link, observe_ble, peripheral_code


def scan(doc, advertisements):
    now = time.time()
    for info in advertisements:
        try:
            doc, _ = observe_ble(doc, mac=info.address, name=info.name or "", source=info.source,
                                 seen_at=now, rssi=info.rssi, service_uuids=info.service_uuids or ())
        except (ValueError,TypeError):
            continue
    return doc


def has_cloud(shade):
    return any(s.startswith("cloud:") for s in shade["sources"])


def radio_choices(doc):
    from collections import Counter
    counts = Counter(peripheral_code(s["peripheral"]) for s in doc["shades"].values())
    return {k: label(s) + " · " + s["ble_address"][-5:]
            for k,s in doc["shades"].items() if s["ble_address"]
            and (not peripheral_code(s["peripheral"]) or counts[peripheral_code(s["peripheral"])]==1)}


def label(s):
    title = re.sub(r"[\x00-\x1f<>\x60*_\[\]()\\]", " ", s["name"])[:100]
    return title + " · " + " + ".join(n for yes,n in (
        (has_cloud(s),"Cloud"),(s["ble_address"],"Bluetooth"),(s["gateway_ids"],"Gateway")) if yes)


def review(doc):
    shades=list(doc["shades"].values())
    return dict(cloud=str(sum(has_cloud(s) for s in shades)),
                bluetooth=str(sum(bool(s["ble_address"]) for s in shades)),
                gateway=str(sum(bool(s["gateway_ids"]) for s in shades)),
                inventory="\n\n".join(sorted(label(s) for s in shades)) or "No shades discovered yet")


def associate(doc, radio, record):
    if radio not in radio_choices(doc) or doc["shades"][radio]["gateway_ids"]:
        raise ValueError("Ambiguous association")
    candidate=doc["shades"][record]
    if not candidate["gateway_ids"] or candidate["ble_address"] or has_cloud(candidate):
        raise ValueError("Invalid gateway candidate")
    return link(doc,radio,record,confirmed=True)


def enroll(doc, single, dual):
    from copy import deepcopy
    if set(single)&set(dual) or not (set(single)|set(dual)) <= set(radio_choices(doc)):
        raise ValueError("One verified rail type per radio is required")
    out=deepcopy(doc)
    for ids,kind in ((single,"single"),(dual,"dual")):
        for sid in ids:
            out["shades"][sid].update(rails=kind,enrolled=True)
    return validate(out)
