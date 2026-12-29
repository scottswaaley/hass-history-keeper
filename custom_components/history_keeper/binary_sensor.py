"""One entity that says whether something needs the user."""

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import KeeperEntity
from .keeper import KeeperEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: KeeperEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add it."""
    async_add_entities([ProblemSensor(entry, "problem")])


class ProblemSensor(KeeperEntity, BinarySensorEntity):
    """On when History Keeper needs the user."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        """Unknown until Home Assistant is fully up."""
        return bool(self.keeper.problems) if self.keeper.settled() else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The reasons."""
        return {"problems": [f"{p.title}: {p.text}" for p in self.keeper.problems]}
