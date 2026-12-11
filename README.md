# Shark IQ (Local, Unofficial) — Home Assistant Integration

[![hassfest](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/hassfest.yml)
[![HACS](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/hacs.yml/badge.svg)](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/hacs.yml)
[![Tests](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/test.yml/badge.svg)](https://github.com/Mieoin/sharkiq_local_unofficial/actions/workflows/test.yml)

> [!IMPORTANT]
> This is [rellerton's fork](https://github.com/rellerton/sharkiq_local_unofficial) (0.4.3, itself built on
> Andrew's map and controls branch) with two additions: a **floor plan camera** that draws the cleaning on your own
> floor plan picture (see [Floor plan](#floor-plan)), and **Matrix cleaning from the vacuum's dialog** (see
> [Matrix clean](#matrix-clean)). Everything else is rellerton's 0.4.3 unchanged. It is not a
> HACS default repository.

A Home Assistant custom integration for **Shark IQ robot vacuums**, powered by the [`sharklocal`](https://github.com/sharkiqlibs/sharklocal) library. Talks to your vacuums entirely over your LAN — no cloud account or internet round-trip.

This is an **independent community project** and is not affiliated with, endorsed by, or sponsored by SharkNinja Operating LLC. "Shark" and "Shark IQ" are trademarks of their respective owners; they appear here only to describe the hardware this integration controls.

Supports **multiple vacuums** — add each one through the UI and they appear as separate devices.

## Features

- **Vacuum entity per device** with start / stop / pause / return-to-base controls
- **Battery sensor** (separate, the proper HA way)
- **Diagnostic sensors**: Wi-Fi SSID, signal strength (RSSI), IP address (disabled by default)
- Uses both REST and MQTT transports for the best feature coverage
- Polls every 30 seconds; falls back from REST to MQTT automatically if needed

## Requirements

- Home Assistant 2026.10 or newer for this development fork
- Python 3.11+ (HA already meets this)
- Each Shark IQ on your network with a known IP — give them static DHCP reservations

## Installation

### Option A: HACS (recommended)

1. In HACS, go to **Integrations**
2. Click the three-dot menu (top right) → **Custom repositories**
3. Add `https://github.com/Mieoin/sharkiq_local_unofficial` with category **Integration**
4. Find **Shark IQ (Local, Unofficial)** in the integrations list and install
5. Restart Home Assistant

### Option B: Manual

1. Download the latest release zip from the [Releases page](https://github.com/Mieoin/sharkiq_local_unofficial/releases)
2. Extract and copy `custom_components/sharkiq_local_unofficial/` into your HA `config/custom_components/` directory
3. Restart Home Assistant

## Setup

1. Find each vacuum's IP address (router DHCP list, or run `nmap -sn 192.168.1.0/24`)
2. Give each one a static DHCP reservation in your router so the IP doesn't change
3. In HA: **Settings → Devices & Services → Add Integration → Shark IQ (Local, Unofficial)**
4. Enter the IP and a friendly name (e.g. `Downstairs Shark`)
5. Submit. Repeat for your second vacuum.

Each vacuum becomes its own device with its own entities:

```
vacuum.downstairs_shark
sensor.downstairs_shark_battery
vacuum.upstairs_shark
sensor.upstairs_shark_battery
```

## Configuration options

When adding a vacuum:

| Field | Default | Notes |
|---|---|---|
| IP address | — | e.g. `192.168.1.100` |
| Name | — | shown in HA |
| Mapping | `sharkiq_v1` | the only built-in mapping today |
| Also enable MQTT | on | gives real-time mode updates between polls |

### Adjusting the polling interval

After setup, click **Configure** on the integration card (Settings → Devices & Services → Shark IQ (Local, Unofficial) → your vacuum) to change how often the integration polls each vacuum for status.

- **Default 30 seconds** — sensible balance of freshness and network traffic
- **15 seconds** — snappier dashboard feel, fine for daily use
- **10 seconds** — works, but you won't really notice the improvement
- **Under 5 seconds** — not allowed; no benefit and risks racing requests
- **60+ seconds** — fine if you mostly drive automations off MQTT mode-change events (which push instantly regardless of poll rate); battery numbers will just be staler

Range: 5 to 600 seconds. Changes apply immediately, no restart needed.

## Matrix clean

Home Assistant's **Clean by area** (the vacuum's dialog, voice, the `vacuum.clean_area` action) takes only areas, so
Matrix (two-pass) cleaning is a choice in the **fan speed** list beside it: on robots with rooms and Matrix Clean, the
list is Eco, Normal, Max and **Matrix**. With Matrix chosen, cleaning by area cleans those rooms in Matrix mode, and
Start cleans every room of the map that way; the robot picks the suction. Choosing Eco, Normal or Max (or a level in
the Suction select) turns Matrix off. The `clean_rooms` action takes `matrix: true/false` to override it per call.

## Floor plan

The **Map** camera draws the robot's own map. If you have a floor plan picture of the floor the robot cleans, a
second camera, **Floor plan**, can draw the cleaning on that instead: the area cleaned so far, the path, the robot
with its heading, its dock, and the rooms or spot a job was sent to clean.

1. Put the picture (PNG or JPEG) where Home Assistant may read it, for example the media folder: **Media → Local
   media → Upload**, which stores it in `/media`. A plan drawn north-up, without furniture, works best.
2. **Settings → Devices & services → Shark IQ (Local, Unofficial) → Configure**:
   - **Floor plan picture**: the path, for example `/media/floor_plan.png`.
   - **Floor plan reference points**: three spots, one per line, written `x,y=u,v`: `x,y` in metres on the robot's
     map, `u,v` in pixels on your picture. Pick three spots far apart and not in a line, such as three corners.
3. The **Floor plan** camera appears. Show it with a picture-entity card (`camera_view: auto`).

**Finding the reference points.** The robot's map uses the same metres as the `clean_spot` action, with the dock
near `0,0`. The Map camera publishes `calibration_points` (map metres ↔ its own pixels), so a spot you can see on
both pictures (a room corner, a doorway) can be read off the Map picture and converted to metres, then read in pixels
on your plan in any image editor. Any rotation, scale or mirror between the two works: the three points define it.

**When the path is hidden.** A robot that starts away from its dock, or has not yet found its position, maps in a
frame of its own. The path is drawn only while the robot reports a position fix (and, after a Home Assistant restart,
only if most of its map lands on the picture), so you never see it in the wrong place; the dock stays drawn.

The Floor plan camera also publishes the reference points as `calibration_points`, for vacuum map cards.

## Example automation

Run both vacuums at 10am on weekdays:

```yaml
automation:
  - alias: "Vacuum on weekdays"
    triggers:
      - trigger: time
        at: "10:00:00"
    conditions:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: vacuum.start
        target:
          entity_id:
            - vacuum.downstairs_shark
            - vacuum.upstairs_shark
```

Notify when battery is low:

```yaml
automation:
  - alias: "Shark battery low"
    triggers:
      - trigger: numeric_state
        entity_id:
          - sensor.downstairs_shark_battery
          - sensor.upstairs_shark_battery
        below: 20
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "{{ trigger.to_state.attributes.friendly_name }} is at {{ trigger.to_state.state }}%."
```

## Troubleshooting

**"Cannot connect" when adding** — Confirm the IP responds to a ping and that you typed it correctly. The Shark needs to be on the same VLAN as Home Assistant.

**Entity goes unavailable** — Check HA logs for `sharkiq_local_unofficial`. The vacuum may be asleep on the dock; it should wake on the next poll.

**Mode shows as `idle` instead of `docked`** — The Shark REST API conflates these. The library uses the `charging` field to tell them apart; if `charging` is reading as `unconnected` but the vacuum is on the dock, the dock plate may not be making contact.

## Credits

- [`rellerton/sharkiq_local_unofficial`](https://github.com/rellerton/sharkiq_local_unofficial) — the fork this one adds the floor plan to
- [`rellerton/sharklocal`](https://github.com/rellerton/sharklocal) — the pinned development library used by this fork
- [`andrew-from-toronto/sharkiq_local_unofficial`](https://github.com/andrew-from-toronto/sharkiq_local_unofficial) — map, controls, and state-decoding development base
- The Shark IQ reverse-engineering community
