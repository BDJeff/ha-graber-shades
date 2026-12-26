"""Compatibility for the original public core API."""
from .receiver_capacity import AdaptiveSlots as PrioritySlots
from .controller import (ShadeController,
                         POSITION_POLL_SECONDS, POSITION_FRESH_SECONDS)


class Runtime(ShadeController):
    """Legacy callers expect a measured result. HA uses ShadeController directly."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("background_verification", False)
        super().__init__(*args, **kwargs)
