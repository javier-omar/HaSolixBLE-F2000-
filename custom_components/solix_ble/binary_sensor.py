"""Binary sensor platform."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from SolixBLE import C1000, SolixBLEDevice

_LOGGER = logging.getLogger(__name__)


if TYPE_CHECKING:
    from . import SolixBLEConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: SolixBLEConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensors."""

    device = config_entry.runtime_data
    sensors: list[SolixBinarySensorEntity] = []

    # Output port memory switch (remembers output on/off across power cycles).
    # Read-only: the set command is not known.
    if type(device) in [C1000]:
        sensors.append(
            SolixBinarySensorEntity(
                device,
                "Output Memory",
                "output_memory",
                "output_memory_enabled",
            )
        )

    # Smart AC output mode (auto-off AC output with no load). Read-only.
    if type(device) in [C1000]:
        sensors.append(
            SolixBinarySensorEntity(
                device,
                "Smart AC Output Mode",
                "smart_ac_output",
                "smart_ac_output_enabled",
            )
        )

    async_add_entities(sensors)


class SolixBinarySensorEntity(BinarySensorEntity):
    """Representation of a read-only boolean device setting."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self,
        device: SolixBLEDevice,
        name: str,
        attribute: str,
        state_attribute: str,
    ) -> None:
        """Initialize the device object. Does not connect.

        :param device: The device API object.
        :param name: Name of the binary sensor entity.
        :param attribute: Attribute used in unique ID generation.
        :param state_attribute: Name of property in API object to read state.
        """
        self._device = device
        self._address = device.address
        self._state_attribute = state_attribute

        self._attr_name = name
        self._attr_is_on = None
        self._attr_unique_id = f"{device.address}_{attribute}"
        self._attr_device_info = DeviceInfo(
            name=device.name,
            connections={(CONNECTION_BLUETOOTH, device.address)},
        )
        self._update_updatable_attributes()

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        self._device.add_callback(self._state_change_callback)

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from HA."""
        self._device.remove_callback(self._state_change_callback)

    def _update_updatable_attributes(self) -> None:
        """Update this entities updatable attrs from the devices state."""
        self._attr_available = self._device.available

        state = getattr(self._device, self._state_attribute)
        # None means the value was not in this telemetry push; keep the last
        # known state rather than blanking the sensor.
        if state is not None:
            self._attr_is_on = state

    def _state_change_callback(self) -> None:
        """Run when device informs of state update. Updates local properties."""
        _LOGGER.debug("Received state notification from device %s", self.name)
        self._update_updatable_attributes()
        self.async_write_ha_state()
