"""SolixBLE integration."""

import logging
from datetime import timedelta

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_register_callback,
    async_scanner_count,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval
from SolixBLE import (
    C300,
    C300DC,
    C800,
    C1000,
    C1000G2,
    F2000,
    F3800,
    Generic,
    PrimeCharger160w,
    PrimeCharger250w,
    PrimePowerBank20k,
    Solarbank2,
    SolixBLEDevice,
)

from .const import (
    CONF_ENABLE_POLLING,
    CONF_POLL_INTERVAL,
    DEFAULT_ENABLE_POLLING,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    Models,
)

_LOGGER = logging.getLogger(__name__)

type SolixBLEConfigEntry = ConfigEntry[SolixBLEDevice]

# Key under hass.data holding, per entry_id, the cancel callback for a pending
# "reload when the device is next seen advertising" bluetooth listener.
_RELOAD_LISTENERS = f"{DOMAIN}_reload_listeners"


async def _async_options_updated(
    hass: HomeAssistant, entry: SolixBLEConfigEntry
) -> None:
    """Reload the entry when its options change so polling is reconfigured."""
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _async_cancel_reload_listener(hass: HomeAssistant, entry_id: str) -> None:
    """Cancel any pending reload-on-advertisement listener for this entry."""
    cancel = hass.data.get(_RELOAD_LISTENERS, {}).pop(entry_id, None)
    if cancel is not None:
        cancel()


