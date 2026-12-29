"""Authenticated LAN bridge protocol. No household or platform identities."""
import asyncio
import ipaddress
import re
import socket
import time
import hashlib
from contextlib import asynccontextmanager

from ..core.models import Acknowledged, Measurement
from ..core.protocol import DeliveryUncertain, at_target


def private_ip(host):
    address = ipaddress.ip_address(host)
    return (address.is_private and not address.is_loopback and not address.is_link_local
            and not address.is_unspecified and not address.is_multicast and not address.is_reserved
            and not getattr(address, "ipv4_mapped", None))


def validated(data):
    host = data["host"].strip().lower()
    name = data["name"].strip()
    pin = data["fingerprint"].strip().replace(":", "").lower()
    token = data["token"]
    port = data["port"]
    if not name or len(name) > 80 or not name.isprintable():
        raise ValueError("Invalid display name")
    if not re.fullmatch("[0-9a-f]{64}", pin) or not re.fullmatch("[!-~]{1,2048}", token):
        raise ValueError("Invalid credentials")
    if type(port) is not int or not 1 <= port <= 65535 or "%" in host:
        raise ValueError("Invalid endpoint")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or re.fullmatch(r"[.0-9]+", host)
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                           for part in host.split("."))):
            raise ValueError("Invalid hostname") from None
    else:
        if not private_ip(host):
            raise ValueError("Local address required")
    return dict(host=host, port=port, name=name, token=token, fingerprint=pin)


async def local_address(host, port):
    # Resolve once per request and use the checked literal, never a second DNS lookup.
    rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not rows or any(not private_ip(row[4][0]) for row in rows):
        raise ConnectionError("Bridge is not on a private network")
    address = rows[0][4][0]
    return f"[{address}]" if ":" in address else address


class HTTPS:
    def __init__(self, session, config):
        self.session, self.config = session, config

    async def __call__(self, method, path, *, pin=None, timeout=10, authorize=None, connect_timeout=5):
        from aiohttp import Fingerprint, ClientTimeout, ClientConnectorError
        cfg = self.config
        try:
            async with asyncio.timeout(timeout):
                host = await local_address(cfg["host"], cfg["port"])
                url = f"https://{host}:{cfg['port']}{path}"
                headers = {"Authorization": "Bearer " + cfg["token"]}
                if pin is not None:
                    headers.update({"X-Graber-Pin": pin, "X-Graber-Defer-Read": "1"})
                if authorize:
                    authorize()
                async with self.session.request(
                    method, url, headers=headers, allow_redirects=False,
                    ssl=Fingerprint(bytes.fromhex(cfg["fingerprint"])),
                    timeout=ClientTimeout(total=timeout, connect=min(connect_timeout, timeout))
                ) as response:
                    if response.content_length is None or response.content_length > 65536:
                        raise ValueError("Missing or oversized bridge response")
                    return response.status, await response.json()
        except ClientConnectorError:
            raise BeforeSend("Could not connect to bridge") from None
        except PermissionError:
            raise
        except Exception:
            raise ConnectionError("Bridge exchange failed") from None


class BeforeSend(ConnectionError):
    """Transport can positively establish no movement was delivered."""


def capabilities(status, data):
    if status != 200 or not isinstance(data, dict) or data.get("status") != "ready":
        raise ValueError("Bridge is unavailable")
    if data.get("deferred_position_reads") is not True:
        raise ValueError("Deferred reads required")
    if ("protocol_version" not in data and type(data.get("routing_version")) is int
            and data["routing_version"] == 9):
        return {"bottom", "top"}, 1
    if type(data.get("protocol_version")) is not int or data["protocol_version"] != 1:
        raise ValueError("Unknown protocol")
    features = data.get("capabilities")
    capacity = data.get("capacity", 1)
    if (not isinstance(features, list) or not all(isinstance(x, str) for x in features)
            or not {"signals", "cancel_scan", "read"} <= set(features)
            or type(capacity) is not int or not 1 <= capacity <= 64):
        raise ValueError("Invalid bridge capabilities")
    return {"bottom", "top"}.intersection(features), capacity


