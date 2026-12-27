# Windows Bluetooth bridge for Graber Shades

The optional bridge is a Windows program that uses the PC’s Bluetooth adapter to talk to nearby Graber motors. It is a separate process from Home Assistant. **This page documents the interface. The Windows application and installer have not been published.** The [integration client](../custom_components/graber_community/transports/network.py) is included in this repository.

## Which receiver should I use?

| Receiver | How it connects | When to use it |
| --- | --- | --- |
| ESP32 with [ESPHome Bluetooth Proxy](https://esphome.io/projects/?type=bluetooth) | Home Assistant’s ESPHome and Bluetooth integrations | A small, always-on receiver positioned near the shades. Enable active connections. |
| Windows PC running [btproxy](https://github.com/yuzi-co/btproxy) | ESPHome-compatible protocol over the local network | A PC you already leave running. Home Assistant can use this receiver for other compatible Bluetooth devices too. |
| Windows PC running the Graber bridge | Graber-specific HTTPS requests on the private network | A dedicated receiver when generic Bluetooth connections repeatedly fail, or when you want to implement the interface below. |

The ESP32 firmware runs on microcontrollers. On Windows, btproxy implements a compatible interface using the Windows Bluetooth stack. With a general proxy, Home Assistant handles individual Bluetooth operations remotely. With the Graber bridge, Windows handles the motor session locally, including the rail reads and write. Home Assistant still decides which receiver to use, checks authorization and schedules later verification.

In the development installation, a Windows receiver continued to hear advertisements even when connections repeatedly failed. The bridge worked more reliably there after a radio reset. Adapter resets, request volume and software changes overlapped, so this was not a controlled comparison. Both approaches depend on the same radio and driver. A different adapter, driver or newer PC may work well with btproxy. Try a position read before changing hardware. Avoid running both programs against the same adapter at once.

## Connecting an existing compatible bridge

1. Keep the endpoint private. Restrict inbound access to the Home Assistant host. Do not forward its port to the internet.
2. In Home Assistant, open **Settings → Devices & services → Graber Shades → Configure → Add or update a network Bluetooth bridge**. Enter the display name, local address, port, certificate fingerprint and access token. Verify the fingerprint independently on the bridge host. Never post a token, PIN or pairing screen in an issue.
3. Setup checks bridge health. Use read-only mode to check signal reports and actual positions before enabling control. A successful health check alone says nothing about whether a particular motor is reachable.

## Interface for implementers

Use HTTPS on a private address. The client pins the SHA-256 certificate fingerprint, sends a bearer token on each request and does not follow redirects. Return JSON with a Content-Length of at most 65,536 bytes. The receiver identity follows the certificate. The examples below contain fictional identifiers.

| Request | Expected response |
| --- | --- |
| GET /health | HTTP 200 with the capabilities below. |
| GET /signals | HTTP 200 with an age in seconds and a map of advertised peripheral names to received signal strength in dBm. HTTP 409 means busy. |
| POST /signals/cancel | HTTP 200 with `{"status":"paused"}` before using a scanning bridge for a higher priority operation. |
| GET /shades/{peripheral}/rails | HTTP 200 with measured percentages, for example `{"bottom":0,"top":50}`. Omit top or send null for a single rail. |
| POST /shades/{peripheral}/{rail}/{target} | Authorized movement request. Rail is bottom or top. Target is an integer from 0 through 100. The client supplies the motor authorization in X-Graber-Pin and sets X-Graber-Defer-Read to 1. Never log these headers. |

**Example health response**

```json
{"status":"ready","protocol_version":1,"deferred_position_reads":true,"capacity":1,"capabilities":["read","signals","cancel_scan","bottom","top"]}
```

Advertise only supported rail operations and the actual capacity. A legacy routing version 9 health response without a protocol version is supported for existing installations.

**Example signal response**

```json
{"age":3,"signals":{"RRBZ_ABC123":-72}}
```

**Example movement acknowledgment**

```json
{"accepted":true,"pending":true,"rail":"top","target":50,"command_sent":true}
```

An acknowledgment does not confirm arrival. The integration verifies the position later, even when command_sent is false. Return HTTP 400, 409 or 503 with `{"safe_to_retry":true}` only when the bridge can establish that no motor write occurred. A missing or invalid acknowledgment may mean the shade already moved. Never replay that movement automatically based on a timeout alone.
