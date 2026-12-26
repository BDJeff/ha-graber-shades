"""Validation and interfaces shared by the controller and test transports."""
from dataclasses import dataclass
from typing import AsyncContextManager, Callable, Protocol


@dataclass(frozen=True, slots=True)
class Measurement:
    bottom: int
    top: int | None = None

    @classmethod
    def from_positions(cls, positions, rails):
        required = {"bottom", "top"} if rails == "dual" else {"bottom"}
        if (rails not in ("single","dual") or not isinstance(positions, dict)
                or set(positions) != required
                or any(type(v) is not int or not 0 <= v <= 100 for v in positions.values())):
            raise ValueError("Transport did not return valid measured rail positions")
        return cls(**positions)

    def positions(self):
        return {"bottom":self.bottom} if self.top is None else {"bottom":self.bottom,"top":self.top}


@dataclass(frozen=True, slots=True)
class Acknowledged:
    """Detached receipt. No client, credential or permission to repeat a write."""
    delay: float
    source: str | None = None
    started: float | None = None


class MotorSession(Protocol):
    async def read(self) -> dict[str,int]: ...
    async def move(self, rail: str, target: int, pin: str, *, authorize: Callable) -> dict[str,int] | Acknowledged: ...


class MotorTransport(Protocol):
    def session(self, shade: dict) -> AsyncContextManager[MotorSession]: ...
