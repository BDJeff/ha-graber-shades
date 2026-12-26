"""Observation-only comparator. Never imports a transport or executes commands."""
from .receiver_policy import ReceiverPolicy
from .route_engine import Planner


class Shadow:
    def __init__(self):
        self.now = 0
        self.policy = ReceiverPolicy(clock=lambda: self.now)
        self.planner = Planner(self.policy, clock=lambda: self.now)

    def event(self, at, motor, *, candidates=None, read=False, source=None,
              success=False, fallback=False, elapsed=None, connect=None, timeout=False,
              established=None, gateway=False, travel=None):
        if at < self.now:
            raise ValueError("Shadow observations must be chronological")
        self.now = at
        if candidates is None:
            self.policy_method(success)(motor, source, elapsed=elapsed, read=read, fallback=fallback,
                connect_seconds=connect, timed_out=timeout, connection_established=established)
            return
        if read:
            attempts = self.policy.attempts(motor, lambda: [dict(r) for r in candidates], read=True)
            try:
                row = next(attempts, None)
                return row["source"] if row else None
            finally:
                attempts.close()
        if gateway and travel is None:
            raise ValueError("Do not infer gateway availability or travel time")
        return self.planner.choices(motor, candidates, gateway, travel or 0)[0]

    def policy_method(self, success):
        return self.policy.success if success else self.policy.failure
