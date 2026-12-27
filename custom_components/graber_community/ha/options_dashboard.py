"""Build native Lovelace settings cards using resolved registry IDs."""
from .tuning import keys, kind


def options_views(manager, lookup):
    ids = {key: lookup(kind(key), "tuning:" + key) for key in keys(manager)}
    panel = getattr(manager, "managed_panel", None)
    url = "/" + (panel[0] if panel else "graber-community")

    def group(title, fields, prefix=""):
        rows = [{"entity": ids[prefix+k], "name": name} for k, name in fields
                if ids.get(prefix+k)]
        return {"type": "entities", "title": title, "show_header_toggle": False,
                "entities": rows} if rows else None

    def text(content):
        return {"type": "markdown", "content": content}

    def view(title, path, cards, **extra):
        return dict(title=title, path=path, type="masonry",
                    cards=[card for card in cards if card], **extra)

    only = ids.get("ha_only")
    timing = group("Position checks", [
        ("poll_min_seconds", "Shortest interval (seconds)"),
        ("poll_max_seconds", "Longest interval (seconds)"),
        ("position_reuse_seconds", "Keep positions (seconds)"),
    ])
    basic = [group("Shade control", [("ha_only", "Only Home Assistant moves my shades")])]
    if only and timing:
        basic.extend([
            text("Turn this off if you also use a remote, another app or a voice assistant outside Home Assistant."),
            {"type": "conditional", "conditions": [{"entity": only, "state": "on"}],
             "card": text("Confirmed positions do not expire with time. Background checks continue. "
                          "Movement or uncertainty still requires verification.")},
            {"type": "conditional", "conditions": [{"entity": only, "state": "off"}],
             "card": {"type": "vertical-stack", "cards": [
                 timing, text("Checks slow down when positions stay stable. Set both intervals equal "
                              "for a fixed interval. Cache duration 0 uses the integration default. "
                              "Enter −1 to switch back to Home Assistant only.")]}}
        ])
    elif timing:
        basic.append(timing)
    if (getattr(manager.runtime, "always_validate_position", False) or
            getattr(manager.runtime, "position_freshness_seconds", 1) <= 0):
        basic = [text("Your integration requires fresh checks. Position reuse is disabled."),
                 group("Position checks", [("poll_min_seconds", "Shortest interval (seconds)"),
                                          ("poll_max_seconds", "Longest interval (seconds)")])]
    basic.append({"type": "button", "name": "Advanced settings", "icon": "mdi:tune",
                  "icon_height": "28px", "tap_action": {"action": "navigate",
                  "navigation_path": url + "/advanced"}})

    advanced = [
        group("Routing", [("gateway_enabled", "Allow gateway"),
                          ("transactions", "Maximum simultaneous operations"),
                          ("connect_ceiling_seconds", "Connection timeout cap (seconds)"),
                          ("extra_attempts", "Additional safe attempts")]),
        text("Use 0 for automatic capacity and timeout. Use −1 for all safe alternatives. "
             "The controller never retries an uncertain movement on another receiver."),
        group("Monitoring and recovery", [
            ("signal_seconds", "Signal sampling interval (seconds)"),
            ("cooldown_percent", "Cooldown (% of normal)"),
            ("recovery_delay_percent", "Recovery delay (% of normal)"),
            ("diagnostic_logging", "Detailed connection logs")]),
        text("Receiver limits can reduce learned capacity. Use 0 for automatic. "
             "Recovery also requires permission in the integration settings."),
    ]
    for src, name in sorted(manager.controls.sources.items(), key=lambda item: item[1].casefold()):
        advanced.append(group(name, [("participating", "Use this receiver"),
                                     ("connections", "Connection limit"),
                                     ("allow_recovery", "Allow automatic recovery")], src+"/"))
    if ids.get("restore_defaults"):
        advanced.append({"type": "button", "entity": ids["restore_defaults"],
                         "name": "Restore default settings", "icon": "mdi:restore",
                         "icon_height": "28px", "tap_action": {"action": "perform-action",
                         "perform_action": "button.press", "target": {"entity_id": ids["restore_defaults"]},
                         "confirmation": {"text": "Reset all live settings including receiver overrides?"}}})
    return [view("Options", "options", basic),
            view("Advanced settings", "advanced", advanced,
                 subview=True, back_path=url+"/options")]
