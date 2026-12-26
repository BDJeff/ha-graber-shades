"""Privacy-minimal diagnostics; never export addresses, PINs or household names."""

from . import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    manager = hass.data[DOMAIN][entry.entry_id]
    return {
        "candidate_version": "0.2.2",
        "mode": manager.runtime.mode,
        "proxy_health_observation": manager.health.diagnostics(),
        "inventory_revision": manager.inventory["revision"],
        "shade_count": len(manager.inventory["shades"]),
        "enrolled_count": sum(s["enrolled"] for s in manager.inventory["shades"].values()),
        "receiver_count": len(manager.proxy_status()["receivers"]),
        "signal_interval_seconds": manager.signals.interval,
        "signal_sample_count": len(manager.signals.export()),
        "sampling_state": manager.sample_status["state"],
    }
