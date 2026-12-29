"""The nightly run, its safety checks, and the state everything else shows."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from homeassistant.components.recorder.db_schema import SCHEMA_VERSION
from homeassistant.components.recorder.util import async_migration_in_progress
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import database
from .alerts import QUIET, SOON, URGENT, Alerter, Problem
from .const import (
    DAY,
    EVENT_RUN,
    GROWTH_FACTOR,
    KEEP_RUNS,
    LATE_AFTER,
    MIN_FREE,
    MISSING_GRACE,
    PURGE_BATCH,
    RUN_AT,
    RUN_TIMEOUT,
    SIGNAL_UPDATE,
    STALL_TIMEOUT,
    STORAGE_KEY,
    STORAGE_VERSION,
    UNUSUAL_FACTOR,
    UNUSUAL_FLOOR,
    WARMUP,
)
from .model import FOREVER, Book, Decision, Snapshot, from_days

_LOGGER = logging.getLogger(__name__)

POLL = 2.0
type KeeperEntry = ConfigEntry[Keeper]


class Stop(Exception):
    """End tonight's run early; the reason is for the user."""


def _list(names: list[str], most: int = 4) -> str:
    more = len(names) - most
    return ", ".join(names[:most]) + (f" and {more} more" if more > 0 else "")


def _day(timestamp: float) -> str:
    when = dt_util.as_local(dt_util.utc_from_timestamp(timestamp))
    return f"{when:%A, %B} {when.day}"


