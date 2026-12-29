# Graber Shades release history

## 0.2.5 · December 29, 2026

- Bluetooth routing uses observed response times, connection failures and available receiver capacity to distribute work. Busy paths can yield to available alternatives.
- Position checks use recent Bluetooth broadcasts to track movement and detect conflicts with cached positions. A fresh measurement can still be required before a schedule alert clears.
- Scheduled groups coordinate gateway and Bluetooth work. The integration tracks unresolved rails, rechecks affected motors and clears confirmed targets individually. A newer command supersedes outstanding verification for that motor.
- A command with uncertain delivery is never automatically replayed to try another receiver.
- The README now distinguishes existing installations from clean setup. The [setup guide](docs/setup.md) explains how frequent polling can affect proxy capacity.

**Upgrading.** Back up Home Assistant first. Retain the existing integration entry, update the integration and restart Home Assistant. Reload the dashboard and check positions before running a group. If needed, restore the pre-upgrade backup. See [rollback details](docs/setup.md#roll-back).

**Known limitation.** Automatic account provisioning remains unavailable. Discovery is possible without vendor credentials. Movement requires explicit enrollment and authorized motor codes.

## 0.2.4 · December 27, 2026

Added dashboard options for position checks and receiver settings. A clean Marketplace install in a second home verified passive discovery of eight dual-rail motors and creation of 16 cover entities. This test did not exercise movement.
