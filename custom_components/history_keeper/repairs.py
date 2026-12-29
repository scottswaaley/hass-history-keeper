"""Buttons in Repairs."""

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant

from .const import DOMAIN


class ActFlow(ConfirmRepairFlow):
    """Ask once, then do what the matching button on the page does."""

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """The user pressed Submit."""
        if user_input is not None:
            action = "resume" if self.issue_id == "paused" else self.issue_id
            keeper = self.hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data
            await keeper.async_act(action)
        return await super().async_step_confirm(user_input)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """All fixable problems work the same way."""
    return ActFlow()
