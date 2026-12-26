"""Entry-owned Lovelace panel. Never replace a user dashboard or its resources."""
import logging
from pathlib import Path
from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.components.lovelace.dashboard import LovelaceStorage, ConfigNotFound
from homeassistant.helpers.json import cached_json_fragment

LOG = logging.getLogger(__name__)
MODULE = "/graber-community-assets/cards.js"
STATIC = "graber_community:cards_registered"


class GeneratedDashboard(LovelaceStorage):
    """Use native section drag-and-drop and reconcile saved order on each load."""
    def __init__(self, manager, options):
        super().__init__(manager.hass, options)
        self.manager = manager

    async def saved_layout(self, force=False):
        try:
            return await super().async_load(force)
        except ConfigNotFound:
            if self.hass.config.recovery_mode:
                raise
            return None

    async def async_load(self, force=False):
        saved = await self.saved_layout(force)
        if saved and not any(isinstance(v, dict) and v.get("graber_floor")
                             for v in saved.get("views", [])):
            return saved
        controls = self.manager.runtime.mode == "control"
        if saved:
            return self.manager.dashboard_document(controls, saved=saved)["dashboard"]
        return self.manager.dashboard_document(controls)["dashboard"]

    async def async_json(self, force=False):
        return cached_json_fragment(await self.async_load(force))


async def install(manager):
    hass = manager.hass
    if hass.config.recovery_mode or getattr(manager, "managed_panel", None):
        return
    ll = hass.data[LOVELACE_DATA]
    # Never take over a URL used by a user-created dashboard or another panel.
    base = "graber-community"
    url = base
    n = 1
    while url in ll.dashboards or frontend.async_panel_exists(hass, url):
        n += 1
        url = f"{base}-{n}"
    config = dict(id=f"graber_community_{manager.entry.entry_id}", url_path=url,
                  title="Graber Shades", icon="mdi:roller-shade",
                  show_in_sidebar=True, require_admin=False, mode="storage")
    view = GeneratedDashboard(manager, config)
    if STATIC not in hass.data:
        asset = Path(__file__).parent / "www" / "graber-community-cards.js"
        await hass.http.async_register_static_paths([StaticPathConfig(MODULE, str(asset), False)])
        hass.data[STATIC] = True
    if url in ll.dashboards or frontend.async_panel_exists(hass, url):
        raise ValueError("Dashboard path changed during setup")
    frontend.add_extra_js_url(hass, MODULE)
    ll.dashboards[url] = view
    try:
        frontend.async_register_built_in_panel(
            hass, "lovelace", frontend_url_path=url, sidebar_title=config["title"],
            sidebar_icon=config["icon"], show_in_sidebar=True, require_admin=False,
            config={"mode": "storage"})
    except Exception:
        if ll.dashboards.get(url) is view:
            del ll.dashboards[url]
        frontend.remove_extra_js_url(hass, MODULE)
        raise
    manager.managed_panel = (url, view)


def remove(manager):
    registered = getattr(manager, "managed_panel", None)
    if not registered:
        return
    url, view = registered
    hass = manager.hass
    ll = hass.data.get(LOVELACE_DATA)
    if ll is not None and ll.dashboards.get(url) is view:
        frontend.async_remove_panel(hass, url)
        del ll.dashboards[url]
        frontend.remove_extra_js_url(hass, MODULE)
    manager.managed_panel = None
