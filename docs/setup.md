# Setup and troubleshooting

## What gets saved

A new setup begins with an empty inventory. Cloud and Bluetooth records can be reconciled using the motor's advertised peripheral identifier. The integration does not infer an address from a shade name. Two devices reporting the same identifier require investigation. A gateway item stays separate until you confirm the link. A shade can be discovered through Bluetooth and the cloud without appearing on the gateway.

The integration stores inventory, radio identifiers, placements and measurements inside Home Assistant. Protect access to the host and to backups. Use a trusted Home Assistant connection when entering account details.

- **Private cloud sign-in** uses the account once to list shades. The name and cloud motor identity may be saved. The account password and sign-in session are not retained. Sign-in alone does not authorize movement.
- **Application profile** is optional. If you have an authorized OEM application profile, provide the JSON file `.storage/graber_community.app_profile.json` under the Home Assistant configuration directory with the fields `app_key`, `seed` and `application_id`. This is application metadata. Never put a username, password or session token in this file. The project does not distribute a profile.
- **Existing session import** is a separate advanced option. It can stage authorized motor codes for explicit confirmation when enrolling a shade.
- **Gateway** requires its private network address, serial number, certificate SHA-256 fingerprint, user UUID and local token. Verify the certificate through a trusted channel. Local credentials are stored in the private configuration entry.
- **Network Bluetooth bridges** are optional, separately installed services. Configure each using its private address, port, token and verified certificate fingerprint. Do not expose a bridge to the Internet.

## Modes and controls

Open **Settings → Devices & services** and use **Configure** on the Graber Shades entry. Operating settings include position polling and freshness. Receiver options govern signal sampling and optional recovery. Configuration entities on the integration page expose live adjustments. Use conservative settings until you have seen successful reads.

| Mode | What to expect |
| --- | --- |
| Passive | Collect advertisements. Rails without measurements can appear unavailable. |
| Read only | Measure enrolled shades through an available Bluetooth path. No movement. |
| Control | Permit movement for explicitly selected and authorized shades. |

The dashboard is generated during setup. If it has no shade cards, confirm that you enrolled the correct motors and that their cover entities exist. Assign the devices to rooms and floors. Reload your browser after an upgrade if a card is missing. Do not manually register a second copy of the card.

## Common symptoms

**A shade appears twice.** Check the identifiers and sources before linking. A gateway-only record has no confirmed radio association. Leave uncertain matches separate. Do not merge two physical motors to remove a duplicate.

**Strong signal but no position.** Check that the receiver supports active connections, has a free slot and has successfully read a motor recently. Consider another available receiver before changing hardware.

**A movement has an uncertain outcome.** Wait for a fresh measurement. Verify the physical opening if necessary. Avoid sending repeated commands while recovery is in progress.

**No battery value.** The gateway must expose a usable battery report. Some devices are permanently powered. A missing report does not mean the battery is flat.

## Roll back

Pause any automations that address these covers. Record existing entity names and save a backup. Disable the new entry before enabling another controller. If necessary, uninstall Graber Shades from **Settings → Marketplace** and restore the saved Home Assistant backup. Confirm there is a single active owner and compare positions before re-enabling automations.