def identity(cfg):
    return "bridge-" + hashlib.sha256(bytes.fromhex(cfg["fingerprint"])).hexdigest()


def peripheral(shade):
    code = (shade.get("peripheral") or "").upper()
    return code if re.fullmatch("RRBZ_[0-9A-F]{6}", code) else None


class Bridge:
    def __init__(self, config, exchange):
        self.source, self.name = identity(config), config["name"]
        self.exchange = exchange
        self.active = 0
        self.scanning = self.online = False
        self.rails, self.capacity = set(), 1
        self.seen = {}
        self.scan_status = "unknown"
        self.last_scan_success = self.last_scan_error = None
        self.link_state = "unverified"
        self.last_check = 0
        self.last_error = None

    async def health(self):
        self.rails, self.capacity = capabilities(*await self.exchange("GET", "/health"))
        self.online = True
        self.link_state = "ready"
        self.last_check = time.time()
        self.last_error = None

    def _offline(self, error):
        self.online = False
        self.link_state = "offline"
        self.last_check = time.time()
        self.last_error = type(error).__name__

    async def collect(self, max_age):
        if self.active or self.scanning:
            return {}
        self.scanning = True
        try:
            try:
                await self.health()
            except Exception as exc:
                self._offline(exc)
                self.scan_status = "unavailable"
                return {}
            if self.active:
                return {}
            try:
                status, data = await self.exchange("GET", "/signals", timeout=25)
                if status == 409:
                    self.scan_status = "busy"
                    return {}
                if status in (401, 403):
                    raise PermissionError("Signals denied")
                if status != 200 or not isinstance(data, dict):
                    raise ValueError("Signals unavailable")
                age = data.get("age", data.get("age_seconds"))
                signals = data.get("signals")
                if type(age) not in (int, float) or not 0 <= age <= max_age or not isinstance(signals, dict):
                    raise ValueError("Invalid or expired signal report")
            except Exception as exc:
                if self.active:
                    self.scan_status = "interrupted"
                    return {}
                self.scan_status = "failed"
                self.last_scan_error = type(exc).__name__
                if isinstance(exc, PermissionError):
                    self._offline(exc)
                    return {}
                # Only recheck the authenticated transport. Do not retry the
                # scan, touch the motor or refresh previous signal timestamps.
                try:
                    await self.health()
                except Exception as error:
                    self._offline(error)
                return {}
            stamp = time.time() - age
            self.scan_status = "ok"
            self.last_scan_success = stamp
            self.last_scan_error = None
            return {code: (rssi, stamp) for code, rssi in signals.items()
                    if isinstance(code, str) and re.fullmatch("RRBZ_[0-9A-F]{6}", code)
                    and type(rssi) is int and -127 <= rssi < 0}
        finally:
            self.scanning = False

    @asynccontextmanager
    async def open(self, path, shade):
        self.active += 1
        try:
            if self.scanning:
                status, data = await self.exchange("POST", "/signals/cancel", timeout=3)
                if status != 200 or data.get("status") != "paused":
                    raise BeforeSend("Cannot prioritize command")
            yield Session(self, path, shade)
        finally:
            self.active -= 1


