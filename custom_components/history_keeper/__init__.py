"""History Keeper: keep chosen readings forever and the rest for a while."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import (
    HassJob,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from . import websocket_api
from .const import DOMAIN, PLATFORMS
from .keeper import Keeper, KeeperEntry
from .panel import async_add_panel, async_remove_panel

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def get_keeper(hass: HomeAssistant) -> Keeper:
    """The one running keeper."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise HomeAssistantError("History Keeper is not running")
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Actions and the page's connection exist once."""
    websocket_api.async_setup(hass)

    async def run_now(call: ServiceCall) -> None:
        if await get_keeper(hass).async_run() is None:
            raise HomeAssistantError(f"Not now: {get_keeper(hass).busy()}")

    async def pause(call: ServiceCall) -> None:
        await get_keeper(hass).async_act("pause")

    async def resume(call: ServiceCall) -> None:
        await get_keeper(hass).async_act("resume")

    async def preview(call: ServiceCall) -> ServiceResponse:
        result: dict[str, Any] = await get_keeper(hass).async_preview()
        return {**result, "readings": result["readings"][:50]}

    for name, handler in (("run_now", run_now), ("pause", pause), ("resume", resume)):
        async_register_admin_service(hass, DOMAIN, name, handler, schema=vol.Schema({}))
    async_register_admin_service(
        hass,
        DOMAIN,
        "preview",
        preview,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: KeeperEntry) -> bool:
    """Start the keeper, its entities and its page."""
    keeper = entry.runtime_data = Keeper(hass, entry)
    await keeper.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_add_panel(hass)
    # runs before the recorder closes its connections, and is waited for
    entry.async_on_unload(hass.async_add_shutdown_job(HassJob(keeper.async_stop)))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: KeeperEntry) -> bool:
    """Stop it; nothing is deleted any more, the settings stay."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    async_remove_panel(hass)
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: KeeperEntry) -> None:
    """The user removed the integration: forget its settings, never any history."""
    await Keeper(hass, entry).store.async_remove()
