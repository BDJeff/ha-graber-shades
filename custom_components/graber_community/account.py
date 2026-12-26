"""One-shot read-only account inventory. Never persist a cloud session."""
from copy import deepcopy
import asyncio
import re
import uuid
from .core.inventory import validate, identity, _new, peripheral_code

URL = "https://api-cloud.ezlo.com/v1/request"


async def read_cloud(session, token, application):
    if not token.strip() or not application.strip() or any(c in token+application for c in "\r\n"):
        raise ValueError("Invalid cloud session")
    async with asyncio.timeout(30):
        async with session.post(URL, headers={"Authorization":"Bearer "+token.strip(),
                "X-App":application.strip()}, allow_redirects=False,
                json={"call":"x_shades_manage","version":"1","params":{"action":"list"}}) as response:
            if response.status != 200:
                raise ValueError("Account inventory unavailable")
            data = await response.json()
    return data["data"]["list"]


def import_cloud(doc, records, now):
    """Match existing physical IDs only. A name alone never grants control."""
    out = deepcopy(validate(doc))
    if not isinstance(records,list):
        raise ValueError("Expected an account inventory")
    keys, names, seen = {}, set(), set()
    for record in records:
        meta = record.get("meta") if isinstance(record,dict) else None
        if not isinstance(meta,dict):
            continue
        peripheral = str(meta.get("peripheralName","")).upper()
        if not re.fullmatch(r"RRBZ_[0-9A-F]{6}",peripheral):
            continue
        uid = str(uuid.UUID(str(record["uuid"])))
        if uid in seen or peripheral in names:
            raise ValueError("Ambiguous account motor")
        names.add(peripheral)
        seen.add(uid)
        source = "cloud:"+uid
        matches = [s for s in out["shades"].values()
                   if source in s["sources"] or peripheral_code(s["peripheral"]) == peripheral]
        if len(matches)>1:
            raise ValueError("Ambiguous motor identity")
        if matches:
            item = matches[0]
            if peripheral_code(item["peripheral"]) != peripheral or any(
                    key.startswith("cloud:") and key != source for key in item["sources"]):
                raise ValueError("Account identity changed")
        else:
            sid = identity("motor",peripheral)
            if sid in out["shades"]:
                raise ValueError("Conflicting motor identity")
            item = _new(sid, str(record.get("name") or peripheral), peripheral=peripheral)
            out["shades"][sid] = item
        if not item["enrolled"] and item["name"].upper() == peripheral and record.get("name"):
            item["name"] = str(record["name"])
        item["sources"][source] = {"seen_at":now,"rssi":None}
        pin = meta.get("devicePinCodeID")
        if isinstance(pin,str) and re.fullmatch("[a-fA-F0-9]{12}",pin):
            keys[item["id"]] = pin
    if records and not seen:
        raise ValueError("No recognizable motor records")
    return validate(out), keys


def unlinked_gateway(doc):
    return [s["id"] for s in validate(doc)["shades"].values()
            if s["gateway_ids"] and not any(x.startswith("cloud:") for x in s["sources"])]
