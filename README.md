# Domoticz ZLinky P1 plugin

A Domoticz Python plugin that reads ZLinky standard-mode measurements from a Zigbee2MQTT MQTT JSON topic and publishes them as a separate Domoticz P1 Smart Meter device.

**Version:** 1.0.2

## Features

- Reads cumulative HC/HP energy counters from a ZLinky MQTT JSON payload.
- Converts energy values from kWh to integer Wh, as expected by the Domoticz P1 device format.
- Creates a separate Domoticz P1 device; it does not modify existing devices or migrate their history.
- Uses the `apparent_power` payload field (SINSTS, instantaneous VA) for the P1 `CONS` field, giving a smooth graph. Set `POWER_FIELD = "active_power"` to use the 10-min averaged CCASN value instead.
- Re-sends the last valid report every `UPDATE_INTERVAL_SECONDS` (30 s) so Domoticz graphs have no gaps or drops to 0 between MQTT reports; optional moving average via `SMOOTHING_SECONDS`.
- Low-pass filters the HC/HP indexes sent to Domoticz (`INDEX_SMOOTHING_SECONDS`, 600 s by default, 0 = off). The ZLinky publishes its indexes in irregular chunks, which otherwise makes the Domoticz usage graph (computed from counter deltas) spiky. Totals stay exact; the counters lag by roughly the time constant.
- Ignores partial payloads that do not contain both energy counters.

## MQTT payload fields

The default mapping in `plugin.py` is:

| Domoticz field | MQTT JSON field | Meaning |
| --- | --- | --- |
| `USAGE1` | `current_tier1_summ_delivered` | HC / EASF01, kWh converted to Wh |
| `USAGE2` | `current_tier2_summ_delivered` | HP / EASF02, kWh converted to Wh |
| `CONS` | `apparent_power` | Instantaneous power (SINSTS, VA), rounded to an integer and displayed by Domoticz as W |

The HC/HP mapping must be verified against the tariff periods of the installation. If the indexes increase in the opposite periods, change the mapping only after validating the payload.

## Configuration

Configure the plugin in Domoticz under **Setup → Hardware** (no file edit needed):

| Field | Default | Meaning |
| --- | --- | --- |
| MQTT Broker / Port / Topic | `192.0.2.10` / `1883` / `zigbee/YOUR_ZLINKY_DEVICE_ID` | Zigbee2MQTT broker and device topic |
| MQTT Username / Password | empty | Broker credentials (leave empty for anonymous) |
| Power field | `apparent_power` | Payload field used for `CONS` (`active_power` for CCASN) |
| Update interval (s) | `30` | How often the last report is re-sent to Domoticz |
| Smoothing window (s) | `0` | Moving average of the power value (0 = off) |

The constants near the top of `plugin.py` are only fallback defaults used when a field is left empty. Do not commit credentials, local IP addresses, device IEEE addresses, or other installation-specific identifiers to a public repository.

## Requirements

- Domoticz with Python plugin support enabled.
- Python package `paho-mqtt` installed in the Python environment used by Domoticz.
- A reachable MQTT broker publishing ZLinky standard-mode JSON messages.

## Installation

1. Back up your Domoticz configuration.
2. Copy the `zlinky_p1` directory into the Domoticz plugins directory.
3. (Optional) adjust fallback defaults in `zlinky_p1/plugin.py`.
4. Ensure `paho-mqtt` is available to Domoticz's Python runtime.
5. Restart Domoticz.
6. In **Setup → Hardware**, add the **ZLinky P1 Smart Meter** Python plugin.
7. Check the Domoticz log for `ZLinky P1: connected to MQTT`.
8. Confirm the created device's HC/HP counters against the source payload and validate the mapping during known HC and HP periods.

## Notes

- The plugin creates a separate device named `Linky ZLinky P1` (unit 1 in the plugin).
- Existing Domoticz devices and historical data are not changed.
- Historical graphs start accumulating after the plugin begins updating the new device; this plugin does not copy old history.
- The plugin uses plain MQTT on port 1883 by default. Do not expose an unauthenticated or untrusted MQTT broker to the Internet.

## Repository contents

```text
.
├── README.md
├── .gitignore
└── zlinky_p1/
    └── plugin.py
```
