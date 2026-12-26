"""Translate controller changes into idempotent HA notifications."""



def publish_alerts(hass, entry_id, inventory, changes):
    for sid, active in changes:
        from homeassistant.components import persistent_notification
        tag = f"{entry_id}_shade_{sid}"
        if active:
            name = inventory["shades"][sid]["name"]
            message = ", ".join(f"{rail} {value}% ({reason})" for rail,(value,_,reason) in active.items())
            persistent_notification.async_create(hass, f"{name} — {message}",
                title="Shade command status", notification_id=tag)
        else:
            persistent_notification.async_dismiss(hass, tag)
        hass.bus.async_fire("graber_command_status", {
            "tag": tag, "shade_id": sid, "remaining": {r: v[0] for r,v in active.items()}})
