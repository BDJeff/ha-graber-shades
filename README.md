# Graber Shades for Home Assistant

Control both **standard bottom-up** and **top-down/bottom-up** Graber Bluetooth shades in Home Assistant.

- **Bottom-up** shades have one control for raising and lowering the bottom rail.
- **Top-down/bottom-up** shades have separate top and bottom controls. For example, lower the top to let daylight in while keeping the bottom closed for privacy.

You can mix both types in one routine. If your Bluetooth shades are also paired with a **Graber gateway over Z-Wave**, the integration can use the gateway for supported bottom-rail movements. Independent top-rail control and position verification use Bluetooth.

**Experimental community integration · 0.2.5** · [Release notes](CHANGELOG.md)

This independent project was developed with ChatGPT/Codex. It has no affiliation with Graber, Springs Window Fashions, Ezlo or Home Assistant. Keep your existing remote available.

### What has been tested

- **Ongoing home use.** The maintainer's installation controls 13 motors with 25 rails using previously enrolled devices, Bluetooth receivers and a Graber h2.1 gateway. Twelve motors are paired with the gateway. One uses Bluetooth alone. The motors advertise names beginning with `RRBZ_`. That prefix alone does not establish compatibility. Z-Wave-only shades remain untested.
- **Fresh installation.** In a second home, a clean Marketplace install of 0.2.4 discovered eight dual-rail motors and displayed 16 cover entities in passive mode. This test did not include account linking, active reads or movement. A complete fresh install through authorized movement on 0.2.5 still needs validation.

### Account linking and local control

You can discover shades without signing in. **A Graber username and password alone cannot enable movement in this release.** The optional sign-in reads inventory and requires a separately authorized application profile. Gateway access and Bluetooth motor authorization are separate setup steps.

We are seeking a supported way for owners to authorize both steps during setup, including Bluetooth-only shades. The goal is to keep device credentials on the owner's Home Assistant system and run daily controls locally. This repository contains no vendor application credentials. [What setup saves](docs/setup.md#what-gets-saved)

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
- Tracks unresolved scheduled targets and rechecks their positions after settling. See [schedule verification](docs/schedule-recovery.md).

## Bluetooth coverage

Start with a receiver that can **connect** to a shade. A signal reading tells you the motor can be heard. A successful position read tells you the receiver can talk to it.

1. If Home Assistant’s own adapter reaches every shade, no proxy is required.
2. To extend coverage, use the [ESPHome Bluetooth Proxy installer](https://esphome.io/projects/?type=bluetooth). Connect a supported ESP32 board by USB, choose **Bluetooth Proxy**, follow the installation steps and add the discovered device to Home Assistant through ESPHome. The proxy must support [active Bluetooth connections](https://esphome.io/components/bluetooth_proxy/).
3. Put the receiver near the shades it needs to reach. In **Status**, compare signal levels. Confirm a position read and check **Proxy Recovery** for successful connections. An additional receiver can provide another path or let multiple shades start together.
4. On an always-on Windows PC, [btproxy](https://github.com/yuzi-co/btproxy) offers a general ESPHome-compatible proxy. We also developed a [Windows bridge for Graber shades](docs/windows-bridge.md) that performs motor operations locally. It helped in our installation when a PC could hear the motors but struggled to connect. The bridge software is not yet published. The linked guide explains the tradeoffs and documents the interface.

The integration learns from actual attempts. The strongest signal may belong to a busy receiver or one that has recently failed. There is no need to assign rooms to specific proxies.

## Before you begin

This preview targets Home Assistant Core 2026.12 with Probatio available. Earlier versions are untested. You need a supported Bluetooth motor and a Bluetooth receiver that Home Assistant can use for **active connections**. Hearing a motor advertise does not establish that it can be controlled. A gateway alone cannot provide independent top-rail control. Hardware compatibility varies.

Discovery can run without a cloud account. **Movement requires an authorized motor code** and explicit enrollment. This distribution contains no vendor application credentials, sign-in session, gateway token or motor codes. The optional account sign-in requires an authorized private application profile. If you have neither a profile nor motor authorizations, start with passive discovery and do not expect movement controls to work.

<!-- ha-marketplace:exclude-start -->

## Install through Marketplace

Home Assistant Marketplace replaced HACS in 2026.11. Use the repository link below to install this experimental preview.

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

## Read the Status tab

![Routing matrix showing a gateway choice, three Bluetooth receivers and previous commands](docs/bluetooth-status.png)

*Fictional measurements rendered with the bundled routing card.*

The outlined signal is the strongest recent sample. **Next Command** is the predicted path and may differ because connections can fail even with a strong signal. **Last Command** appears when a prior selection differs. A dash means there is no recent measurement. **Proxy Recovery** shows receiver status. Check capacity and successful connections before considering a restart.

## Choose how to check positions

Open **Graber Shades → Options**. Turn on **Only Home Assistant moves my shades** if all your controls go through Home Assistant. A clean, confirmed position can then be reused without a time limit. Background checks continue. Movement, uncertainty and recovery still require verification.

If you also use a remote or another app directly, leave the switch off. Choose the shortest and longest polling intervals and how long to keep a confirmed position. See [settings and upgrade notes](docs/setup.md#dashboard-options) for details. **Advanced settings** contains routing, diagnostics and receiver controls. **Proxy Recovery** shows status.

**Polling intervals:** Start with the defaults. Polling too often can use up Bluetooth proxy connections and delay shade commands and position checks. If responses slow down after you shorten the intervals, increase them again.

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

## Proxy Recovery

![Example receiver status with signal-independent connection results and capacity](docs/proxy-recovery.png)

Receivers that need attention appear first. Success counts include reads and movement requests since the integration started. **No attempts** means there is no sample yet. **Avg. link** is the mean time to connect when available. A dash means that receiver did not report a timing. [See the phone layout](docs/proxy-recovery-phone.png).

## How this was built

This project was “vibe coded” with ChatGPT and OpenAI Codex. AI assisted with design, implementation, tests and troubleshooting. The integration has been exercised on real shades in one home. Hardware and network conditions vary. Start in read-only mode and verify positions before enabling movement.

## Get help

[Report a reproducible issue](https://github.com/BDJeff/ha-graber-shades/issues) with the Home Assistant and integration versions, motor type, expected result and a redacted error. Do not attach backups, credentials, account responses, private addresses or raw logs.

## License and credits

[Apache License 2.0](LICENSE). Thanks to Chris Patt for publishing Bluetooth protocol observations. See [credits and third-party licenses](CREDITS.md).
