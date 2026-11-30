# GoogleFindMy-HA — BLE-first Fork

Fork of [jleinenbach/GoogleFindMy-HA](https://github.com/jleinenbach/GoogleFindMy-HA) adding BLE-first hybrid tracking: Google Find My is used as a **fallback only** when the tracker is not reachable locally via Bluetooth.

> **Motivation:** UGREEN FineTrack and similar trackers play an unwanted search melody when Google polls for their location, even if the tracker is sitting right next to you. See [BSkando/GoogleFindMy-HA#222](https://github.com/BSkando/GoogleFindMy-HA/issues/222).

## What's new

### BLE-first hybrid tracking (`FEATURE_BLE_FIRST_ENABLED`)

When a tracker is visible locally via Bluetooth (detected by [Bermuda](https://github.com/jleinenbach/bermuda)), Google API polling is automatically disabled. If the tracker disappears from BLE for longer than the grace period, polling resumes.

**State machine per device:**

```
BLE visible          → polling OFF
BLE gone < 60 min   → polling OFF  (grace period)
BLE gone > 60 min   → polling ON, every 15 min
BLE visible again   → polling OFF immediately
Bermuda not installed → no change (pass-through)
```

**Requirement:** [Bermuda BLE Trilateration (jleinenbach/bermuda)](https://github.com/jleinenbach/bermuda) with FMDN support must be installed and configured.

## Installation via HACS

1. HACS → Custom repositories → `YanivYon/GoogleFindMy-HA` (Integration)
2. Download / Install
3. Restart Home Assistant
4. Add GoogleFindMy as an integration and authenticate with Google

## Bermuda setup

Bermuda automatically resolves UGREEN FineTrack EIDs once GoogleFindMy is configured (requires the jleinenbach/bermuda fork with FMDN/EID support). Any Bluetooth adapter works — RPi onboard Bluetooth or ESP32 bluetooth_proxy via ESPHome.

## Configuration constants

Adjustable in `const.py`:

| Constant | Default | Description |
|---|---|---|
| `FEATURE_BLE_FIRST_ENABLED` | `True` | Enable/disable BLE-first |
| `BLE_GRACE_PERIOD_S` | `3600` (60 min) | Grace period after BLE loss |
| `BLE_REMOTE_POLL_INTERVAL_S` | `900` (15 min) | Google poll interval when remote |
| `BLE_SEEN_MAX_AGE_S` | `300` (5 min) | Max age of a valid BLE signal |

## Upstream

Base: [jleinenbach/GoogleFindMy-HA](https://github.com/jleinenbach/GoogleFindMy-HA)  
Original: [BSkando/GoogleFindMy-HA](https://github.com/BSkando/GoogleFindMy-HA)  
Upstream README: [README.upstream.md](README.upstream.md)
