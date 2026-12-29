"""What can be wrong, and how the user hears about it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import CLEAR_SCRIPT, DAY, DOMAIN, NAME, NOTIFY_SCRIPT

if TYPE_CHECKING:
    from .keeper import Keeper

_LOGGER = logging.getLogger(__name__)

URGENT = "urgent"
SOON = "soon"
QUIET = "quiet"  # Repairs and the page only, no phone

TITLES = {
    "kept_rows_fell": "Kept history went missing",
    "global_days": "Home Assistant itself would delete kept history",
    "late": "No cleanup for two nights",
    "internals": "Home Assistant changed its database code",
    "unusual": "Tonight's cleanup is unusually big",
    "missing": "Kept readings are gone from Home Assistant",
    "silent": "Kept readings have no value",
    "not_recorded": "Kept readings are not being recorded",
    "replaced": "A kept reading looks replaced",
    "disk": "Little disk space left",
    "growth": "The database grows faster than usual",
    "paused": "History Keeper is still paused",
    "shorter_soon": "Some history will be kept shorter",
}
# these have a button in Repairs that settles them
FIXABLE = {"kept_rows_fell", "internals", "unusual", "missing", "replaced", "paused"}


@dataclass
class Problem:
    """Something the user should know."""

    key: str
    level: str
    text: str
    # when this changes the phone hears again, for example about another reading
    about: str = ""

    @property
    def title(self) -> str:
        """Short name."""
        return TITLES[self.key]


def tag(key: str) -> str:
    """One notification per kind of problem; a new one replaces the old."""
    return f"{DOMAIN}_{key}"


class Alerter:
    """Keeps Repairs, the phone and the notification panel in line with the problems."""

    def __init__(self, hass: HomeAssistant, keeper: Keeper) -> None:
        """What was already sent is stored with the settings."""
        self.hass = hass
        self.keeper = keeper

    async def sync(self, problems: list[Problem]) -> None:
        """Tell what is new, take back what is over."""
        sent: dict[str, dict[str, Any]] = self.keeper.state["alerts"]
        now = dt_util.utcnow().timestamp()
        current = {p.key: p for p in problems}
        for key, problem in current.items():
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                key,
                is_fixable=key in FIXABLE,
                severity=ir.IssueSeverity.CRITICAL
                if problem.level == URGENT
                else ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={"text": problem.text},
            )
            before = sent.get(key)
            if (
                before is None
                or before["about"] != problem.about
                or (problem.level == URGENT and now - before["told"] >= DAY)
            ):
                if problem.level != QUIET:
                    await self.tell(key, problem.title, problem.text)
                sent[key] = {
                    "since": before["since"] if before else now,
                    "told": now,
                    "about": problem.about,
                }
        for key in [k for k in sent if k not in current]:
            del sent[key]
            await self.take_back(key)
        for domain, issue_id in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id not in current:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def phones(self) -> list[str]:
        """Chosen phones that can still get a notification.

        The script ends without an error for a phone it doesn't know, so that is
        checked here: a lost phone must not mean a lost alert.
        """
        devices = dr.async_get(self.hass)
        entities = er.async_get(self.hass)
        return [
            device_id
            for device_id in self.keeper.state["phones"]
            if devices.async_get(device_id)
            and any(e.domain == "notify" for e in er.async_entries_for_device(entities, device_id))
        ]

    async def tell(self, key: str, title: str, text: str) -> bool:
        """To the phones, or to Home Assistant's own notifications if that fails."""
        phones = self.phones()
        reached = False
        if phones and self.hass.services.has_service("script", NOTIFY_SCRIPT):
            try:
                await self.hass.services.async_call(
                    "script",
                    NOTIFY_SCRIPT,
                    {
                        "devices": phones,
                        "title": f"{NAME}: {title}",
                        "message": text,
                        "tag": tag(key),
                        "caller_context": NAME,
                        "note": f"Problem {key}. Clears itself when it is over.",
                    },
                    blocking=True,
                )
                reached = True
            except Exception:
                _LOGGER.exception("The phone could not be reached")
        if not reached:
            persistent_notification.async_create(self.hass, text, f"{NAME}: {title}", tag(key))
        return reached

    async def take_back(self, key: str) -> None:
        """The problem is over: remove its notification."""
        persistent_notification.async_dismiss(self.hass, tag(key))
        phones = self.phones()
        if phones and self.hass.services.has_service("script", CLEAR_SCRIPT):
            try:
                await self.hass.services.async_call(
                    "script",
                    CLEAR_SCRIPT,
                    {"devices": phones, "tag": tag(key), "reason": "Solved"},
                    blocking=True,
                )
            except Exception:
                _LOGGER.exception("The notification on the phone could not be cleared")
