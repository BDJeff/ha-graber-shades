"""Pinned local hub, explicit association, no scene or favorite calls."""
import asyncio
import ipaddress
import re
import uuid


def validated(data):
    ip = ipaddress.ip_address(data["host"])
    if (ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_unspecified
            or ip.is_multicast or ip.is_reserved or ip.is_link_local):
        raise ValueError("Expected a local gateway address")
    if not re.fullmatch("[a-fA-F0-9]{64}", data["fingerprint"]):
        raise ValueError("Expected a SHA256 certificate fingerprint")
    if not all(isinstance(data[k], str) and data[k].strip() for k in ("serial","user_uuid","local_token")):
        raise ValueError("Missing gateway setting")
    if "/" in data["serial"]:
        raise ValueError("Invalid gateway ID")
    return dict(data)


async def operate(rpc, config, device=None, target=None, authorize=None):
    await rpc("hub.offline.login.ui", {"user":config["user_uuid"], "token":config["local_token"]})
    info = await rpc("hub.info.get", {})
    if str(info.get("serial", "")) != config["serial"]:
        raise ValueError("Gateway identity changed")
    inventory = {}
    for kind in ("devices", "items"):
        result = await rpc(f"hub.{kind}.list", {})
        rows = result[kind] if isinstance(result, dict) else result
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError("Invalid gateway inventory")
        inventory[kind] = rows
    if device is None:
        return inventory
    if type(target) is not int or not 0 <= target <= 100:
        raise ValueError("Invalid bottom target")
    motor, = [r for r in inventory["devices"] if r.get("_id")==device and r.get("category")=="window_cov"]
    item, = [r for r in inventory["items"] if r.get("deviceId")==motor["_id"]
             and r.get("name")=="dimmer" and r.get("hasSetter") is True]
    if not item.get("_id"):
        raise ValueError("Invalid item")
    authorize()
    await rpc("hub.item.value.set", {"_id":item["_id"], "value":target})


async def exchange(session, settings, *args):
    from aiohttp import Fingerprint
    cfg = validated(settings)
    pin = Fingerprint(bytes.fromhex(cfg["fingerprint"]))
    async with asyncio.timeout(40):
        async with session.ws_connect(f"wss://{cfg['host']}:17000/", ssl=pin) as ws:
            async def rpc(method, params):
                rid = str(uuid.uuid4())
                await ws.send_json({"id":rid,"method":method,"params":params})
                while True:
                    response = await ws.receive_json()
                    if response.get("id") == rid:
                        if response.get("error") or "result" not in response:
                            raise RuntimeError("Gateway RPC rejected")
                        return response["result"]
            return await operate(rpc, cfg, *args)


class Gateways:
    """Never guess between multiple associations for a motor."""
    def __init__(self, session, configs, inventory, external=None):
        self.session, self.configs, self.inventory = session, configs, inventory
        self.external = external
        self.lock = asyncio.Lock()

    def linked(self, sid):
        refs = self.inventory()["shades"][sid]["gateway_ids"]
        return [(self.configs[key], device) for ref in refs for key, sep, device in [ref.partition("/")]
                if sep and device and key in self.configs]

    def available(self, sid):
        if self.external and sid in self.external.covers:
            return self.external.available(sid)
        return len(self.linked(sid)) == 1

    async def send_checked(self, sid, target, authorize):
        if self.external and sid in self.external.covers:
            authorize()
            return await self.external.send(sid, target)
        (settings, device), = self.linked(sid)
        from ..core.protocol import SafeExhausted
        dispatched = False

        def before_write():
            nonlocal dispatched
            authorize()
            dispatched = True

        try:
            await exchange(self.session, settings, device, target, before_write)
        except PermissionError:
            raise
        except Exception as error:
            if dispatched:
                from ..core.protocol import DeliveryUncertain
                raise DeliveryUncertain("Gateway write outcome unknown") from error
            raise SafeExhausted("Gateway failed before dispatch") from error
