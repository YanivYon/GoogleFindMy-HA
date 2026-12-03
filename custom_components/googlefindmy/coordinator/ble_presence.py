# custom_components/googlefindmy/coordinator/ble_presence.py
"""BLE-first presence manager: suppress Google polling when a tracker is locally visible.

State machine per device:
  BLE_PRESENT        – BLE advertisement seen recently → auto-polling OFF
  BLE_MISSING_GRACE  – BLE absent, still within grace period → auto-polling OFF
  REMOTE             – BLE absent > grace period → auto-polling ON (every 15 min)
  SCANNER_UNAVAILABLE – Bermuda not installed → pass-through (no change to polling)

Bermuda (https://github.com/jleinenbach/bermuda) is the BLE scanner used to detect
devices. It must be installed and running. For FMDN trackers (rotating EIDs, e.g.
UGREEN FineTrack) the jleinenbach/bermuda fork with FMDN/EID support is required.

Auto-discovery: for each GoogleFindMy device the manager tries to find a matching
Bermuda entity by sanitising the device's display name and looking for a
``device_tracker.bermuda_<name>`` entity. A manual override per device is supported
via the ``OPT_BLE_ENTITY_ID`` subentry option (future UI).
"""

from __future__ import annotations

import logging
import time
from enum import Enum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

from ..const import (
    BLE_GRACE_PERIOD_S,
    BLE_REMOTE_POLL_INTERVAL_S,
    BLE_SEEN_MAX_AGE_S,
    OPT_BLE_GRACE_PERIOD,
    OPT_BLE_REMOTE_POLL_INTERVAL,
    OPT_BLE_SEEN_MAX_AGE,
)

# Bermuda integration domain used to detect whether it is installed.
_BERMUDA_DOMAIN = "bermuda"

# Entity-ID prefix used by Bermuda for tracker entities.
_BERMUDA_ENTITY_PREFIX = "device_tracker.bermuda_"

# Attribute name on Bermuda entities that carries the last-seen Unix timestamp.
_ATTR_LAST_SEEN = "last_seen"


class BleState(str, Enum):
    BLE_PRESENT = "ble_present"
    BLE_MISSING_GRACE = "ble_missing_grace"
    REMOTE = "remote"
    SCANNER_UNAVAILABLE = "scanner_unavailable"


def _sanitize_name(name: str) -> str:
    """Convert a device display name to the slug Bermuda uses in entity IDs."""
    return name.lower().replace(" ", "_").replace("-", "_")


_SELF_TICK_INTERVAL_S: int = 5 * 60  # independent timer interval


