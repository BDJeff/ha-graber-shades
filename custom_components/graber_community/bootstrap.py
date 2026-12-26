"""One-time, local, passive-only migration. Never invoke any device service."""
import hashlib
import json
from pathlib import Path
import re

from .core.inventory import validate
from .core.migration import check_bindings, check_registry
from .core.storage import InventoryStore

NAME = "graber_community_migration.json"


def load_bundle(path, digest):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16_777_216:
        raise ValueError("Invalid migration file")
    raw = path.read_bytes()
    if not re.fullmatch("[a-f0-9]{64}", digest) or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Migration file changed")
    doc = json.loads(raw)
    if (set(doc)-{"inventory","rail_bindings","observations","version","position_reuse_seconds","sensor_bindings","disabled_batteries"}
            or doc.get("version") != 1):
        raise ValueError("Unexpected migration data")
    if "position_reuse_seconds" in doc:
        from .core.live import Settings
        Settings().change("position_reuse_seconds", doc["position_reuse_seconds"])
    if not {"inventory","rail_bindings","observations"} <= set(doc):
        raise ValueError("Unexpected migration data")
    from .core.gateway_telemetry import disabled_keys
    disabled_keys(doc.get("disabled_batteries",[]),doc.get("sensor_bindings",{}))
    inv=validate(doc["inventory"])
    if inv["revision"] != 0 or not doc["rail_bindings"] or set(doc["rail_bindings"]) != {
            sid for sid,s in inv["shades"].items() if s["enrolled"]}:
        raise ValueError("Incomplete enrollment")
    check_bindings(doc["rail_bindings"],inv)
    obs=doc["observations"]
    if obs.get("version")!=1 or set(obs)-{"version","events","routes","limits","probes","moves",
            "read_shadow","breaker","travel","last_commands"}:
        raise ValueError("Unexpected history data")
    return doc


async def bootstrap(hass,entry):
    """Refuse overwrites. A restart after a successful import never re-seeds."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.storage import Store
    from . import DOMAIN
    digest=entry.data.get("migration_digest")
    if not digest:
        return
    prefix=f"{DOMAIN}.{entry.entry_id}"
    marker=Store(hass,1,prefix+".migration",atomic_writes=True)
    done=await marker.async_load()
    if done is not None:
        if done!={"digest":digest}:
            raise ValueError("Existing migration differs")
        return
    if entry.options.get("mode")!="passive" or entry.options.get("allowlist"):
        raise ValueError("Import requires passive mode")
    path=hass.config.path(NAME)
    doc=await hass.async_add_executor_job(lambda:load_bundle(path,digest))
    if doc.get("disabled_batteries",[])!=entry.data.get("disabled_batteries",[]):
        raise ValueError("Disabled battery manifest changed")
    if doc["rail_bindings"]!=entry.data.get("rail_bindings"):
        raise ValueError("Binding manifest changed")
    from .core.gateway_telemetry import check_sensors
    if doc.get("sensor_bindings",{}) != entry.data.get("sensor_bindings",{}):
        raise ValueError("Sensor binding manifest changed")
    check_sensors(doc.get("sensor_bindings",{}),er.async_get(hass),entry.entry_id,DOMAIN)
    check_registry(doc["rail_bindings"],doc["inventory"],er.async_get(hass),entry.entry_id,DOMAIN)
    inv=InventoryStore(hass.config.path(".storage",prefix+".inventory.json"))
    observations=Store(hass,1,prefix+".receiver_observations",atomic_writes=True)
    if "position_reuse_seconds" in doc:
        from .core.live import Settings
        tuning = Store(hass,1,prefix+".tuning",atomic_writes=True)
        settings = Settings()
        settings.change("position_reuse_seconds",doc["position_reuse_seconds"])
        prior = await tuning.async_load()
        if prior is not None and prior.get("values") != settings.data["values"]:
            raise ValueError("Existing settings differ")
    existing=await hass.async_add_executor_job(inv.load)
    hist=await observations.async_load()
    if hist is not None and hist!=doc["observations"]:
        raise ValueError("History already exists")
    if existing["revision"] and existing!=dict(doc["inventory"],revision=1):
        raise ValueError("Inventory already exists")
    if not existing["revision"]:
        await hass.async_add_executor_job(lambda:inv.save(doc["inventory"],expected_revision=0))
    if hist is None:
        await observations.async_save(doc["observations"])
    if "position_reuse_seconds" in doc and prior is None:
        await tuning.async_save(settings.data)
    await marker.async_save({"digest":digest})
