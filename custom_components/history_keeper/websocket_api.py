"""What the page asks for. Admins only."""

from datetime import timedelta
from typing import Any

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MIN_FREE, RUN_AT, SIGNAL_UPDATE, VERSION
from .keeper import Keeper

_DAYS = vol.Any(None, vol.All(int, vol.Range(min=1, max=36500)))
_RULE = vol.Schema(
    {
        vol.Optional("id"): str,
        vol.Optional("name"): vol.All(str, vol.Length(max=80)),
        vol.Optional("days"): _DAYS,
        vol.Optional("items", default=list): [str],
        vol.Optional("devices", default=list): [str],
        vol.Optional("integrations", default=list): [str],
    }
)
_DRAFT = {
    vol.Required("standard"): vol.All(int, vol.Range(min=1, max=36500)),
    vol.Required("rules"): [_RULE],
}


def _keeper(hass: HomeAssistant) -> Keeper:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise HomeAssistantError("History Keeper is not running")
    return entries[0].runtime_data


def describe(hass: HomeAssistant, keeper: Keeper) -> dict[str, Any]:
    """Everything the page shows."""
    instance = get_instance(hass)
    snap = keeper.snapshot()
    state, book = keeper.state, keeper.book
    hour, minute = RUN_AT
    now = dt_util.now()
    upcoming = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if upcoming <= now:
        upcoming += timedelta(days=1)
    entities = er.async_get(hass)
    phones = {
        e.device_id
        for e in entities.entities.values()
        if e.platform == "mobile_app" and e.domain == "notify" and e.device_id
    }
    devices = dr.async_get(hass)
    return {
        "version": VERSION,
        "practice": state["practice"],
        "paused_at": state["paused_at"],
        "running": keeper.running,
        "settled": keeper.settled(),
        "next": upcoming.timestamp(),
        "problems": [
            {"key": p.key, "level": p.level, "title": p.title, "text": p.text}
            for p in keeper.problems
        ],
        "size": vars(keeper.size) if keeper.size else None,
        "growth": keeper.growth(),
        "global_days": instance.keep_days,
        "auto_purge": instance.auto_purge,
        "min_free": state.get("min_free", MIN_FREE),
        "standard": book.standard,
        "rules": [
            {
                "id": r.id,
                "name": r.name,
                "days": r.days,
                "items": r.items,
                "devices": [{"id": d["id"], "name": d["name"]} for d in r.devices],
                "integrations": r.integrations,
                "members": list(r.members),
            }
            for r in book.rules.values()
        ],
        "items": {
            i.id: {
                "entity_id": i.entity_id,
                "label": i.label or i.original_name or i.entity_id,
                "device": i.device_name,
                "earlier": [n for n in i.names if n != i.entity_id],
                "missing_since": i.missing_since,
                "silent_since": i.silent_since,
            }
            for i in book.items.values()
        },
        "suggestions": book.suggestions(snap),
        "holds": {n: h["until"] for n, h in book.holds.items()},
        "removed": sorted(n for n in keeper.meta.values() if not snap.owned(n)),
        "devices": sorted(
            ({"id": d["id"], "name": d["name"] or d["id"]} for d in snap.devices),
            key=lambda d: d["name"].lower(),
        ),
        "integrations": sorted({e["platform"] for e in snap.entries}),
        "phones": state["phones"],
        "phone_choices": [
            {"id": p, "name": d.name_by_user or d.name}
            for p in sorted(phones)
            if (d := devices.async_get(p))
        ],
        "runs": state["runs"][-30:],
        "log": state["log"][-30:],
    }


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the commands."""
    for command in (ws_subscribe, ws_preview, ws_save, ws_phones, ws_act):
        websocket_api.async_register_command(hass, command)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The state now and after every change."""
    _keeper(hass)

    @callback
    def send() -> None:
        if not hass.config_entries.async_loaded_entries(DOMAIN):
            return
        connection.send_event(msg["id"], describe(hass, _keeper(hass)))

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(hass, SIGNAL_UPDATE, send)
    connection.send_result(msg["id"])
    send()


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/preview", **_DRAFT})
@websocket_api.async_response
async def ws_preview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """What a draft would delete."""
    connection.send_result(
        msg["id"], await _keeper(hass).async_preview(msg["standard"], msg["rules"])
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/save",
        **_DRAFT,
        vol.Optional("confirmed", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save, or ask back when something would be kept shorter."""
    connection.send_result(
        msg["id"],
        await _keeper(hass).async_set_rules(
            msg["standard"], msg["rules"], confirmed=msg["confirmed"]
        ),
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/phones", vol.Required("phones"): [str]}
)
@websocket_api.async_response
async def ws_phones(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Choose who hears about problems, and try it."""
    keeper = _keeper(hass)
    keeper.state["phones"] = msg["phones"]
    await keeper.async_save()
    reached = await keeper.alerter.tell(
        "test", "test", "Problems with History Keeper will arrive like this."
    )
    keeper.async_changed()
    connection.send_result(msg["id"], {"reached": reached})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/act",
        vol.Required("action"): str,
        vol.Optional("item"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_act(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The page's buttons."""
    keeper = _keeper(hass)
    if msg["action"] == "run":
        if busy := keeper.busy():
            raise HomeAssistantError(f"Not now: {busy}")
        if keeper.running:
            raise HomeAssistantError("A run is already going on")
        keeper.entry.async_create_background_task(hass, keeper.async_run(), "history_keeper run")
    else:
        await keeper.async_act(msg["action"], msg.get("item"))
    connection.send_result(msg["id"])
