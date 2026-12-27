"""Setup and options for a candidate that starts passive and stays separate.

Motor secrets are held in HA's private config-entry data, never inventory JSON,
dashboard output, form defaults, logs, or diagnostics. Existing remotes/app
associations are not changed. This flow never connects to a motor.
"""

import json
import re
from copy import deepcopy

import probatio as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import selector

from . import DOMAIN
from .core.inventory import validate
from .core.runtime import POSITION_FRESH_SECONDS, POSITION_POLL_SECONDS


def gateway_schema():
    secret = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
    return vol.Schema({
            vol.Required("host"): str, vol.Required("serial"): str, vol.Required("fingerprint"): str,
            vol.Required("user_uuid"): str, vol.Required("local_token"): secret})


class GraberFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        data = {"pins": {}}
        if user_input is not None and user_input.get("migration_digest"):
            from .bootstrap import NAME, load_bundle
            digest = user_input["migration_digest"].strip().lower()
            try:
                path = self.hass.config.path(NAME)
                bundle = await self.hass.async_add_executor_job(lambda: load_bundle(path,digest))
                data.update(rail_bindings=bundle["rail_bindings"],migration_digest=digest,
                            sensor_bindings=bundle.get("sensor_bindings",{}),
                            disabled_batteries=bundle.get("disabled_batteries",[]))
            except (OSError,ValueError,TypeError,KeyError):
                errors["base"]="migration_invalid"
        if user_input is not None and not errors:
            if user_input.get("guided") and not data.get("migration_digest"):
                from .core.inventory import empty
                self.discovery=empty()
                self.skipped=set()
                self.setup_data=data
                return await self.async_step_welcome()
            return self._create(data)
        return self.async_show_form(step_id="user", data_schema=vol.Schema({vol.Optional("guided",default=True):bool,vol.Optional("migration_digest"):str}),errors=errors)

    def _create(self,data):
        return self.async_create_entry(
            title="Graber Shades",
            data=data,
            options={
                "mode": "passive",
                "allowlist": [],
                "signal_interval_seconds": POSITION_POLL_SECONDS,
                "signal_window_seconds": 20,
                "position_poll_seconds": POSITION_POLL_SECONDS,
                "position_freshness_seconds": POSITION_FRESH_SECONDS,
                "always_validate_position": False,
            },
        )

    async def async_step_welcome(self, user_input=None):
        from functools import partial
        from .signin import authenticate, ProfileUnavailable, preview
        from .account import read_cloud
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        import time
        errors={}
        if user_input is not None:
            try:
                if user_input.get("username") or user_input.get("password"):
                    auth=await self.hass.async_add_executor_job(partial(authenticate,self.hass,
                        user_input.get("username",""),user_input.get("password","")))
                    if not auth:
                        raise ValueError
                    records=await read_cloud(async_get_clientsession(self.hass),*auth)
                    self.discovery,_=preview(self.discovery,records,time.time())
            except ProfileUnavailable:
                errors["base"]="profile_unavailable"
            except Exception:
                errors["base"]="sign_in_failed"
            if not errors:
                if user_input.get("gateway"):
                    return await self.async_step_hub()
                return await self._scan()
        secret=selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        return self.async_show_form(step_id="welcome",data_schema=vol.Schema({
            vol.Optional("username"):str,vol.Optional("password"):secret,
            vol.Optional("gateway",default=False):bool}),errors=errors)

    async def async_step_hub(self,user_input=None):
        from .transports.native import validated,exchange
        from .core.inventory import import_gateway
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        import time
        errors={}
        if user_input is not None:
            try:
                cfg=validated(user_input)
                snapshot=await exchange(async_get_clientsession(self.hass),cfg)
                self.discovery=import_gateway(self.discovery,snapshot,gateway_id=cfg["serial"],seen_at=time.time())
                self.setup_data["native_gateways"]={cfg["serial"]:cfg}
            except Exception:
                errors["base"]="gateway_failed"
            if not errors:
                return await self._scan()
        return self.async_show_form(step_id="hub",data_schema=gateway_schema(),errors=errors)

    async def _scan(self):
        from homeassistant.components import bluetooth
        from .onboarding import scan
        self.discovery=scan(self.discovery, bluetooth.async_discovered_service_info(self.hass,connectable=False))
        self.unpaired=sorted(sid for sid,s in self.discovery["shades"].items()
                             if s["gateway_ids"] and not s["ble_address"] and sid not in self.skipped)
        return await self.async_step_associate()

    async def async_step_associate(self,user_input=None):
        from .onboarding import radio_choices,associate,label
        if user_input is not None:
            record=self.unpaired[0]
            if user_input.get("radio","skip")!="skip":
                self.discovery=associate(self.discovery,user_input["radio"],record)
            else:
                self.skipped.add(record)
            self.unpaired.pop(0)
        choices={sid:v for sid,v in radio_choices(self.discovery).items()
                 if not self.discovery["shades"][sid]["gateway_ids"]}
        if not self.unpaired or not choices:
            return await self.async_step_review()
        s=self.discovery["shades"][self.unpaired[0]]
        return self.async_show_form(step_id="associate",description_placeholders={
            "device":label(s),"reference":s["gateway_ids"][0][-6:]},
            data_schema=vol.Schema({vol.Required("radio",default="skip"):
                vol.In({"skip":"Leave unlinked",**choices})}))

    async def async_step_review(self,user_input=None):
        from .onboarding import review,radio_choices,enroll
        errors={}
        if user_input is not None:
            if user_input.get("rescan"):
                self.skipped.clear()
                return await self._scan()
            try:
                self.setup_data["initial_inventory"]=enroll(self.discovery,user_input.get("single",[]),
                                                           user_input.get("dual",[]))
            except ValueError:
                errors["base"]="invalid_rails"
            else:
                return self._create(self.setup_data)
        choices=radio_choices(self.discovery)
        fields={vol.Optional(k,default=[]):cv.multi_select(choices) for k in ("single","dual")} if choices else {}
        fields[vol.Optional("rescan",default=False)]=bool
        return self.async_show_form(step_id="review",description_placeholders=review(self.discovery),
                                    data_schema=vol.Schema(fields),errors=errors)

    async def async_step_bluetooth(self, discovery_info):
        # One inventory manager handles every motor; never one hub per room.
        return await self.async_step_user()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return GraberOptions()


