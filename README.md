# Graber Shades for Home Assistant

Control **standard bottom-up** and **top-down/bottom-up** Graber Bluetooth shades together in Home Assistant.

- **Standard bottom-up** shades have one control for raising or lowering the bottom rail.
- **Top-down/bottom-up** shades have independent controls for both rails. Lower the top to let daylight in while keeping the bottom closed for privacy.

You can mix both types in one routine. If your Bluetooth shades are also paired with a **Graber gateway over Z-Wave**, the integration can use the gateway for supported bottom-rail movements. Independent top-rail control and position verification use Bluetooth.

**Tested hardware** · Testing is limited to standard bottom-up and top-down/bottom-up shades in one home with a Graber h2.1 gateway. The tested motors advertise Bluetooth names beginning with `RRBZ_`. This prefix doesn’t identify an exact model or guarantee compatibility. We haven’t tested Z-Wave-only shades. The gateway handles the Z-Wave connection.

**Experimental community integration · 0.2.3**  
This is an independent project created using ChatGPT/Codex. It is not affiliated with Graber, Springs Window Fashions or Home Assistant. Clean Marketplace installation and full standalone movement control still need end-to-end validation. Keep your existing remote available.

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

## Choosing a Bluetooth receiver

Start with Home Assistant’s built-in or USB Bluetooth adapter if it reaches every shade. **Test a position read.** A receiver can hear a motor’s broadcasts and still fail to connect.

| Option | When to use it |
| --- | --- |
| [ESPHome Bluetooth Proxy for ESP32](https://esphome.io/projects/?type=bluetooth) | Place a small, always-on receiver near shades that are hard to reach. Use the installer with a supported board, add it to Home Assistant through ESPHome and check that [active connections](https://esphome.io/components/bluetooth_proxy/) are enabled. |
| [btproxy for Windows](https://github.com/yuzi-co/btproxy) | Use an existing PC as a general ESPHome-compatible receiver for shades and other Bluetooth devices. |
| [Graber Windows bridge](#graber-windows-bridge) | A shade-specific alternative in testing. The Windows application is not yet available for download. |

If one area has frequent failures, compare successful connections in **Proxy Recovery** before and after moving a receiver. Another receiver can provide a fallback and may let more shades start moving together.

### Graber Windows bridge

We built this bridge after a Windows PC could hear the motors but repeatedly failed to connect through a general proxy. The bridge handles each Bluetooth operation on the PC. Home Assistant chooses the route and verifies the result. We saw better results in one installation, but radio resets and traffic also changed. A different adapter or driver may work well with btproxy.

The [Home Assistant bridge client](custom_components/graber_community/transports/network.py) communicates over local HTTPS using a pinned certificate and a bearer token. The separate Windows project is still being tested. You can use the integration without it.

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
4. In **Settings → Devices & services → Graber Shades → Configure**, choose operating settings and enable read-only mode. Confirm the position of each available rail while the shade is stationary.
5. Set the shade name, placement and authorization in the enrollment options. Enable control only for verified shades. Try one small adjustment with the opening clear, then confirm the physical result before scheduling a group.

See the [setup and troubleshooting guide](docs/setup.md) for required credentials, modes, verification and removal.

## Shade names

A name you choose takes priority. Otherwise the integration prefers a nonblank Graber cloud name, then a linked gateway name, then the Bluetooth identifier. Import the cloud inventory again to pick up later cloud renames. Existing custom-looking labels from older versions are preserved when their origin is unknown. Renaming a shade does not change its rail entity IDs.

## How reliable are battery readings?

**Battery percentages for shades and remotes can be inaccurate or out of date.** When available, the integration displays the value reported through the Graber gateway. It does not measure the battery directly.

If a shade stops responding or a remote works intermittently, check the battery or charge level even if Home Assistant shows a high percentage. Before replacing batteries based on a low reading alone, check the device itself. Treat battery alerts as a reminder to check.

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

## How this project was built

We “vibe coded” the integration with ChatGPT and OpenAI Codex, using them for design, implementation, testing and troubleshooting. Start in read-only mode to check your own setup.

## License and credits

[Apache License 2.0](LICENSE). Thanks to Chris Patt for publishing Bluetooth protocol observations. See [credits and third-party licenses](CREDITS.md).