class BlePresenceManager:
    """Manage per-device BLE presence and steer Google auto-polling accordingly.

    Call ``async_tick()`` periodically (e.g. every 60 s) from the coordinator.
    Call ``async_setup()`` once during coordinator setup.
    Call ``async_shutdown()`` on coordinator unload.

    A self-contained periodic timer also fires every _SELF_TICK_INTERVAL_S so
    that grace-period expiry is detected even when all devices have polling
    disabled (which prevents the coordinator's own poll loop from running).
    """

    def __init__(self, hass: HomeAssistant, coordinator: Any) -> None:
        self._hass = hass
        self._coordinator = coordinator
        # device_id -> BleState
        self._states: dict[str, BleState] = {}
        # device_id -> monotonic timestamp when BLE was first absent
        self._absent_since: dict[str, float] = {}
        # device_id -> monotonic timestamp of last Google locate triggered by us
        self._last_remote_poll: dict[str, float] = {}
        # device_id -> resolved Bermuda entity_id (cached after first lookup)
        self._entity_cache: dict[str, str | None] = {}
        # device_id -> last known display name (kept for self-tick)
        self._device_names: dict[str, str] = {}
        self._bermuda_available: bool | None = None  # None = not yet checked
        self._unsub: Any = None
        self._unsub_timer: Any = None

    # ------------------------------------------------------------------
    # Config helpers
    # ------------------------------------------------------------------

    def _cfg(self, key: str, default: int) -> int:
        """Read an integer option from the config entry, falling back to default."""
        entry = getattr(self._coordinator, "config_entry", None)
        if entry is None:
            return default
        val = entry.options.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
        return default

    @property
    def _grace_period(self) -> int:
        return self._cfg(OPT_BLE_GRACE_PERIOD, BLE_GRACE_PERIOD_S)

    @property
    def _remote_poll_interval(self) -> int:
        return self._cfg(OPT_BLE_REMOTE_POLL_INTERVAL, BLE_REMOTE_POLL_INTERVAL_S)

    @property
    def _seen_max_age(self) -> int:
        return self._cfg(OPT_BLE_SEEN_MAX_AGE, BLE_SEEN_MAX_AGE_S)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        """Subscribe to HA state changes and start independent tick timer."""
        from homeassistant.core import EVENT_HOMEASSISTANT_STARTED, callback
        from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
        from datetime import timedelta

        @callback
        def _on_state_change(event: Any) -> None:
            entity_id: str = event.data.get("entity_id", "")
            if entity_id.startswith(_BERMUDA_ENTITY_PREFIX):
                self._hass.async_create_task(self._async_handle_state_change(entity_id))

        self._unsub = async_track_state_change_event(
            self._hass,
            [],  # empty list = subscribe to all; filtered in callback
            _on_state_change,
        )

        @callback
        def _self_tick(_now: Any) -> None:
            # Fire an independent tick so grace-period expiry is caught even
            # when all devices have polling disabled (coordinator won't poll).
            # After a restart _absent_since is empty; fall back to the
            # coordinator's cached device list so the state machine initialises.
            if self._absent_since or self._device_names:
                devices = [
                    {"id": dev_id, "name": self._device_names.get(dev_id, dev_id)}
                    for dev_id in list(self._absent_since.keys() | self._device_names.keys())
                ]
            else:
                cached = getattr(self._coordinator, "_last_device_list", None) or []
                devices = [{"id": d.get("id", ""), "name": d.get("name", "")} for d in cached if d.get("id")]
            if devices:
                self._hass.async_create_task(self.async_tick(devices))

        self._unsub_timer = async_track_time_interval(
            self._hass,
            _self_tick,
            timedelta(seconds=_SELF_TICK_INTERVAL_S),
        )

        @callback
        def _on_ha_started(_event: Any) -> None:
            # Force an initial tick after HA has fully started so the state
            # machine initialises even when all devices have polling disabled.
            self._hass.async_create_task(self._async_startup_tick())

        self._hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_ha_started)

    async def async_shutdown(self) -> None:
        """Unsubscribe listeners."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    # ------------------------------------------------------------------
    # Startup initialisation
    # ------------------------------------------------------------------

    async def _async_startup_tick(self) -> None:
        """Check BLE presence at startup and turn on Google polling for absent devices.

        After a restart all in-memory state is gone. For every device whose
        polling is currently off (either explicitly disabled or never enabled),
        we check whether it is BLE-visible. If it is not, we turn polling on
        immediately — the device has been away since before the restart, so
        the grace period must not start from zero again.
        """
        import asyncio

        # Give HA a moment to finish loading all integrations and Bermuda.
        # 30 s is enough for most installs; Bermuda loads early but may need
        # a few seconds after the HA_STARTED event.
        await asyncio.sleep(30)

        _LOGGER.debug("BLE-first: _async_startup_tick running")

        if not await self._async_is_bermuda_available():
            _LOGGER.debug("BLE-first: startup: Bermuda unavailable, skipping")
            return

        # Build device list from the coordinator's cache when available, or fall
        # back to the entity registry. The cache may be empty after a restart
        # when all devices had polling off (no poll ever ran since boot).
        cached = getattr(self._coordinator, "_last_device_list", None) or []
        devices_by_id: dict[str, str] = {
            d["id"]: d.get("name", "") or d["id"]
            for d in cached
            if d.get("id")
        }

        if not devices_by_id:
            # No cached list: derive device IDs from entity registry.
            # unique_id format: "<entry_id>:<subentry_id>:<dev_id>" or
            # "<entry_id>:<dev_id>" — the last segment after splitting on ":"
            # that is not the entry_id is the device_id.
            from homeassistant.helpers.entity_registry import async_get as async_get_er
            entry = getattr(self._coordinator, "config_entry", None)
            entry_id = entry.entry_id if entry is not None else None
            er = async_get_er(self._hass)
            for entity in er.entities.values():
                if (
                    entity.platform == "googlefindmy"
                    and entity.domain == "device_tracker"
                    and entity.unique_id
                    and entry_id
                    and entity.config_entry_id == entry_id
                ):
                    # Strip entry_id prefix; last segment is the device id.
                    uid = entity.unique_id
                    parts = uid.split(":")
                    dev_id = parts[-1] if len(parts) > 1 else uid
                    if dev_id and dev_id not in devices_by_id:
                        name = entity.original_name or entity.name or dev_id
                        devices_by_id[dev_id] = name

        if not devices_by_id:
            _LOGGER.info("BLE-first: startup: no devices found, skipping")
            return

        # Collect all devices whose automatic polling is currently off.
        # is_automatic_polling_enabled returns False both for devices that are
        # explicitly disabled AND for devices that simply have no stored choice.
        devices_to_check: list[tuple[str, str]] = [
            (dev_id, name)
            for dev_id, name in devices_by_id.items()
            if not self._coordinator.is_automatic_polling_enabled(dev_id)
        ]

        if not devices_to_check:
            _LOGGER.debug("BLE-first: startup: all devices have polling enabled")
            return

        _LOGGER.info(
            "BLE-first: startup check for %d device(s) with polling off",
            len(devices_to_check),
        )

        now = time.monotonic()
        for dev_id, name in devices_to_check:
            self._device_names[dev_id] = name
            ble_seen = await self._async_is_ble_present(dev_id, name)

            if ble_seen:
                _LOGGER.info("BLE-first: startup: %s BLE-present, keeping polling off", dev_id)
                self._states[dev_id] = BleState.BLE_PRESENT
            else:
                _LOGGER.info(
                    "BLE-first: startup: %s BLE-absent → switching to REMOTE", dev_id
                )
                self._absent_since[dev_id] = now - self._grace_period - 60
                self._states[dev_id] = BleState.REMOTE
                self._coordinator.async_set_automatic_polling(dev_id, True)
                self._coordinator.force_poll_due()

    # ------------------------------------------------------------------
    # Main tick – called by coordinator every ~60 s
    # ------------------------------------------------------------------

    async def async_tick(self, devices: list[dict[str, Any]]) -> None:
        """Update BLE states for all devices and adjust polling accordingly.

        ``devices`` is the full device list from the last Google fetch
        (same list passed to the poll cycle).
        """
        if not await self._async_is_bermuda_available():
            return  # SCANNER_UNAVAILABLE – leave polling unchanged

        now = time.monotonic()
        for dev in devices:
            dev_id: str = dev.get("id", "")
            if not dev_id:
                continue
            name: str = dev.get("name", "") or dev_id
            self._device_names[dev_id] = name
            await self._async_update_device(dev_id, name, now)

    # ------------------------------------------------------------------
    # Per-device state machine
    # ------------------------------------------------------------------

    async def _async_update_device(
        self, device_id: str, name: str, now: float
    ) -> None:
        ble_seen = await self._async_is_ble_present(device_id, name)
        current = self._states.get(device_id, BleState.SCANNER_UNAVAILABLE)

        if ble_seen:
            if current != BleState.BLE_PRESENT:
                _LOGGER.debug(
                    "BLE-first: %s is now BLE_PRESENT – disabling Google auto-poll",
                    device_id,
                )
            self._states[device_id] = BleState.BLE_PRESENT
            self._absent_since.pop(device_id, None)
            self._coordinator.async_set_automatic_polling(device_id, False)
            return

        # BLE not seen
        absent_since = self._absent_since.setdefault(device_id, now)
        absent_s = now - absent_since

        grace = self._grace_period
        if absent_s < grace:
            if current != BleState.BLE_MISSING_GRACE:
                _LOGGER.debug(
                    "BLE-first: %s not seen (grace %ds/%ds) – polling still off",
                    device_id,
                    int(absent_s),
                    grace,
                )
            self._states[device_id] = BleState.BLE_MISSING_GRACE
            self._coordinator.async_set_automatic_polling(device_id, False)
            return

        # Grace period expired → REMOTE
        if current != BleState.REMOTE:
            _LOGGER.info(
                "BLE-first: %s absent >%d min – switching to REMOTE Google polling",
                device_id,
                grace // 60,
            )
            self._states[device_id] = BleState.REMOTE
            self._coordinator.async_set_automatic_polling(device_id, True)
            # Trigger an immediate poll for this device
            self._coordinator.force_poll_due()
            self._last_remote_poll[device_id] = now
            return

        # Already REMOTE – check if poll interval elapsed
        last_poll = self._last_remote_poll.get(device_id, 0.0)
        poll_interval = self._remote_poll_interval
        if now - last_poll >= poll_interval:
            _LOGGER.debug(
                "BLE-first: %s REMOTE – triggering Google poll (interval %d min)",
                device_id,
                poll_interval // 60,
            )
            self._coordinator.force_poll_due()
            self._last_remote_poll[device_id] = now

    async def _async_handle_state_change(self, entity_id: str) -> None:
        """React immediately when a Bermuda entity changes state."""
        # Find which device this entity belongs to
        for dev_id, cached_entity in self._entity_cache.items():
            if cached_entity == entity_id:
                # Re-evaluate this device immediately
                current_state = self._states.get(dev_id)
                if current_state in (BleState.REMOTE, BleState.BLE_MISSING_GRACE):
                    state = self._hass.states.get(entity_id)
                    if state and self._is_state_present(state):
                        _LOGGER.debug(
                            "BLE-first: %s BLE signal restored (state change) – disabling Google poll",
                            dev_id,
                        )
                        self._states[dev_id] = BleState.BLE_PRESENT
                        self._absent_since.pop(dev_id, None)
                        self._coordinator.async_set_automatic_polling(dev_id, False)
                break

    # ------------------------------------------------------------------
    # Bermuda helpers
    # ------------------------------------------------------------------

    async def _async_is_bermuda_available(self) -> bool:
        """Return True if the Bermuda integration is loaded.

        The result is cached only once Bermuda is confirmed available, so a
        False result during startup (before Bermuda has loaded) does not
        permanently disable BLE-first logic.
        """
        if self._bermuda_available:
            return True
        result = _BERMUDA_DOMAIN in self._hass.config.components
        if result:
            self._bermuda_available = True
        return result

    async def _async_is_ble_present(self, device_id: str, name: str) -> bool:
        """Return True if Bermuda reports this device as recently seen."""
        entity_id = await self._async_resolve_bermuda_entity(device_id, name)
        if entity_id is None:
            return False

        state = self._hass.states.get(entity_id)
        if state is None:
            return False

        return self._is_state_present(state)

    def _is_state_present(self, state: Any) -> bool:
        """Return True if a Bermuda entity state indicates BLE presence."""
        # Bermuda device_tracker: state is "home" / "not_home" / zone name
        if state.state in ("home", "Home"):
            return True

        # Bermuda may also expose a last_seen timestamp attribute
        last_seen = state.attributes.get(_ATTR_LAST_SEEN)
        if last_seen is not None:
            try:
                import time as _time
                age = _time.time() - float(last_seen)
                return age < self._seen_max_age
            except (TypeError, ValueError):
                pass

        return False

    async def _async_resolve_bermuda_entity(
        self, device_id: str, name: str
    ) -> str | None:
        """Find the Bermuda entity_id for this GoogleFindMy device.

        First checks the cache, then tries name-based auto-discovery.
        Returns None if no matching entity is found.
        """
        if device_id in self._entity_cache:
            return self._entity_cache[device_id]

        # Try sanitised name match
        slug = _sanitize_name(name)
        candidate = f"{_BERMUDA_ENTITY_PREFIX}{slug}"
        if self._hass.states.get(candidate) is not None:
            _LOGGER.debug(
                "BLE-first: matched %s → %s", device_id, candidate
            )
            self._entity_cache[device_id] = candidate
            return candidate

        # Scan all device_tracker entities for a Bermuda match by name slug.
        # Bermuda may name entities as "device_tracker.<slug>_bermuda_tracker"
        # (suffix style) OR "device_tracker.bermuda_<slug>" (prefix style).
        all_states = self._hass.states.async_all("device_tracker")
        for s in all_states:
            if _BERMUDA_DOMAIN not in s.entity_id and _BERMUDA_DOMAIN not in (
                s.attributes.get("friendly_name") or ""
            ).lower():
                continue
            friendly = (s.attributes.get("friendly_name") or "").lower()
            if slug in s.entity_id or slug in friendly.replace(" ", "_"):
                _LOGGER.debug(
                    "BLE-first: fuzzy-matched %s → %s", device_id, s.entity_id
                )
                self._entity_cache[device_id] = s.entity_id
                return s.entity_id

        _LOGGER.debug(
            "BLE-first: no Bermuda entity found for %s (name=%s) – treating as absent",
            device_id,
            name,
        )
        self._entity_cache[device_id] = None
        return None

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def get_state(self, device_id: str) -> BleState:
        """Return the current BLE state for a device (for diagnostics)."""
        return self._states.get(device_id, BleState.SCANNER_UNAVAILABLE)

    def get_absent_seconds(self, device_id: str) -> float | None:
        """Return how long (s) this device has been BLE-absent, or None."""
        since = self._absent_since.get(device_id)
        if since is None:
            return None
        return time.monotonic() - since
