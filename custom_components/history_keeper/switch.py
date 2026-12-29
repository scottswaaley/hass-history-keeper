"""Practice mode."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import KeeperEntity
from .keeper import KeeperEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: KeeperEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add it."""
    async_add_entities([PracticeSwitch(entry, "practice_mode")])


class PracticeSwitch(KeeperEntity, SwitchEntity):
    """On: every night counts what it would delete and deletes nothing."""

    @property
    def is_on(self) -> bool:
        """As stored."""
        return self.keeper.state["practice"]

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Practise."""
        await self.keeper.async_act("practice_on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Delete for real from the next run on."""
        await self.keeper.async_act("practice_off")
