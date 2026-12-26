"""Small GATT protocol boundary; there are no room names or motor IDs here.

UUIDs/bytes match the existing home's observed rail operations and are also
documented by the independently published community controller. This candidate
implements individual rail targets, not arbitrary simultaneous TDBU layouts.
An acknowledged write is NOT a position measurement. A failed/uncertain write
is never replayed on another receiver. Physical compatibility needs a pilot.
"""

import asyncio
from dataclasses import dataclass
import re
import time
from statistics import median
from .models import Acknowledged

PRIMARY = "de8a5aac-a99b-c315-0c80-60b63a869124"
UPPER = "375b4079-d234-4631-9592-65c87174410c"
POSITION = {
    "bottom": "ebc1ed9c-e9e1-4db3-a8f5-ff249944b442",
    "top": "900eeaeb-0f27-4808-809c-4026a8fd7d5a",
}
TARGET = {
    "bottom": "3ead2b49-abbc-4602-ac80-54d4b5687bac",
    "top": "a506fbb1-9777-4e43-aa13-67d1bab6c0a1",
}
COMMAND = {
    "bottom": "5b026510-4088-c297-46d8-be6cb63a8691",
    "top": "bb27521d-2fd4-4187-af9f-5d0780238d7e",
}


class SafeExhausted(ConnectionError):
    """All alternatives failed before a possibly effective movement write."""


class DeliveryUncertain(RuntimeError):
    """Stop instead of choosing a second transport after a possibly sent write."""


class VerificationPending(DeliveryUncertain):
    """Acknowledged execute followed by a failed position read."""


class NotConfirmed(RuntimeError):
    """Communication worked, but measured rails did not reach the target."""


def matches(measured, target):
    return (
        type(measured) is int
        and type(target) is int
        and 0 <= measured <= 100
        and 0 <= target <= 100
        and abs(measured - target) <= 1
    )


def at_target(values, rail, target, dual):
    return matches(values.get(rail), target) and (
        not dual or rail != "bottom" or target != 100 or matches(values.get("top"), 0))


def settle_delay(travel, distance, previous, retries):
    """Bound read-only followups. A second extension requires progress."""
    if retries >= 2 or (previous is not None and distance >= previous):
        return None
    return min(travel, max(3., travel * distance / 100 + 2))


def first_check(travel, motion):
    """Use stroke and same-direction confirmation history only for the first read."""
    if motion is None or getattr(motion, "initial", None) is None or motion.invalid:
        return travel
    nominal = travel * motion.distance / 100
    samples = [elapsed * min(1, motion.distance / distance)
               for direction, distance, elapsed, _, _ in motion.history
               if direction == motion.direction and distance > 0]
    return min(travel, max(nominal, median(samples) if samples else nominal))


class PendingPosition:
    """No client, credential or write operation survives the transport lease."""

    def __init__(self, rail, target, travel, motion, sleep, *, dual=False):
        self.travel, self.dual = travel, dual
        self.initial = None
        self.previous, self.retries = None, 0
        self.rail, self.target, self.motion, self.sleep = rail, target, motion, sleep
        now = time.monotonic()
        self.deadline = now + travel
        self.due = now + first_check(travel, motion)

    async def verify(self, read, release=None):
        while True:
            delay = max(0, self.due - time.monotonic())
            if release is None:
                await self.sleep(delay)
            elif await release(delay, self.sleep):
                return self
            try:
                measured = await read()
            except Exception:
                # An early lost read is inconclusive. Release the link and
                # re-rank at full travel before declaring verification pending.
                if release is not None and self.due < self.deadline:
                    self.due = self.deadline
                    return self
                raise VerificationPending("Command sent, verification pending") from None
            confirmed = at_target(measured, self.rail, self.target, self.dual)
            if confirmed:
                break
            if not self.retries and self.due < self.deadline and time.monotonic() < self.deadline:
                self.due = self.deadline
                continue
            value = measured.get(self.rail)
            if self.rail != "bottom" or type(value) is not int or value == self.initial:
                break
            distance = abs(value - self.target)
            delay = settle_delay(self.travel, distance, self.previous, self.retries)
            if delay is None:
                break
            self.previous = distance
            self.retries += 1
            self.due = time.monotonic() + delay
            if release is not None:
                return self
        if self.motion is not None:
            self.motion.observe(measured, self.motion.intent.clock(), settled=confirmed)
        if not confirmed:
            error = NotConfirmed("Measured rail position is outside the one-percent tolerance")
            if time.monotonic() >= self.deadline:
                error.measured = dict(measured)
                error.measured_at = self.motion.intent.clock() if self.motion is not None else time.time()
            raise error
        return measured