class Keeper:
    """One per Home Assistant."""

    def __init__(self, hass: HomeAssistant, entry: KeeperEntry) -> None:
        """Nothing is read or started yet."""
        self.hass = hass
        self.entry = entry
        self.store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY, atomic_writes=True
        )
        self.book = Book()
        self.state: dict[str, Any] = {}
        self.meta: dict[int, str] = {}
        self.size: database.Size | None = None
        self.problems: list[Problem] = []
        self.alerter = Alerter(hass, self)
        self.running: str | None = None
        self.lock = asyncio.Lock()
        self.closing = False
        self.reading: set[asyncio.Future[Any]] = set()  # queries that are going on
        self.started = time.monotonic()

    # -- start and stop ----------------------------------------------------

    async def async_start(self) -> None:
        """Load the settings and plan the nightly run."""
        database.closing.clear()
        data = await self.store.async_load() or {}
        self.book = Book(data.get("book"))
        self.state = {
            "practice": True,
            "paused_at": None,
            "tripped": None,  # kept rows fell: nothing is deleted until the user looked
            "unusual": None,  # held back because of its size
            "approved": None,  # rows the user agreed to for one night
            "allowed": None,  # difference in Home Assistant's code the user accepted
            "phones": [],
            "runs": [],
            "log": [],
            "last_good": None,
            "last_try": None,
            "installed": dt_util.utcnow().timestamp(),
            "baseline": None,
            "sizes": [],
            "alerts": {},
            "min_free": MIN_FREE,
            **data.get("state", {}),
        }
        if self.hass.state is CoreState.running:
            # added or reloaded while everything is up already: no warm-up needed
            self.started -= WARMUP
        await self.async_look()
        hour, minute = RUN_AT
        self.entry.async_on_unload(
            async_track_time_change(self.hass, self._nightly, hour=hour, minute=minute, second=0)
        )
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self._hourly, timedelta(hours=1))
        )

    async def async_stop(self) -> None:
        """Stop waiting for the database and write everything down."""
        self.closing = True
        database.closing.set()
        # also those nobody waits for any more, like a preview of a closed page: a query
        # that is still going on when the recorder closes its connections crashes Python
        if self.reading:
            await asyncio.wait(set(self.reading))
        async with self.lock:
            await self.async_save()

    async def async_save(self) -> None:
        """Write settings and state now, not later."""
        await self.store.async_save({"book": self.book.as_dict(), "state": self.state})

    @callback
    def async_changed(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def _nightly(self, _now: datetime) -> None:
        if not self.running:
            await self.async_run()

    async def _hourly(self, _now: datetime) -> None:
        now = dt_util.utcnow().timestamp()
        if self.running:
            return
        if self.busy() is None and now - (self.state["last_try"] or self.state["installed"]) > (
            26 * 3600
        ):
            # Home Assistant was down or busy at the usual time
            await self.async_run()
            return
        await self.async_look()

    # -- looking -----------------------------------------------------------

    @callback
    def snapshot(self) -> Snapshot:
        """Copy what the identity rules need from the registries and states."""
        devices = dr.async_get(self.hass)
        return Snapshot(
            entries=[
                {
                    "id": e.id,
                    "entity_id": e.entity_id,
                    "platform": e.platform,
                    "unique_id": e.unique_id,
                    "device_id": e.device_id,
                    "original_name": e.original_name,
                    "unit": e.unit_of_measurement,
                    "device_class": e.device_class or e.original_device_class,
                    "created": e.created_at.timestamp(),
                    "disabled": e.disabled_by is not None,
                }
                for e in er.async_get(self.hass).entities.values()
            ],
            devices=[
                {
                    "id": d.id,
                    "name": d.name_by_user or d.name,
                    "identifiers": sorted(
                        "|".join(map(str, i)) for i in (*d.identifiers, *d.connections)
                    ),
                }
                for d in devices.devices
            ],
            states={
                s.entity_id: {
                    "name": s.name,
                    "unit": s.attributes.get("unit_of_measurement"),
                    "device_class": s.attributes.get("device_class"),
                    "available": s.state != STATE_UNAVAILABLE,
                }
                for s in self.hass.states.async_all()
            },
        )

    async def _db(self, function: Callable[..., Any], *args: Any) -> Any:
        """Run a query on the recorder's threads; none is started while stopping."""
        if self.closing:
            raise database.Closing
        instance = get_instance(self.hass)
        query = instance.async_add_executor_job(function, instance, *args)
        self.reading.add(query)
        query.add_done_callback(self._read)
        # not awaited itself: a cancelled caller does not stop the thread, so it stays in the set
        await asyncio.wait((query,))
        return query.result()

    @callback
    def _read(self, query: asyncio.Future[Any]) -> None:
        self.reading.discard(query)
        if not query.cancelled():
            query.exception()  # seen, also when the caller is gone

    async def async_look(self) -> None:
        """Follow renames, measure, and work out what is wrong."""
        async with self.lock:
            if self.closing:
                return
            await self._look()
            await self._report()

    async def _look(self) -> Snapshot:
        now = dt_util.utcnow().timestamp()
        try:
            if not async_migration_in_progress(self.hass):
                self.meta = await self._db(database.names)
                self.size = await self._db(database.size)
        except database.Closing:
            pass
        except Exception:
            _LOGGER.exception("The database could not be read")
        snap = self.snapshot()
        if self.settled():
            # while Home Assistant starts, half of everything looks missing
            for item, note in self.book.look(snap, self.meta, now):
                self.log(f"{item.entity_id} {note}")
        if self.size:
            today = int(now // DAY)
            sizes = [s for s in self.state["sizes"] if s[0] != today][-59:]
            self.state["sizes"] = [*sizes, [today, self.size.used]]
        return snap

    def log(self, text: str) -> None:
        """Keep a line for the page."""
        _LOGGER.info(text)
        self.state["log"] = [
            *self.state["log"][-99:],
            {"at": dt_util.utcnow().timestamp(), "text": text},
        ]

    async def _report(self) -> None:
        if self.settled():
            self.problems = self.find_problems()
            await self.alerter.sync(self.problems)
        await self.async_save()
        self.async_changed()

    def growth(self) -> int | None:
        """Bytes per day over the last week."""
        sizes = self.state["sizes"][-8:]
        if len(sizes) < 2:
            return None
        return int((sizes[-1][1] - sizes[0][1]) / (sizes[-1][0] - sizes[0][0]))

    def _growing_fast(self) -> bool:
        steps = [
            (b[1] - a[1]) / (b[0] - a[0])
            for a, b in zip(self.state["sizes"], self.state["sizes"][1:], strict=False)
        ]
        if len(steps) < 10:
            return False
        usual = max(median(steps[-17:-3]), 5_000_000)
        return all(step > GROWTH_FACTOR * usual for step in steps[-3:])

    def find_problems(self) -> list[Problem]:
        """Everything the user should know right now."""
        now = dt_util.utcnow().timestamp()
        state, found = self.state, []
        instance = get_instance(self.hass)
        if state["tripped"]:
            found.append(Problem("kept_rows_fell", URGENT, state["tripped"]["text"]))
        needed = self.book.needed_days()
        if instance.auto_purge and instance.keep_days < needed:
            found.append(
                Problem(
                    "global_days",
                    URGENT,
                    f"Home Assistant deletes everything older than {instance.keep_days} days "
                    "at 4:12 every night, readings you want to keep included. Set "
                    "purge_keep_days to 36500 under recorder in configuration.yaml and restart.",
                    str(instance.keep_days),
                )
            )
        internals = database.fingerprint()
        changed = bool(internals) and internals != state["allowed"]
        if changed:
            found.append(
                Problem(
                    "internals",
                    SOON,
                    "This version of Home Assistant changed code that History Keeper relies on "
                    f"({internals}). Nothing is deleted until History Keeper is updated, or you "
                    "allow it anyway. Your history is safe, the database just grows.",
                    str(internals),
                )
            )
        if state["unusual"]:
            found.append(
                Problem(
                    "unusual",
                    SOON,
                    f"It would delete {state['unusual']['rows']:,} rows, far more than usual, so "
                    "nothing was deleted. Look at the preview, then allow it for one night.",
                )
            )
        if state["paused_at"] and now - state["paused_at"] > 7 * DAY:
            found.append(
                Problem(
                    "paused",
                    SOON,
                    f"Paused since {_day(state['paused_at'])}. Nothing is deleted meanwhile.",
                )
            )
        blocked = any((state["tripped"], state["unusual"], state["paused_at"], changed))
        if not blocked and now - (state["last_good"] or state["installed"]) > LATE_AFTER:
            last = state["runs"][-1]["note"] if state["runs"] else None
            found.append(
                Problem(
                    "late",
                    SOON,
                    "The nightly cleanup has not finished properly for two nights. Nothing kept "
                    f"is lost, but the database grows. Last reason: {last or 'it never started'}.",
                )
            )
        found.extend(self._reading_problems(now))
        if self.size and self.size.disk_free is not None:
            free = self.size.disk_free
            if free < state["min_free"]:
                found.append(
                    Problem("disk", SOON, f"{free / 1e9:.0f} GB left on the disk of the database.")
                )
        if self._growing_fast():
            found.append(
                Problem(
                    "growth",
                    SOON,
                    f"{(self.growth() or 0) / 1e6:.0f} MB a day this week, more than twice the "
                    "usual for three days. The biggest readings are on the History Keeper page.",
                )
            )
        return found

    def _reading_problems(self, now: float) -> list[Problem]:
        found = []
        snap = self.snapshot()
        longer = self.book.longer()
        suggestions = self.book.suggestions(snap)
        if suggestions:
            pairs = [f"{s['old']} by {s['new']}" for s in suggestions]
            found.append(
                Problem(
                    "replaced",
                    SOON,
                    f"Looks replaced: {_list(pairs)}. Linking keeps the old history and treats "
                    "the new reading the same way.",
                    ",".join(s["registry_id"] for s in suggestions),
                )
            )
        matched = {s["item"] for s in suggestions}
        gone = [
            i.entity_id
            for i in longer
            if i.missing_since is not None
            and not i.known_gone
            and i.id not in matched
            and now - i.missing_since > MISSING_GRACE
        ]
        if gone:
            found.append(
                Problem(
                    "missing",
                    SOON,
                    f"{_list(gone)}. The history stays, but nothing new is added.",
                    ",".join(sorted(gone)),
                )
            )
        silent = [
            i.entity_id for i in longer if i.silent_since and now - i.silent_since > MISSING_GRACE
        ]
        if silent:
            found.append(
                Problem(
                    "silent",
                    SOON,
                    f"{_list(silent)} unavailable for more than a day. The history stays; check "
                    "the battery or the connection.",
                    ",".join(sorted(silent)),
                )
            )
        record = get_instance(self.hass).entity_filter
        off = [
            i.entity_id
            for i in longer
            if i.missing_since is None
            and (
                (record is not None and not record(i.entity_id))
                or snap.by_name.get(i.entity_id, {}).get("disabled")
            )
        ]
        if off:
            found.append(
                Problem(
                    "not_recorded",
                    SOON,
                    f"{_list(off)}: disabled, or left out under recorder in configuration.yaml.",
                    ",".join(sorted(off)),
                )
            )
        if self.book.holds:
            first = min(h["until"] for h in self.book.holds.values())
            found.append(
                Problem(
                    "shorter_soon",
                    QUIET,
                    f"{_list(sorted(self.book.holds))}: older history goes from {_day(first)} on. "
                    "Put them back on the History Keeper page if that is not what you want.",
                )
            )
        return found

    # -- may it run? -------------------------------------------------------

    def settled(self) -> bool:
        """Home Assistant is up long enough for every integration to be back."""
        return self.hass.state is CoreState.running and (time.monotonic() - self.started >= WARMUP)

    def _backup_running(self) -> bool:
        manager = self.hass.data.get("backup")
        state = getattr(getattr(manager, "state", None), "value", None)
        return state not in (None, "idle")

    def busy(self) -> str | None:
        """Reasons that pass by themselves; the run is tried again within the hour."""
        instance = get_instance(self.hass)
        if not self.settled():
            return "Home Assistant has only just started"
        if async_migration_in_progress(self.hass) or instance.schema_version != SCHEMA_VERSION:
            return "Home Assistant is updating its database"
        if not instance.recording or not instance.is_alive():
            return "the recorder is not running"
        if self._backup_running():
            return "a backup is running"
        return None

    def blocked(self) -> str | None:
        """Reasons only the user can take away."""
        if self.state["tripped"]:
            return "stopped because kept history went missing"
        if self.state["paused_at"]:
            return "paused"
        internals = database.fingerprint()
        if internals and internals != self.state["allowed"]:
            return "Home Assistant changed its database code"
        instance = get_instance(self.hass)
        if (
            not self.state["practice"]
            and instance.auto_purge
            and instance.keep_days < self.book.needed_days()
        ):
            return "Home Assistant itself deletes too early"
        return None

    # -- the run -----------------------------------------------------------

    async def async_run(self) -> dict[str, Any] | None:
        """Tonight's cleanup. None when it could not start right now."""
        if self.lock.locked() and self.running:
            raise HomeAssistantError("A run is already going on")
        async with self.lock:
            if self.closing:
                return None
            if busy := self.busy():
                _LOGGER.info("Not now: %s", busy)
                return None
            now = dt_util.utcnow().timestamp()
            self.state["last_try"] = now
            run: dict[str, Any] = {
                "at": now,
                "practice": self.state["practice"],
                "result": "good",
                "planned": 0,
                "deleted": 0,
                "readings": 0,
                "note": None,
            }
            self.running = "Checking"
            self.async_changed()
            try:
                if blocked := self.blocked():
                    run["result"], run["note"] = "held", blocked
                else:
                    await self._run(run, now)
            except database.Closing:
                run["result"], run["note"] = "stopped", "Home Assistant is stopping"
            except Stop as stop:
                run["result"], run["note"] = "stopped", str(stop)
            except Exception as err:
                _LOGGER.exception("The nightly cleanup failed")
                run["result"], run["note"] = "failed", f"{type(err).__name__}: {err}"
            finally:
                self.running = None
            run["seconds"] = round(dt_util.utcnow().timestamp() - now)
            if run["result"] == "good":
                self.state["last_good"] = now
            self.state["runs"] = [*self.state["runs"], run][-KEEP_RUNS:]
            self.hass.bus.async_fire(EVENT_RUN, run)
            if self.closing:
                # cut short by a restart: go on within the hour after it, not next night
                self.state["last_try"] = now - 2 * DAY
                await self.async_save()
                return run
            try:
                self.size = await self._db(database.size)
            except database.Closing:
                pass
            except Exception:
                _LOGGER.exception("The database could not be measured")
            await self._report()
            return run

    def _cutoffs(self, decisions: dict[str, Decision], now: float) -> dict[int, tuple[str, float]]:
        return {
            metadata_id: (name, now - decisions[name].days * DAY)
            for metadata_id, name in self.meta.items()
            if decisions[name].days != FOREVER
        }

    async def _run(self, run: dict[str, Any], now: float) -> None:
        snap = await self._look()
        if not self.meta:
            raise Stop("the database could not be read")
        decisions = self.book.with_holds(
            self.book.decide(self.meta.values(), snap), now, commit=True
        )
        # rows that must still be there afterwards; a day of slack at the old end
        guard = {
            m: (0.0 if d.days == FOREVER else now - (d.days - 1) * DAY, now)
            for m, name in self.meta.items()
            if (d := decisions[name]).days > self.book.standard
        }
        await self._check_baseline(decisions)
        before = await self._db(database.count_between, guard)
        cutoffs = self._cutoffs(decisions, now)
        others = now - self.book.standard * DAY
        old = await self._db(database.count_old, cutoffs, others)
        run["planned"], run["readings"] = old.total, len(old.by_name)
        if not run["practice"]:
            self._check_size(old.total, now)
            for metadata_id in await self._delete(run, old, decisions, guard, before, others):
                cutoffs.pop(metadata_id, None)
            left = await self._db(database.count_old, cutoffs, others)
            run["deleted"] = old.total - left.total
            if left.total:
                run["result"] = "incomplete"
                run["note"] = f"{left.total:,} old rows are still there"
        after = await self._db(database.count_between, guard)
        self._compare(before, after)
        self.state["baseline"] = {
            "at": now,
            "rows": {str(m): after[m] for m in guard if decisions[self.meta[m]].days == FOREVER},
        }

    async def _check_baseline(self, decisions: dict[str, Decision]) -> None:
        """Did kept rows go missing since the last run, whoever deleted them?"""
        baseline = self.state["baseline"]
        if not baseline:
            return
        # a name that lost its last row is dropped from the database, so look by id
        still = {
            int(m): rows
            for m, rows in baseline["rows"].items()
            if (name := self.meta.get(int(m))) is None or decisions[name].days == FOREVER
        }
        counts = await self._db(database.count_between, {m: (0.0, baseline["at"]) for m in still})
        self._compare(still, counts, " since the last run")

    def _compare(self, before: dict[int, int], after: dict[int, int], when: str = "") -> None:
        fell = {m: before[m] - after.get(m, 0) for m in before if after.get(m, 0) < before[m]}
        if not fell:
            return
        names = [self.meta.get(m, "a removed reading") for m in fell]
        text = (
            f"{sum(fell.values()):,} rows of {_list(names)} disappeared{when}. All deleting has "
            "stopped. A backup from before still has them. Check, then let it go on."
        )
        self.state["tripped"] = {"at": dt_util.utcnow().timestamp(), "text": text}
        # what is gone is gone; compare with what is there now from here on
        self.state["baseline"] = None
        raise Stop("kept history went missing")

    def _check_size(self, planned: int, now: float) -> None:
        """A sudden mountain of rows to delete is more often a mistake than a fact."""
        approved, self.state["approved"] = self.state["approved"], None
        self.state["unusual"] = None
        if planned <= UNUSUAL_FLOOR or (approved and planned <= approved * 1.5):
            return
        usual = [r["planned"] for r in self.state["runs"][-14:] if r["result"] == "good"]
        real = [r["at"] for r in self.state["runs"] if r["result"] == "good" and not r["practice"]]
        nights = max(1.0, (now - real[-1]) / DAY) if real else 1.0
        if usual and planned <= UNUSUAL_FACTOR * max(usual) * nights:
            return
        self.state["unusual"] = {"at": now, "rows": planned}
        raise Stop(f"{planned:,} rows is far more than usual")

    async def _delete(
        self,
        run: dict[str, Any],
        old: database.Old,
        decisions: dict[str, Decision],
        guard: dict[int, tuple[float, float]],
        before: dict[int, int],
        others: float,
    ) -> set[int]:
        """Returns the readings that got a longer time while the run was going on."""
        skipped: set[int] = set()
        deadline = time.monotonic() + RUN_TIMEOUT
        by_days: dict[int, list[str]] = {}
        for name in old.by_name:
            by_days.setdefault(int(decisions[name].days), []).append(name)
        batches = [
            (days, names[i : i + PURGE_BATCH])
            for days, names in sorted(by_days.items())
            for i in range(0, len(names), PURGE_BATCH)
        ]
        ids = {name: m for m, name in self.meta.items()}
        for number, (days, names) in enumerate(batches, 1):
            self.running = f"Deleting, part {number} of {len(batches) + 1}"
            self.async_changed()
            await self._wait_while_busy(deadline)
            # something may have been renamed or added to a list a moment ago
            snap = self.snapshot()
            fresh = self.book.decide(names, snap)
            safe = [n for n in names if fresh[n].days <= days]
            skipped.update(ids[n] for n in names if n not in safe)
            if not safe:
                continue
            start = dt_util.utcnow().timestamp()
            await self.hass.services.async_call(
                "recorder",
                "purge_entities",
                {"entity_id": safe, "keep_days": days},
                blocking=True,
            )
            cutoffs = {ids[n]: (n, start - days * DAY) for n in safe}

            async def left(cutoffs: dict[int, tuple[str, float]] = cutoffs) -> int:
                return (await self._db(database.count_old, cutoffs, None)).total

            await self._wait_until_gone(left, deadline)
            run["deleted"] += sum(old.by_name[n] for n in safe)
            self._compare(before, await self._db(database.count_between, guard))
        self.running = "Deleting old events"
        self.async_changed()
        await self._wait_while_busy(deadline)
        task = database.TrimOthersTask(
            dt_util.utc_from_timestamp(others),
            lambda: self.closing or self.state["practice"] or bool(self.state["paused_at"]),
        )
        get_instance(self.hass).queue_task(task)

        async def others_left() -> int:
            if task.failed:
                raise Stop(f"events could not be trimmed: {task.failed}")
            return (await self._db(database.count_old, {}, others)).total

        await self._wait_until_gone(others_left, deadline)
        return skipped

    def _check_stop(self) -> None:
        if self.closing:
            raise Stop("Home Assistant is stopping")
        if self.state["paused_at"]:
            raise Stop("paused")
        if self.state["practice"]:
            raise Stop("practice mode was turned on")

    async def _wait_while_busy(self, deadline: float) -> None:
        self._check_stop()
        while busy := self.busy():
            self._check_stop()
            if time.monotonic() > deadline:
                raise Stop(f"gave up waiting: {busy}")
            await asyncio.sleep(POLL)

    async def _wait_until_gone(self, left: Callable[[], Any], deadline: float) -> None:
        """The recorder deletes on its own thread; watch the rows disappear."""
        lowest, moved = math.inf, time.monotonic()
        while rows := await left():
            self._check_stop()
            now = time.monotonic()
            if rows < lowest or self._backup_running():
                lowest, moved = min(rows, lowest), now
            if now - moved > STALL_TIMEOUT:
                raise Stop("the recorder stopped deleting")
            if now > deadline:
                raise Stop("it took too long, the rest follows tomorrow")
            await asyncio.sleep(POLL)

    # -- the user ----------------------------------------------------------

    async def async_preview(
        self, standard: int | None = None, rules: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """What the next run would delete, with the settings as they are or a draft."""
        now = dt_util.utcnow().timestamp()
        self.meta = await self._db(database.names)
        snap = self.snapshot()
        book = Book(self._copy())
        if rules is not None:
            book.set_rules(standard or book.standard, rules, snap, now)
        plain = book.decide(self.meta.values(), snap)
        held = book.with_holds(plain, now, commit=False)
        current = self.book.with_holds(
            self.book.decide(self.meta.values(), snap), now, commit=False
        )
        old = await self._db(
            database.count_old, self._cutoffs(held, now), now - book.standard * DAY
        )
        shorter = [
            {
                "name": name,
                "from": from_days(current[name].days),
                "to": from_days(plain[name].days),
                "why": plain[name].why,
            }
            for name in plain
            if plain[name].days < current[name].days
        ]
        return {
            "rows": old.total,
            "events": old.events,
            "short_term": old.short_term,
            "readings": sorted(
                (
                    {"name": n, "rows": r, "days": from_days(held[n].days), "why": held[n].why}
                    for n, r in old.by_name.items()
                ),
                key=lambda x: -x["rows"],
            ),
            "shorter": sorted(shorter, key=lambda x: x["name"]),
            "kept": sum(d.days == FOREVER for d in held.values()),
        }

    def _copy(self) -> dict[str, Any]:
        # through JSON, so a draft can never touch the real book
        return json.loads(json.dumps(self.book.as_dict()))

    async def async_set_rules(
        self, standard: int, rules: list[dict[str, Any]], *, confirmed: bool
    ) -> dict[str, Any]:
        """Save the page's settings; keeping less needs the user's yes first."""
        preview = await self.async_preview(standard, rules)
        if preview["shorter"] and not confirmed:
            return {"saved": False, **preview}
        if self.running:
            raise HomeAssistantError("The cleanup is running, try again when it is done")
        async with self.lock:
            now = dt_util.utcnow().timestamp()
            snap = self.snapshot()
            before = self.book.with_holds(
                self.book.decide(self.meta.values(), snap), now, commit=True
            )
            self.book.set_rules(standard, rules, snap, now)
            after = self.book.decide(self.meta.values(), snap)
            if confirmed:
                self.book.confirm({n: d for n, d in after.items() if d.days < before[n].days})
            self.book.with_holds(after, now, commit=True)
            self.log("Settings changed")
            await self._look()
            await self._report()
        return {"saved": True, **preview}

    async def async_act(self, action: str, item: str | None = None) -> None:
        """Buttons on the page and in Repairs."""
        now = dt_util.utcnow().timestamp()
        if action == "pause":
            # at once: a run that is going on stops at the next batch
            self.state["paused_at"] = now
            self.async_changed()
        elif action == "practice_on":
            self.state["practice"] = True
            self.async_changed()
        elif self.running:
            raise HomeAssistantError("The cleanup is running, try again when it is done")
        async with self.lock:
            match action:
                case "pause" | "practice_on":
                    pass
                case "resume":
                    self.state["paused_at"] = None
                case "practice_off":
                    self.state["practice"] = False
                case "kept_rows_fell":
                    self.state["tripped"] = self.state["baseline"] = None
                case "internals":
                    self.state["allowed"] = database.fingerprint()
                case "unusual":
                    if self.state["unusual"]:
                        self.state["approved"] = self.state["unusual"]["rows"]
                    self.state["unusual"] = None
                case "missing":
                    for known in self.book.longer():
                        if known.missing_since is not None and item in (None, known.id):
                            known.known_gone = True
                case "replaced" | "not_replaced":
                    self._link(action == "replaced", item)
                case _:
                    raise HomeAssistantError(f"Unknown action {action}")
            self.log(f"You chose: {action.replace('_', ' ')}")
            await self._look()
            await self._report()

    def _link(self, yes: bool, item_id: str | None) -> None:
        snap = self.snapshot()
        for suggestion in self.book.suggestions(snap):
            if item_id not in (None, suggestion["item"]):
                continue
            old = self.book.items[suggestion["item"]]
            if yes:
                new = self.book.item_for(suggestion["new"], snap)
                self.book.join(old.id, new.id)
                self.log(f"{suggestion['old']} continues as {suggestion['new']}")
            else:
                old.dismissed.append(suggestion["registry_id"])
