"""Native HA Bluetooth transport; local and ESPHome routing belongs to HA.

No private scanner internals, hard-coded proxy addresses, adapter restarts,
discovery-time pairing, or connection attempts in passive mode are used here.
"""

import asyncio
import time
from contextlib import asynccontextmanager

from homeassistant.components import bluetooth

from .core.protocol import GattSession
from .core.receiver_policy import ReceiverBusy
from .core.identity import resolve_observed_address


class HABluetoothProvider:
    def __init__(self, hass):
        self.hass = hass

    def paths(self, shade):
        # Version-sensitive HA/Bleak connector access is isolated to this module.
        # This is the same connector interface used by the installed source;
        # the candidate still requires a real-HA compatibility test before pilot.
        result = []
        address, _conflicts = resolve_observed_address(shade.get("ble_address"), ())
        if address is None:
            return result
        for path in bluetooth.async_scanner_devices_by_address(
            self.hass, address, connectable=True
        ):
            scanner = path.scanner
            if scanner.connector is not None:
                getter = getattr(scanner, "get_allocations", None)
                allocation = getter() if callable(getter) else None
                capacity = getattr(allocation, "slots", None)
                result.append(
                    {
                        "source": scanner.source,
                        "name": scanner.name or scanner.source,
                        "connector": scanner.connector,
                        "device": path.ble_device,
                        "capacity": capacity if type(capacity) is int and capacity > 0 else 1,
                    }
                )
        return result

    @asynccontextmanager
    async def open(self, path, shade):
        client = None
        timings = path.setdefault("_timings", {})
        try:
            # Retrying a CONNECTION before any GATT write is safe. Keep this
            # candidate to one attempt; protocol commands themselves never retry.
            timeout = path["connect_timeout"]
            connect_started = time.monotonic()
            async with asyncio.timeout(timeout + 2):
                connector = path["connector"]
                if not connector.can_connect():
                    raise ReceiverBusy("Receiver has no free connection slot")
                client = connector.client(
                    path["device"],
                    disconnected_callback=None,
                    services=None,
                    timeout=timeout,
                    bluez={},
                )
                timings["phase"] = "connect"
                try:
                    await client.connect(pair=False)
                except (Exception, asyncio.CancelledError):
                    timings["connect_failed"] = True
                    raise
                timings["phase"] = "session"
            timings["connect_seconds"] = time.monotonic() - connect_started
            timings["connection_established"] = True
            # Bound a stalled native session, including travel confirmation.
            async with asyncio.timeout(shade["travel_seconds"] + 45):
                yield GattSession(client, shade)
        finally:
            if "connect_seconds" not in timings and client is not None:
                timings["connect_seconds"] = time.monotonic() - connect_started
            if client is not None:
                cleanup = time.monotonic()
                timings["session_seconds"] = max(
                    0., cleanup - connect_started - timings["connect_seconds"])
                try:
                    async with asyncio.timeout(8):
                        await client.disconnect()
                except Exception as exc:
                    timings["cleanup_error"] = type(exc).__name__
                finally:
                    timings["cleanup_seconds"] = time.monotonic() - cleanup