class GraberOptions(config_entries.OptionsFlow):
    @property
    def manager(self):
        return self.hass.data[DOMAIN][self.config_entry.entry_id]

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["sign_in", "settings", "cloud_inventory", "link_motor", "enroll", "proxies", "native_gateway", "network_bridge", "remove_bridge"])

    async def async_step_sign_in(self, user_input=None):
        import time
        from functools import partial
        from .signin import authenticate, preview, ProfileUnavailable
        from .account import read_cloud
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        errors = {}
        if user_input is not None:
            try:
                auth = await self.hass.async_add_executor_job(partial(
                    authenticate, self.hass, user_input["username"], user_input["password"]))
                if not auth:
                    raise ValueError
                records = await read_cloud(async_get_clientsession(self.hass), *auth)
                del auth
                manager = self.manager
                async with manager.lock:
                    now = time.time()
                    doc, summary = preview(manager.inventory, records, now)
                    del records
                    if not self.validation_only:
                        await manager.commit(doc)
                    manager.account_check = dict(summary, checked_at=now)
                    manager.changed()
                    names = [manager.inventory["shades"][sid]["name"] for sid in summary["missing"]]
                self.summary = dict(found=str(summary["found"]),matched=str(summary["matched"]),
                                    missing=", ".join(names) or "None",extra=str(summary["extra"]))
                return await self.async_step_cloud_result()
            except ProfileUnavailable:
                errors["base"]="profile_unavailable"
            except Exception:
                errors["base"]="sign_in_failed"
        secret = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        return self.async_show_form(step_id="sign_in",data_schema=vol.Schema({
            vol.Required("username"):str,vol.Required("password"):secret}),errors=errors)

    validation_only = False

    async def async_step_cloud_result(self, user_input=None):
        if user_input is not None:
            return self.async_abort(reason="check_complete")
        return self.async_show_form(step_id="cloud_result",data_schema=vol.Schema({}),
                                    description_placeholders=self.summary)

    async def async_step_cloud_inventory(self, user_input=None):
        import time
        from .account import import_cloud, read_cloud
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        errors = {}
        if user_input is not None:
            try:
                records = await read_cloud(async_get_clientsession(self.hass),
                    user_input["access_token"], user_input["application_id"])
                async with self.manager.lock:
                    doc, pins = import_cloud(self.manager.inventory, records, time.time())
                    data = deepcopy(dict(self.config_entry.data))
                    existing = data.setdefault("pins", {})
                    pending = data.setdefault("pending_authorizations", {})
                    for sid,pin in pins.items():
                        if sid in existing and existing[sid] != pin:
                            raise ValueError("Review changed motor authorization")
                        if sid not in existing:
                            pending[sid] = pin
                    await self.manager.commit(doc)
                    self.hass.config_entries.async_update_entry(self.config_entry, data=data)
                return self.async_create_entry(title="", data=dict(self.config_entry.options))
            except Exception:
                errors["base"] = "cloud_failed"
        secret = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        return self.async_show_form(step_id="cloud_inventory",data_schema=vol.Schema({
            vol.Required("access_token"):secret,vol.Required("application_id"):str}),errors=errors)

    def _save_bridges(self, rows):
        data = deepcopy(dict(self.config_entry.data))
        data["network_bridges"] = rows
        self.hass.config_entries.async_update_entry(self.config_entry, data=data)
        return self.async_create_entry(title="", data=dict(self.config_entry.options))

    async def async_step_network_bridge(self, user_input=None):
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        from .transports.network import HTTPS, capabilities, identity, validated
        history = {}
        if self.config_entry.data.get("migration_digest"):
            stored = await self.manager.observation_store.async_load() or {}
            history = {e["source"]:e["source"] for e in stored.get("routes",[])
                       if e.get("source") and e.get("source") != "gateway"
                       and not e["source"].startswith("bridge-")
                       and not re.search(r"(?:[A-Fa-f0-9]{2}:){5}[A-Fa-f0-9]{2}",e["source"])}
        errors = {}
        if user_input is not None:
            try:
                cfg = validated(user_input)
                rows = dict(self.config_entry.data.get("network_bridges", {}))
                source = identity(cfg)
                for key, old in rows.items():
                    if key != source and ((old["host"], old["port"]) == (cfg["host"], cfg["port"])
                                          or old["name"].casefold() == cfg["name"].casefold()):
                        raise ValueError("Duplicate bridge")
                previous = rows.get(source,{}).get("history_source")
                selected = user_input.get("history_source") or previous
                if selected:
                    if ((selected != previous and selected not in history)
                            or (previous and selected != previous)
                            or any(key!=source and row.get("history_source")==selected for key,row in rows.items())):
                        raise ValueError("Historical source is unavailable or already claimed")
                    cfg["history_source"] = selected
                exchange = HTTPS(async_get_clientsession(self.hass), cfg)
                capabilities(*await exchange("GET", "/health"))
            except Exception:
                errors["base"] = "network_bridge_failed"
            else:
                rows[source] = cfg
                return self._save_bridges(rows)
        secret = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        return self.async_show_form(step_id="network_bridge", data_schema=vol.Schema({
            **({vol.Optional("history_source"):vol.In(history)} if history else {}),
            vol.Required("name"): str, vol.Required("host"): str,
            vol.Required("port"): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required("fingerprint"): str, vol.Required("token"): secret}), errors=errors)

    async def async_step_remove_bridge(self, user_input=None):
        rows = dict(self.config_entry.data.get("network_bridges", {}))
        if not rows:
            return self.async_abort(reason="no_bridges")
        if user_input and user_input.get("source") in rows:
            del rows[user_input["source"]]
            return self._save_bridges(rows)
        return self.async_show_form(step_id="remove_bridge", data_schema=vol.Schema({
            vol.Required("source"): vol.In({key: cfg["name"] for key, cfg in rows.items()})}))

    async def async_step_native_gateway(self, user_input=None):
        from .transports.native import validated, exchange
        from .core.inventory import import_gateway
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        import time
        errors = {}
        if user_input is not None:
            try:
                cfg = validated(user_input)
                snapshot = await exchange(async_get_clientsession(self.hass), cfg)
                async with self.manager.lock:
                    await self.manager.commit(import_gateway(self.manager.inventory, snapshot,
                        gateway_id=cfg["serial"], seen_at=time.time()))
                data = deepcopy(dict(self.config_entry.data))
                data.setdefault("native_gateways", {})[cfg["serial"]] = cfg
                self.hass.config_entries.async_update_entry(self.config_entry, data=data)
                return self.async_create_entry(title="", data=dict(self.config_entry.options))
            except Exception:
                errors["base"] = "gateway_failed"
        return self.async_show_form(step_id="native_gateway", data_schema=gateway_schema(), errors=errors)

    async def async_step_settings(self, user_input=None):
        errors = {}
        options = self.config_entry.options
        shades = {
            sid: shade["name"]
            for sid, shade in self.manager.inventory["shades"].items()
            if shade["enrolled"]
        }
        if user_input is not None:
            allowlist = user_input.get("allowlist", [])
            if any(not self.config_entry.data.get("pins", {}).get(sid) for sid in allowlist):
                errors["base"] = "missing_authorization"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        **options,
                        **user_input,
                        "position_poll_seconds": user_input.get("position_poll_minutes", 5) * 60,
                    },
                )
        schema = vol.Schema(
            {
                vol.Required("mode", default=options.get("mode", "passive")): vol.In(
                    ["passive", "read_only", "control"]
                ),
                vol.Optional("allowlist", default=options.get("allowlist", [])): cv.multi_select(
                    shades
                ),
                vol.Required(
                    "position_poll_minutes",
                    default=options.get("position_poll_seconds", POSITION_POLL_SECONDS) // 60,
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                vol.Required(
                    "position_freshness_seconds",
                    default=options.get("position_freshness_seconds", POSITION_FRESH_SECONDS),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
                vol.Required(
                    "always_validate_position",
                    default=options.get("always_validate_position", False),
                ): bool,
            }
        )
        return self.async_show_form(step_id="settings", data_schema=schema, errors=errors)

    async def async_step_link_motor(self, user_input=None):
        from .core.inventory import link
        shades = self.manager.inventory["shades"]
        radios = {k:f"{s['name']} ({s['peripheral']})" for k,s in shades.items() if s["ble_address"]}
        records = {k:s["name"]+" · "+("Gateway" if s["gateway_ids"] else "Cloud")
                   for k,s in shades.items() if not s["ble_address"] and not s["enrolled"]}
        if not radios or not records:
            return self.async_abort(reason="no_candidates")
        errors = {}
        if user_input is not None:
            try:
                keep,other=user_input["radio"],user_input["record"]
                if keep not in radios or other not in records:
                    raise ValueError("Selection changed")
                async with self.manager.lock:
                    current = self.manager.inventory
                    a,b = (current["shades"][i] for i in (keep,other))
                    if b["peripheral"] and a["peripheral"] != b["peripheral"]:
                        raise ValueError("Different motor identities")
                    if b["ble_address"] or not a["ble_address"]:
                        raise ValueError("Selection changed")
                    doc=link(current,keep,other,confirmed=user_input["confirm"])
                    data=deepcopy(dict(self.config_entry.data))
                    pending=data.setdefault("pending_authorizations",{})
                    if other in pending:
                        if keep in pending and pending[keep]!=pending[other]:
                            raise ValueError("Conflicting authorization")
                        pending[keep]=pending.pop(other)
                    await self.manager.commit(doc)
                    self.hass.config_entries.async_update_entry(self.config_entry,data=data)
                return self.async_create_entry(title="",data=dict(self.config_entry.options))
            except (ValueError,TypeError,KeyError):
                errors["base"]="invalid_inventory"
        return self.async_show_form(step_id="link_motor",data_schema=vol.Schema({
            vol.Required("radio"):vol.In(radios),vol.Required("record"):vol.In(records),
            vol.Required("confirm",default=False):bool}),errors=errors)

    async def async_step_enroll(self, user_input=None):
        choices = {
            sid: shade["name"]
            for sid, shade in self.manager.inventory["shades"].items()
            if shade["ble_address"]
        }
        if not choices:
            return self.async_abort(reason="no_candidates")
        if user_input is not None:
            self.shade_id = user_input["shade_id"]
            return await self.async_step_shade()
        return self.async_show_form(
            step_id="enroll",
            data_schema=vol.Schema({vol.Required("shade_id"): vol.In(choices)}),
        )

    async def async_step_shade(self, user_input=None):
        shade = self.manager.inventory["shades"][self.shade_id]
        errors = {}
        if user_input is not None:
            pin = user_input.pop("motor_authorization", "").strip()
            try:
                if user_input.get("use_imported"):
                    imported = self.config_entry.data.get("pending_authorizations",{}).get(self.shade_id)
                    if not imported or pin or not user_input.get("enrolled"):
                        raise ValueError("Confirm an imported authorization for an enrolled shade")
                    pin = imported
                if pin and re.fullmatch(r"[0-9a-fA-F]{12}", pin) is None:
                    raise ValueError("Invalid authorization encoding")
                gateways = dict(self.config_entry.options.get("gateway_covers",{}))
                gateways.pop(self.shade_id,None)
                entity = user_input.get("gateway_cover","").strip()
                if entity:
                    from .gateway import valid
                    if entity in gateways.values() or not valid(self.hass,entity):
                        raise ValueError("Invalid dedicated gateway cover")
                    gateways[self.shade_id] = entity
                calibration = json.loads(user_input["calibration"])
                async with self.manager.lock:
                    doc = deepcopy(self.manager.inventory)
                    from .onboarding import radio_choices
                    changed = doc["shades"][self.shade_id]
                    if user_input["enrolled"] and not changed["enrolled"] and self.shade_id not in radio_choices(doc):
                        raise ValueError("Ambiguous radio identity")
                    if user_input["name"].strip() != changed["name"]:
                        changed["name_source"] = "manual"
                    changed.update(
                        name=user_input["name"].strip(),
                        rails=user_input["rails"],
                        enrolled=user_input["enrolled"],
                        travel_seconds=user_input["travel_seconds"],
                        calibration=calibration,
                    )
                    changed["placement"].update(
                        floor=user_input["floor"],
                        room=user_input["room"],
                        zones=[z.strip() for z in user_input["zones"].split(",") if z.strip()],
                    )
                    validate(doc)
                    await self.manager.commit(doc)
                # Store private authorization independently of the inventory.
                options = {
                    **self.config_entry.options,
                    "inventory_revision": self.manager.inventory["revision"],
                }
                options["gateway_covers"] = gateways
                if pin:
                    data = deepcopy(dict(self.config_entry.data))
                    data.setdefault("pins", {})[self.shade_id] = pin
                    data.get("pending_authorizations",{}).pop(self.shade_id,None)
                    # Update data/options together so framework completion does
                    # not enqueue a second reload for the same enrollment.
                    self.hass.config_entries.async_update_entry(
                        self.config_entry, data=data, options=options
                    )
                # Options change/reload also materializes new rail entities.
                return self.async_create_entry(
                    title="",
                    data=options,
                )
            except (ValueError, TypeError, KeyError):
                errors["base"] = "invalid_inventory"
        schema = vol.Schema(
            {
                vol.Optional("gateway_cover",default=self.config_entry.options.get("gateway_covers",{}).get(self.shade_id,"")): str,
                vol.Required("name", default=shade["name"]): str,
                vol.Required(
                    "rails",
                    default=shade["rails"] if shade["rails"] != "unknown" else "single",
                ): vol.In(["single", "dual"]),
                vol.Required("enrolled", default=shade["enrolled"]): bool,
                vol.Required("travel_seconds", default=shade["travel_seconds"]): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=120)
                ),
                vol.Required("calibration", default=json.dumps(shade["calibration"])): str,
                vol.Required("floor", default=shade["placement"]["floor"]): str,
                vol.Required("room", default=shade["placement"]["room"]): str,
                vol.Required("zones", default=", ".join(shade["placement"]["zones"])): str,
                **({vol.Optional("use_imported",default=False):bool}
                   if self.shade_id in self.config_entry.data.get("pending_authorizations",{}) else {}),
                vol.Optional("motor_authorization"): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="shade", data_schema=schema, errors=errors)

    async def async_step_proxies(self, user_input=None):
        """Config-page receiver dashboard plus interval and per-receiver caps."""
        errors = {}
        status = self.manager.proxy_status()
        if user_input is not None:
            try:
                caps = json.loads(user_input["receiver_capacities"])
                async with self.manager.lock:
                    doc = deepcopy(self.manager.inventory)
                    doc["receivers"] = caps
                    validate(doc)
                    await self.manager.commit(doc)
                if user_input["sample_now"]:
                    await self.manager.sample()
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        "automatic_radio_recovery": user_input.get("automatic_radio_recovery", False),
                        "automatic_proxy_recovery": user_input.get("automatic_proxy_recovery", False),
                        "signal_interval_seconds": user_input["signal_interval_minutes"] * 60,
                        "signal_window_seconds": user_input["signal_window_seconds"],
                        "inventory_revision": self.manager.inventory["revision"],
                    },
                )
            except (ValueError, TypeError):
                errors["base"] = "invalid_inventory"
        lines = [
            "| Receiver | HA connected | Capacity | Successes | Safe fallback failures |",
            "|---|---|---|---|---|",
        ]
        for source, item in sorted(status["receivers"].items()):
            lines.append(
                f"| {item['name']} ({source}) | {item.get('connected_to_ha', False)} | {item.get('capacity', 1)} | {item.get('successes', 0)} | {item.get('safe_failures', 0)} |"
            )
        lines += [
            "",
            "Signal matrix (last fresh samples):",
            "| Shade | Receiver | RSSI dBm | Sample timestamp |",
            "|---|---|---|---|",
        ]
        for sample in status["samples"]:
            lines.append(
                f"| {status['shade_names'].get(sample['shade_id'], 'Unknown')} | {sample['source']} | {sample['rssi']} | {sample['sample_at']:.0f} |"
            )
        schema = vol.Schema(
            {
                vol.Required(
                    "signal_interval_minutes", default=status["interval_seconds"] // 60
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                vol.Required("signal_window_seconds", default=status["window_seconds"]): vol.All(
                    vol.Coerce(int), vol.Range(min=5, max=60)
                ),
                vol.Required(
                    "receiver_capacities",
                    default=json.dumps(self.manager.inventory["receivers"]),
                ): str,
                vol.Required("automatic_radio_recovery", default=self.config_entry.options.get(
                    "automatic_radio_recovery", False)): bool,
                vol.Required("automatic_proxy_recovery", default=self.config_entry.options.get(
                    "automatic_proxy_recovery", False)): bool,
                vol.Required("sample_now", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="proxies",
            data_schema=schema,
            errors=errors,
            description_placeholders={"proxy_summary": "\n".join(lines)},
        )
