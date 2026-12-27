# Graber Shades for Home Assistant

Control compatible Graber Bluetooth shades from Home Assistant. Adjust the top and bottom rails independently, set several shades at once, and see which Bluetooth receiver is serving each motor.

**Experimental community integration · 0.2.3**  
This is an independent project. It is not affiliated with Graber, Springs Window Fashions or Home Assistant. Clean Marketplace installation and full standalone movement control still need end-to-end validation. Keep your existing remote available.

<!-- ha-marketplace:exclude-start -->

[![Open Graber Shades in your Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=BDJeff&repository=ha-graber-shades&category=integration)

This opens the **Graber Shades** preview in your Home Assistant instance. Review the repository and confirm installation there. [Manual installation steps](#install-through-marketplace)

<!-- ha-marketplace:exclude-end -->

![Three shade cards showing a top opening, a single rail and a split opening](docs/shade-controls.png)

*Example cards rendered from this integration using fictional rooms and measurements.*

## What it does

- Creates a cover for each confirmed rail. One motor can have one or two rails.
- Generates a **Graber Shades** dashboard with room and floor views. Drag sections in dashboard edit mode to put shades in your preferred order.
- Ranks available Bluetooth paths using observed performance, signal strength, capacity and recent failures. An optional local gateway can handle supported bottom-rail movements.
- Checks positions after movement. A newer command supersedes older verification work. Failed connections can use another receiver before a command is sent.
- Exposes signal and receiver health information, including connection history. Automatic proxy recovery is opt-in and requires compatible restart controls.

## Before you begin

This preview targets Home Assistant Core 2026.12 with Probatio available. Earlier versions are untested. You need a supported Bluetooth motor and a Bluetooth receiver that Home Assistant can use for **active connections**. Hearing a motor advertise does not establish that it can be controlled. A gateway alone cannot provide independent top-rail control. Hardware compatibility varies.

Discovery can run without a cloud account. **Movement requires an authorized motor code** and explicit enrollment. This distribution contains no vendor application credentials, sign-in session, gateway token or motor codes. The optional account sign-in requires an authorized private application profile. If you have neither a profile nor motor authorizations, start with passive discovery and do not expect movement controls to work.

<!-- ha-marketplace:exclude-start -->

## Install through Marketplace

Home Assistant Marketplace replaced HACS in 2026.11. This experimental preview is available by link and is awaiting a clean installation test.

1. Back up Home Assistant. Use an isolated test instance if you already have a shade controller. Never run two active controllers for the same shades.
2. As an administrator, use the button above or open **Settings → Marketplace → Add from link**. Paste `https://github.com/BDJeff/ha-graber-shades` and select **Add**.
3. Connect GitHub if prompted. Choose **Integration** if asked for a type. Open **Graber Shades**, review the installation details and select **Install**.
4. Restart Home Assistant if prompted. If setup does not open automatically, go to **Settings → Devices & services → Add integration** and search for **Graber Shades**.

See [Home Assistant’s Marketplace guide](https://www.home-assistant.io/integrations/marketplace/) for help with custom repositories.

<!-- ha-marketplace:exclude-end -->

## Set up your first shade

Leave **Guide me through discovery** selected. Leave the migration checksum empty on a fresh installation.

1. Optionally sign in once to read the cloud inventory. Leave both fields blank to rely on local discovery. If you have a supported gateway and its local connection details, select the gateway option.
2. Review the detected Bluetooth motors. Only link a gateway record when you can confirm its corresponding motor. Similar room names are insufficient. You can leave a record unlinked.
3. Pick **Single rail** or **Top and bottom rails** for each confirmed motor. If you see an unknown shade, leave it unselected. The integration starts in passive mode.
4. In **Settings → Devices & services → Graber Shades → Configure**, choose operating settings and enable read-only mode. Confirm both positions with the shade stationary.
5. Set the shade name, placement and authorization in the enrollment options. Enable control only for verified shades. Try one small adjustment with the opening clear, then confirm the physical result before scheduling a group.

See the [setup and troubleshooting guide](docs/setup.md) for required credentials, modes, verification and removal.

## Shade names

A name you choose takes priority. Otherwise the integration prefers a nonblank Graber cloud name, then a linked gateway name, then the Bluetooth identifier. Import the cloud inventory again to pick up later cloud renames. Existing custom-looking labels from older versions are preserved when their origin is unknown. Renaming a shade does not change its rail entity IDs.

## Read the Bluetooth dashboard

![Routing matrix showing a gateway choice, three Bluetooth receivers and previous commands](docs/bluetooth-status.png)

*Fictional measurements rendered with the bundled routing card.*

The outlined signal is the strongest recent sample. **Next Command** is the predicted path and may differ because connections can fail even with a strong signal. **Last Command** appears when a prior selection differs. A dash means there is no recent measurement. **Proxy Recovery** shows receiver status. Check capacity and successful connections before considering a restart.

## Automate a morning opening

Replace the example entity IDs with those assigned by your own installation. This Home Assistant script opens the top rail of two shades halfway, leaving the bottom rails closed. Running it will move the shades.

```yaml
alias: Morning light
sequence:
  - action: graber_community.run_schedule
    data:
      routine: morning_light
      targets:
        - position: 0
          entity_id:
            - cover.kitchen_bottom_rail
            - cover.library_bottom_rail
        - position: 50
          entity_id:
            - cover.kitchen_top_rail
            - cover.library_top_rail
mode: single
```

A completed script can mean the request was accepted while the motors are still moving. Wait for the measured positions and check Home Assistant notifications before retrying.

## Get help

[Report a reproducible issue](https://github.com/BDJeff/ha-graber-shades/issues) with the Home Assistant and integration versions, motor type, expected result and a redacted error. Do not attach backups, credentials, account responses, private addresses or raw logs.

## License and credits

[Apache License 2.0](LICENSE). Thanks to Chris Patt for publishing Bluetooth protocol observations. See [credits and third-party licenses](CREDITS.md).
