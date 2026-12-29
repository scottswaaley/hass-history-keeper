"""Preview without opening the page."""

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, NAME
from .entity import KeeperEntity
from .keeper import KeeperEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: KeeperEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add it."""
    async_add_entities([PreviewButton(entry, "preview")])


class PreviewButton(KeeperEntity, ButtonEntity):
    """Shows what the next run would delete as a notification."""

    async def async_press(self) -> None:
        """Count and tell."""
        result = await self.keeper.async_preview()
        lines = [
            f"- {r['name']}: {r['rows']:,} rows older than {r['days']} days"
            for r in result["readings"][:10]
        ]
        persistent_notification.async_create(
            self.hass,
            "\n".join(
                [
                    f"The next run would delete {result['rows']:,} rows. "
                    f"{result['kept']} readings are kept forever.",
                    "",
                    *lines,
                ]
            ),
            f"{NAME}: preview",
            f"{DOMAIN}_preview",
        )