@dataclass(frozen=True)
class TopEndpoint:
    """Exact top observation plus the earlier, unchanged lower endpoint."""
    top: int
    bottom_at: float


@dataclass(frozen=True)
class FullOpen:
    """Only the lower endpoint was measured. The upper position is inferred."""
    bottom: int


class GattSession:
    """The injected client supplies services/read_gatt_char/write_gatt_char.

    Injection keeps protocol tests hardware free and supports local or proxy
    Bleak clients without making this module depend on Home Assistant.
    """

    def __init__(self, client, shade, *, sleep=asyncio.sleep):
        self.client, self.shade, self.sleep = client, shade, sleep
        self.write_started = False
        self.raw_positions = {}
        self.phase = "session"
        self.rail_seconds = {}
        self.read_shadow = None
        self.precheck_seconds = 0.
        self.precheck_failed = False
        self.release_on_demand = None

    def _part(self, rail, uuid, prop):
        service = self.client.services.get_service(PRIMARY if rail == "bottom" else UPPER)
        characteristic = service.get_characteristic(uuid) if service else None
        if characteristic is None or prop not in characteristic.properties:
            raise ValueError("Required Graber characteristic is unavailable")
        return characteristic

    async def read(self):
        return await self._read_rails(("bottom", "top") if self.shade["rails"] == "dual" else ("bottom",))

    async def read_full_open(self, current):
        if self.shade["rails"] != "dual":
            return await self.read()
        values = await self._read_rails(("bottom",))
        if (self.raw_positions["bottom"] == values["bottom"] == 100
                and self.shade["calibration"]["top"].get("0", 0) == 0 and current()):
            return FullOpen(values["bottom"])
        values.update(await self._read_rails(("top",)))
        return values

    async def read_endpoint(self, proof):
        # Only the detached verifier may supply a proof. Keep movement
        # prechecks, corrections, near misses and all other reads complete.
        if self.shade["rails"] != "dual":
            return await self.read()
        values = await self._read_rails(("top",))
        stamp = proof(values["top"])
        if stamp is not None:
            return TopEndpoint(values["top"], stamp)
        values.update(await self._read_rails(("bottom",)))
        return values

    async def _read_rails(self, rails):
        values = {}
        for rail in rails:
            part = self._part(rail, POSITION[rail], "read")
            self.phase = "read_" + rail
            # Predict before the second GATT read. An observer error must
            # never affect the transaction or replace its original error.
            observation = None
            if self.read_shadow and len(self.rail_seconds) == 1 and rail not in self.rail_seconds:
                try:
                    shadow, source, clock = self.read_shadow
                    first, duration = next(iter(self.rail_seconds.items()))
                    observation = (first, duration, shadow.predict(first, duration, clock()))
                except Exception:
                    pass
            start = time.monotonic()
            failed = None
            try:
                payload = await self.client.read_gatt_char(part)
                if len(payload) == 1 and payload[0] <= 100:
                    failed = False
            except Exception:
                failed = True
                if not self.write_started:
                    self.precheck_failed = True
                raise
            finally:
                self.rail_seconds[rail] = time.monotonic() - start
                if observation is not None and failed is not None:
                    try:
                        first, duration, prediction = observation
                        shadow.record(clock(), first, duration, failed, prediction, self.shade["id"], source)
                    except Exception:
                        pass
            if len(payload) != 1 or payload[0] > 100:
                raise ValueError("Invalid measured rail position")
            value = payload[0] if rail == "bottom" else 100 - payload[0]
            self.raw_positions[rail] = value
            values[rail] = self.shade["calibration"][rail].get(str(value), value)
        return values

    async def move(self, rail, target, pin, *, authorize):
        if rail not in ("bottom", "top") or rail == "top" and self.shade["rails"] != "dual":
            raise ValueError("Unsupported rail")
        if type(target) is not int or not 0 <= target <= 100:
            raise ValueError("Position must be an integer from 0 through 100")
        if not isinstance(pin, str) or re.fullmatch(r"[0-9a-fA-F]{12}", pin) is None:
            raise ValueError("A six-byte motor authorization value is required")
        start = time.monotonic()
        before = getattr(authorize, "clock", time.time)()
        try:
            measured = await self.read()
        finally:
            self.precheck_seconds = time.monotonic() - start
        self.phase = "validate"
        evidence = getattr(authorize, "correction", None)
        if evidence is not None and not evidence.unchanged(measured):
            raise PermissionError("Correction superseded by measured movement")
        paired = False
        if matches(measured[rail], target):
            top = getattr(authorize, "next_top", None)
            if (rail != "bottom" or target == 100 or "top" not in measured
                    or evidence is not None or self.write_started
                    or not getattr(self, "allow_top_continuation", False)
                    or type(top) is not int or not 0 <= top <= 100
                    or matches(measured["top"], top)):
                return measured
            # Use this session's fresh pair. All travel and characteristic
            # checks below now apply to the requested top endpoint.
            rail, target, paired = "top", top, True
        other = measured.get("top" if rail == "bottom" else "bottom", 0)
        # A display correction must never increase physical travel allowance.
        # Be conservative if raw and calibrated openings differ.
        other = max(other, self.raw_positions.get("top" if rail == "bottom" else "bottom", 0))
        # Bottom control delegates rail coordination to the motor, just as
        # the gateway does. Explicit top movement retains its travel bound.
        if rail == "top" and target + other > 100:
            raise ValueError("Requested rail opening overlaps the other rail")
        auth = self._part("bottom", COMMAND["bottom"], "write")
        target_part = self._part(rail, TARGET[rail], "write")
        execute = self._part(rail, COMMAND[rail], "write")
        # Recheck policy after connect/read, immediately before the first write.
        authorize()
        if paired:
            authorize.continue_top(measured)
        setting_target = False
        try:
            self.phase = "authorize"
            self.write_started = True
            await self.client.write_gatt_char(
                auth, bytes([0x38]) + bytes.fromhex(pin), response=True
            )
            await self.sleep(0.30)
            authorize()
            raw = target if rail == "bottom" else 100 - target
            motion = getattr(authorize, "motion", None)
            if motion is not None:
                motion.prepare(measured)
            self.phase = "target"
            setting_target = True
            await self.client.write_gatt_char(target_part, bytes([raw]), response=True)
            setting_target = False
            await self.sleep(0.15)
            authorize()
            if motion is not None:
                motion.execute()
            self.phase = "execute"
            await self.client.write_gatt_char(execute, b"\x14", response=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Do not echo client exceptions: some clients include private data.
            failure = DeliveryUncertain("Command delivery is uncertain; no automatic retry")
            if setting_target:
                failure.unexecuted_target = dict(measured)
            raise failure from None
        plan = PendingPosition(rail, target, self.shade["travel_seconds"], motion, self.sleep, dual=self.shade["rails"] == "dual")
        plan.initial = measured[rail]
        if getattr(authorize, "background_verification", False):
            if (rail == "top" and evidence is None and not paired
                    and hasattr(authorize, "closed_bottom_at")
                    and measured.get("bottom") == self.raw_positions.get("bottom") == 0):
                authorize.closed_bottom_at = before
            return Acknowledged(max(0., plan.due - time.monotonic()))
        return await plan.verify(self.read, self.release_on_demand)
