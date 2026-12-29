"""Reading and trimming the recorder database.

Counting is done with read-only queries. Deleting is only ever done by the
recorder's own code, on the recorder's own thread, a small batch at a time.
"""

from __future__ import annotations

import inspect
import os
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.components.recorder import Recorder, purge
from homeassistant.components.recorder.db_schema import (
    SCHEMA_VERSION,
    Events,
    States,
    StatesMeta,
    StatisticsShortTerm,
)
from homeassistant.components.recorder.tasks import RecorderTask
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.recorder import session_scope
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

TESTED_SCHEMA = 53
EXPECTED = {
    "_purge_events_and_data_ids": ["instance", "session", "events_batch_size", "purge_before"],
    "_select_short_term_statistics_to_purge": ["session", "purge_before", "max_bind_vars"],
    "_purge_short_term_statistics": ["session", "short_term_statistics"],
    "purge_entity_data": ["instance", "entity_filter", "purge_before"],
}


def fingerprint() -> str | None:
    """None when the recorder is as tested, otherwise what is different."""
    different = []
    if SCHEMA_VERSION != TESTED_SCHEMA:
        different.append(f"database version {SCHEMA_VERSION} instead of {TESTED_SCHEMA}")
    for name, parameters in EXPECTED.items():
        function = getattr(purge, name, None)
        code = getattr(inspect.unwrap(function), "__code__", None) if function else None
        if code is None or list(code.co_varnames[: code.co_argcount]) != parameters:
            different.append(name)
    return ", ".join(different) or None


@dataclass
class Size:
    """How big the database is, in bytes."""

    file: int
    used: int  # without the space earlier deletions left free
    disk_free: int | None


@dataclass
class Old:
    """Rows that are older than they should be."""

    by_name: dict[str, int] = field(default_factory=dict)
    events: int = 0
    short_term: int = 0

    @property
    def total(self) -> int:
        """All of them."""
        return sum(self.by_name.values()) + self.events + self.short_term


def names(instance: Recorder) -> dict[int, str]:
    """Every reading the database has history for, also removed ones."""
    with session_scope(session=instance.get_session(), read_only=True) as session:
        return {
            metadata_id: entity_id
            for metadata_id, entity_id in session.execute(
                select(StatesMeta.metadata_id, StatesMeta.entity_id)
            )
            if entity_id
        }


def size(instance: Recorder) -> Size | None:
    """File size, space in use and free disk space; None when not SQLite."""
    url = make_url(instance.db_url)
    if not url.drivername.startswith("sqlite"):
        return None
    with session_scope(session=instance.get_session(), read_only=True) as session:
        pages, free, page = (
            session.execute(text(f"PRAGMA {pragma}")).scalar_one()
            for pragma in ("page_count", "freelist_count", "page_size")
        )
    disk_free = None
    if url.database and os.path.exists(url.database):
        disk_free = shutil.disk_usage(os.path.dirname(os.path.abspath(url.database))).free
    return Size(pages * page, (pages - free) * page, disk_free)


class Closing(HomeAssistantError):
    """Home Assistant is stopping: the recorder is about to close its connections."""

    def __init__(self) -> None:
        """Also what the page shows."""
        super().__init__("Home Assistant is stopping")


# set while stopping; checked between queries, because a query on a connection the
# recorder closes would crash Python
closing = threading.Event()


def _check_closing() -> None:
    """After the session is closed properly, so nothing looks like a database error."""
    if closing.is_set():
        raise Closing


def _older(session: Any, metadata_id: int, before: float) -> int:
    return session.execute(
        select(func.count())
        .select_from(States)
        .where(States.metadata_id == metadata_id, States.last_updated_ts < before)
    ).scalar_one()


def count_old(
    instance: Recorder,
    cutoffs: dict[int, tuple[str, float]],
    others_before: float | None,
) -> Old:
    """Count what is past its time: states per name, events, 5-minute statistics."""
    old = Old()
    with session_scope(session=instance.get_session(), read_only=True) as session:
        for metadata_id, (name, before) in cutoffs.items():
            if closing.is_set():
                break
            if rows := _older(session, metadata_id, before):
                old.by_name[name] = old.by_name.get(name, 0) + rows
        if others_before is not None and not closing.is_set():
            old.events = session.execute(
                select(func.count()).select_from(Events).where(Events.time_fired_ts < others_before)
            ).scalar_one()
            old.short_term = session.execute(
                select(func.count())
                .select_from(StatisticsShortTerm)
                .where(StatisticsShortTerm.start_ts < others_before)
            ).scalar_one()
    _check_closing()
    return old


def count_between(instance: Recorder, windows: dict[int, tuple[float, float]]) -> dict[int, int]:
    """Rows per metadata_id from (inclusive) to (exclusive); the ones to protect."""
    rows = {}
    with session_scope(session=instance.get_session(), read_only=True) as session:
        for metadata_id, (start, end) in windows.items():
            if closing.is_set():
                break
            rows[metadata_id] = session.execute(
                select(func.count())
                .select_from(States)
                .where(
                    States.metadata_id == metadata_id,
                    States.last_updated_ts >= start,
                    States.last_updated_ts < end,
                )
            ).scalar_one()
    _check_closing()
    return rows


class TrimOthersTask(RecorderTask):
    """Trim events and 5-minute statistics, one batch per turn of the queue.

    A batch at a time, like Home Assistant's own purge, so new data and
    backups never have to wait long.
    """

    commit_before = True

    def __init__(self, before: datetime, stop: Any) -> None:
        """`stop` is asked before every batch."""
        self.before = before
        self.stop = stop
        self.failed: str | None = None

    def run(self, instance: Recorder) -> None:
        """Delete one batch, then queue the next."""
        if self.stop():
            return
        try:
            with session_scope(session=instance.get_session()) as session:
                more = purge._purge_events_and_data_ids(instance, session, 1, self.before)
                rows, more_rows = purge._select_short_term_statistics_to_purge(
                    session, self.before, instance.max_bind_vars
                )
                if rows:
                    purge._purge_short_term_statistics(session, rows)
        except Exception as err:
            # noted for the run; the recorder still gets to see it, so it can recover
            self.failed = f"{type(err).__name__}: {err}"
            raise
        if more or more_rows:
            instance.queue_task(self)
