"""The page in the sidebar."""

from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN, NAME, PANEL_ELEMENT, PANEL_URL, STATIC_URL, VERSION

_SERVED = f"{DOMAIN}_static"


async def async_add_panel(hass: HomeAssistant) -> None:
    """For admins only."""
    if not hass.data.get(_SERVED):
        folder = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(folder), cache_headers=False)]
        )
        hass.data[_SERVED] = True
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title=NAME,
        sidebar_icon="mdi:database-clock",
        module_url=f"{STATIC_URL}/{PANEL_ELEMENT}.js?v={VERSION}",
        embed_iframe=False,
        require_admin=True,
    )


def async_remove_panel(hass: HomeAssistant) -> None:
    """Take it out of the sidebar."""
    frontend.async_remove_panel(hass, PANEL_URL)
