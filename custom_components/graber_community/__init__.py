"""Separate experimental integration: importing this module has no side effects."""

DOMAIN = "graber_community"


async def async_setup(hass, config):
    from .position_action import register_position_action
    register_position_action(hass, DOMAIN)
    return True


async def async_setup_entry(hass, entry):
    if "rail_entity" in entry.data or "peripheral" in entry.data:
        raise ValueError("Trial configuration detected. Restore trial code or use a separate standalone entry.")
    if hass.data.get(DOMAIN) or hass.services.has_service(DOMAIN,"run_schedule"):
        raise ValueError("A shade controller already owns the schedule service")
    # Deferred imports let the hardware-independent core run outside HA.
    from .manager import Manager

    if entry.data.get("migration_digest"):
        from .bootstrap import bootstrap
        await bootstrap(hass,entry)
    manager = Manager(hass, entry)
    await manager.start()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    entry.async_on_unload(entry.add_update_listener(_reload))
    await hass.config_entries.async_forward_entry_setups(entry, ["cover", "sensor", "number", "switch", "button"])
    try:
        from .auto_dashboard import install
        await install(manager)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Automatic Graber dashboard setup unavailable")
    return True


async def _reload(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if await hass.config_entries.async_unload_platforms(entry, ["cover", "sensor", "number", "switch", "button"]):
        manager = hass.data[DOMAIN].pop(entry.entry_id)
        if getattr(manager, "managed_panel", None):
            from .auto_dashboard import remove
            remove(manager)
        await manager.stop()
        return True
    return False