class Session:
    def __init__(self, bridge, path, shade):
        self.bridge, self.path, self.shade = bridge, path, shade
        self.prefix = "/shades/" + peripheral(shade) + "/"
        self.write_started = False

    async def read(self):
        status, data = await self.bridge.exchange("GET", self.prefix + "rails",
                                                  timeout=min(45, self.path.get("read_timeout", 45)),
                                                  connect_timeout=self.path["connect_timeout"])
        if status != 200 or not isinstance(data, dict):
            raise ConnectionError("No measured position")
        values = dict(data)
        if self.shade["rails"] == "single" and values.get("top") is None:
            values.pop("top", None)
        try:
            values = Measurement.from_positions(values, self.shade["rails"]).positions()
        except ValueError:
            raise ConnectionError("Invalid bridge measurement") from None
        for rail, value in values.items():
            values[rail] = self.shade["calibration"][rail].get(str(value), value)
        return values

    async def move(self, rail, target, pin, *, authorize):
        if (rail not in ("bottom", "top") or type(target) is not int or not 0 <= target <= 100
                or rail == "top" and self.shade["rails"] != "dual"
                or not isinstance(pin, str) or not re.fullmatch("[0-9a-fA-F]{12}", pin)):
            raise ValueError("Invalid bridge movement")
        if rail not in self.bridge.rails or getattr(authorize, "correction", None) is not None:
            raise BeforeSend("Operation requires a different transport")
        authorize()
        # A paired layout must establish the first endpoint. Only a live,
        # validated measurement can release the second rail without a write.
        if rail == "bottom" and getattr(authorize, "paired_check", False):
            started = time.monotonic()
            try:
                measured = await self.read()
            finally:
                self.precheck_seconds = time.monotonic() - started
            authorize()
            if at_target(measured, rail, target, self.shade["rails"] == "dual"):
                return measured
        self.write_started = True
        try:
            status, data = await self.bridge.exchange(
                "POST", self.prefix + f"{rail}/{target}", pin=pin,
                timeout=45 + self.shade["travel_seconds"], authorize=authorize,
                connect_timeout=self.path["connect_timeout"])
        except BeforeSend:
            self.path.setdefault("_timings", {})["connect_failed"] = True
            self.write_started = False
            raise
        except PermissionError:
            raise
        except Exception:
            raise DeliveryUncertain("Bridge acknowledgement unavailable") from None
        if (status in (400, 409, 503) and isinstance(data, dict)
                and data.get("safe_to_retry") is True):
            self.write_started = False
            raise BeforeSend("Bridge declined before writing")
        if (status != 200 or not isinstance(data, dict) or data.get("accepted") is not True
                or data.get("pending") is not True or data.get("rail") != rail
                or type(data.get("target")) is not int or data["target"] != target
                or type(data.get("command_sent")) is not bool):
            raise DeliveryUncertain("Invalid bridge acknowledgement")
        # command_sent=false is a possible measured no-op, never proof of arrival.
        return Acknowledged(self.shade["travel_seconds"] if data["command_sent"] else 0.)


class NetworkProvider:
    """Join configured bridges with native paths without exposing authentication."""
    def __init__(self, native, bridges, inventory, signals):
        self.native = native
        self.bridges = {}
        for bridge in bridges:
            if bridge.source in self.bridges:
                raise ValueError("Duplicate bridge identity")
            self.bridges[bridge.source] = bridge
        self.inventory = inventory
        self.signals = signals

    def names(self):
        by_code = {}
        for sid, shade in self.inventory()["shades"].items():
            code = peripheral(shade)
            if code:
                by_code[code] = sid if code not in by_code else None
        return by_code

    async def sample(self, enabled):
        active = [b for b in self.bridges.values() if enabled(b.source)]
        results = await asyncio.gather(*(b.collect(self.signals.max_age) for b in active))
        names = self.names()
        samples = {}
        for bridge, rows in zip(active, results):
            for code, reading in rows.items():
                sid = names.get(code)
                if sid:
                    bridge.seen[sid] = (code, reading[1])
                    samples[sid, bridge.source] = [reading]
        return samples

    def eligible(self, bridge, shade):
        sid, code = shade["id"], peripheral(shade)
        seen = bridge.seen.get(sid)
        return (bridge.online and code and seen and seen[0] == code
                and 0 <= time.time() - seen[1] <= self.signals.max_age
                and self.names().get(code) == sid)

    def paths(self, shade):
        paths = list(self.native.paths(shade))
        for b in self.bridges.values():
            if self.eligible(b, shade):
                paths.append(dict(source=b.source, name=b.name, capacity=b.capacity,
                                  move_rails=frozenset(b.rails), atomic_correction=False))
        return paths

    @asynccontextmanager
    async def open(self, path, shade):
        bridge = self.bridges.get(path["source"])
        if bridge and not self.eligible(bridge, shade):
            raise BeforeSend("No current bridge observation")
        async with (bridge or self.native).open(path, shade) as session:
            yield session