@callback
def _async_reload_when_seen(
    hass: HomeAssistant, entry: SolixBLEConfigEntry, address: str
) -> None:
    """Reload the entry as soon as the device is next seen advertising.

    When the device is offline at setup we would otherwise wait out HA's
    setup-retry backoff (which grows to minutes). These power stations are only
    connectable for a couple of seconds when they advertise, so we register a
    one-shot bluetooth callback and reload immediately on the advertisement -
    firing a connection attempt right when the device is reachable.
    """
    listeners = hass.data.setdefault(_RELOAD_LISTENERS, {})
    if entry.entry_id in listeners:
        return  # already waiting

    @callback
    def _on_advertisement(
        service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        _LOGGER.debug("%s seen advertising; reloading to (re)connect", address)
        _async_cancel_reload_listener(hass, entry.entry_id)
        hass.config_entries.async_schedule_reload(entry.entry_id)

    listeners[entry.entry_id] = async_register_callback(
        hass,
        _on_advertisement,
        BluetoothCallbackMatcher(address=address, connectable=True),
        BluetoothScanningMode.PASSIVE,
    )


def get_power_station_class(model: Models) -> SolixBLEDevice:
    """Return correct class for power station from model."""

    if model is Models.C300:
        return C300
    elif model is Models.C300DC:
        return C300DC
    elif model is Models.C800:
        return C800
    elif model is Models.C1000:
        return C1000
    elif model is Models.C1000G2:
        return C1000G2
    elif model is Models.F2000:
        return F2000
    elif model is Models.F3800:
        return F3800
    elif model is Models.PRIME_CHARGER_160:
        return PrimeCharger160w
    elif model is Models.PRIME_CHARGER_250:
        return PrimeCharger250w
    elif model is Models.PRIME_POWER_BANK_20K:
        return PrimePowerBank20k
    elif model is Models.SOLARBANK_2:
        return Solarbank2
    elif model is Models.UNKNOWN:
        return Generic
    else:
        raise NotImplementedError(f"Unexpected model. Got: '{type(model)}'!")


async def async_setup_entry(hass: HomeAssistant, entry: SolixBLEConfigEntry) -> bool:
    """Set up the integration from a config entry."""

    assert entry.unique_id is not None
    address = entry.unique_id.upper()
    model = Models(entry.data["model"])

    # A previous failed attempt may have left a reload-on-advertisement listener
    # waiting; drop it now that we're actively attempting setup again.
    _async_cancel_reload_listener(hass, entry.entry_id)

    ble_device = async_ble_device_from_address(hass, address, connectable=True)

    if ble_device is None:
        count_scanners = async_scanner_count(hass, connectable=True)
        _LOGGER.debug("Count of BLE scanners: %i", count_scanners)

        if count_scanners < 1:
            raise ConfigEntryNotReady(
                "No Bluetooth scanners are available to search for the device."
            )
        # Reload the moment the device is next seen advertising, rather than
        # waiting out the growing setup-retry backoff.
        _async_reload_when_seen(hass, entry, address)
        raise ConfigEntryNotReady("The device was not found.")

    DeviceClass = get_power_station_class(model)
    if model is Models.UNKNOWN:
        _LOGGER.warning(
            f"The device '{ble_device.name}' is not supported and values will not be available to Home Assistant! "
            f"However when the integration is in debug mode the raw telemetry data and differences between status "
            f"updates will be printed in the log and this can be used to aid in adding support for new devices."
        )

    device = DeviceClass(ble_device)
    try:
        await device.connect()
    except Exception as e:
        raise ConfigEntryNotReady(
            "Unexpected exception when connecting to device."
        ) from e

    if not device.connected:
        raise ConfigEntryNotReady("Device found but unable to connect.")

    if not device.negotiated:
        raise ConfigEntryNotReady(
            "Device connected but failed to negotiate encryption."
        )

    entry.runtime_data = device

    can_poll = hasattr(device, "get_status_update")
    enable_polling = entry.options.get(CONF_ENABLE_POLLING, DEFAULT_ENABLE_POLLING)
    poll_interval = entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)

    # Poll once before entities are created so poll-only settings (display
    # brightness/timeout/on-off, charge limit, C1000 light) have their real
    # value on first connect instead of showing "unknown". This runs even when
    # periodic polling is disabled - it is a single request at setup, so it
    # does not keep the device awake, but it does populate initial state.
    if can_poll:
        try:
            await device.get_status_update()
        except Exception as e:  # noqa: BLE001 - initial poll is best-effort
            _LOGGER.debug("Initial status poll failed: %s", e)

    await hass.config_entries.async_forward_entry_setups(
        entry,
        [
            Platform.SENSOR,
            Platform.BINARY_SENSOR,
            Platform.SWITCH,
            Platform.SELECT,
            Platform.NUMBER,
        ],
    )

    # Some devices (e.g. F2000, C1000) do not push every state change over
    # passive telemetry - certain settings are only reflected when the device
    # is explicitly polled. Periodic polling keeps those fresh, but it also
    # keeps the device awake (wasting energy on models that would otherwise
    # sleep), so it is user-configurable per device via the options flow and
    # disabled here when turned off.
    if can_poll and enable_polling:
        poll_state = {"running": False}

        async def _async_poll_status(_now) -> None:
            # Skip if a previous poll is still in flight (should not happen with
            # the interval well above the per-poll timeout, but be safe).
            if poll_state["running"]:
                return
            poll_state["running"] = True
            try:
                await device.get_status_update()
            except Exception as e:  # noqa: BLE001 - a failed poll must not raise
                _LOGGER.debug("Scheduled status poll failed: %s", e)
            finally:
                poll_state["running"] = False

        entry.async_on_unload(
            async_track_time_interval(
                hass, _async_poll_status, timedelta(seconds=poll_interval)
            )
        )

    # Reload the entry when its options change so polling is reconfigured.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: SolixBLEConfigEntry) -> bool:
    """Unload a config entry."""

    _async_cancel_reload_listener(hass, entry.entry_id)

    unload_ok = await hass.config_entries.async_unload_platforms(
        entry,
        [
            Platform.SENSOR,
            Platform.BINARY_SENSOR,
            Platform.SWITCH,
            Platform.SELECT,
            Platform.NUMBER,
        ],
    )

    await entry.runtime_data.disconnect()

    entry.runtime_data = None

    return unload_ok
