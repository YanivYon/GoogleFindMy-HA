# GoogleFindMy-HA — BLE-first Fork

Fork von [jleinenbach/GoogleFindMy-HA](https://github.com/jleinenbach/GoogleFindMy-HA) mit BLE-first Hybrid-Tracking.

## Was ist neu

### BLE-first Tracking (`FEATURE_BLE_FIRST_ENABLED`)

Wenn ein Tracker lokal via Bluetooth sichtbar ist, wird das Google-API-Polling automatisch deaktiviert. Das verhindert, dass UGREEN FineTrack Tracker die Suchmelodie abspielen, weil Google unnötig nach ihnen sucht.

**State Machine pro Tracker:**

```
BLE sichtbar → polling AUS
BLE weg < 60 min → polling AUS (Grace-Period)
BLE weg > 60 min → polling AN, alle 15 min
BLE wieder da → polling sofort AUS
Bermuda nicht installiert → kein Eingriff (pass-through)
```

**Voraussetzung:** [Bermuda BLE Trilateration (jleinenbach/bermuda)](https://github.com/jleinenbach/bermuda) mit FMDN-Support muss installiert sein.

## Installation via HACS

1. HACS → Custom repositories → `YanivYon/GoogleFindMy-HA` (Integration)
2. Installieren
3. HA neu starten
4. GoogleFindMy als Integration hinzufügen

## Bermuda Setup

Bermuda erkennt UGREEN FineTrack Tracker automatisch über FMDN/EID sobald GoogleFindMy konfiguriert ist. Bluetooth-Adapter (RPi onboard oder ESP32 bluetooth_proxy) muss in HA aktiv sein.

## Konstanten

In `const.py` anpassbar:

| Konstante | Standard | Beschreibung |
|---|---|---|
| `FEATURE_BLE_FIRST_ENABLED` | `True` | BLE-first ein/aus |
| `BLE_GRACE_PERIOD_S` | `3600` (60 min) | Grace-Period nach BLE-Verlust |
| `BLE_REMOTE_POLL_INTERVAL_S` | `900` (15 min) | Google-Poll-Intervall wenn remote |
| `BLE_SEEN_MAX_AGE_S` | `300` (5 min) | Max. Alter eines BLE-Signals |

## Upstream

Basis: [jleinenbach/GoogleFindMy-HA](https://github.com/jleinenbach/GoogleFindMy-HA)  
Original: [BSkando/GoogleFindMy-HA](https://github.com/BSkando/GoogleFindMy-HA)  
Upstream-README: [README.upstream.md](README.upstream.md)
