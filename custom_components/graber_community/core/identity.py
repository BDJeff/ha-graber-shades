"""Observed motor identity is inventory data, independent of receiver ranking."""
import re


def normalize_address(value):
    if isinstance(value, str) and re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        return value.upper()
    return None


def resolve_observed_address(bound, observed):
    """Retain an established identity when another address reuses its name.

    New names bind only when observations identify one address. No address is
    calculated, and a conflict never silently rebinds an established motor.
    Returns the address and any conflicting observed addresses for diagnostics.
    """
    bound = normalize_address(bound)
    choices = {address for value in observed if (address := normalize_address(value))}
    if bound:
        return bound, tuple(sorted(choices - {bound}))
    if len(choices) == 1:
        return next(iter(choices)), ()
    return None, tuple(sorted(choices))
