"""Numbers about the last run and the database."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import KeeperEntity
from .keeper import Keeper, KeeperEntry


@dataclass(frozen=True, kw_only=True)
class Description(SensorEntityDescription):
    """With the way to get the value."""

    value: Callable[[Keeper], int | float | datetime | None]


def _last_good(keeper: Keeper) -> datetime | None:
    at = keeper.state["last_good"]
    return dt_util.utc_from_timestamp(at) if at else None


def _deleted(keeper: Keeper) -> int | None:
    return keeper.state["runs"][-1]["deleted"] if keeper.state["runs"] else None


SENSORS = (
    Description(key="last_good_run", device_class=SensorDeviceClass.TIMESTAMP, value=_last_good),
    Description(key="rows_deleted", value=_deleted),
    Description(
        key="database_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        value=lambda k: k.size.used if k.size else None,
    ),
    Description(
        key="growth_per_day",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.MEGABYTES,
        suggested_display_precision=0,
        value=lambda k: g / 1e6 if (g := k.growth()) is not None else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: KeeperEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add them."""
    async_add_entities(KeeperSensor(entry, d) for d in SENSORS)


class KeeperSensor(KeeperEntity, SensorEntity):
    """One number."""

    entity_description: Description

    def __init__(self, entry: KeeperEntry, description: Description) -> None:
        """From the list above."""
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | float | datetime | None:
        """Ask the keeper."""
        return self.entity_description.value(self.keeper)
