"""A real recorder on a real SQLite file, with history made up for the test."""

import itertools
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import (
    EventData,
    Events,
    EventTypes,
    StateAttributes,
    States,
    StatesMeta,
    Statistics,
    StatisticsMeta,
    StatisticsShortTerm,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import session_scope
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from sqlalchemy import func, select

from custom_components.history_keeper import keeper as keeper_module
from custom_components.history_keeper.const import DAY, DOMAIN
from custom_components.history_keeper.keeper import Keeper


@pytest.fixture
def recorder_config() -> dict[str, Any]:
    """The setting the user has to make, and quick commits."""
    return {"purge_keep_days": 36500, "commit_interval": 0}


@pytest.fixture
def recorder_db_url(tmp_path) -> str:
    """A file, because size and free space are part of the tests."""
    return f"sqlite:///{tmp_path}/ha.db"


@pytest.fixture
async def ready(recorder_mock, hass: HomeAssistant) -> HomeAssistant:
    """Home Assistant with everything the integration builds on."""
    for name in ("http", "frontend", "repairs", "persistent_notification"):
        assert await async_setup_component(hass, name, {})
    return hass


class History:
    """Writes and counts rows."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._ids = itertools.count(1)

    async def _db(self, function: Callable[..., Any]) -> Any:
        instance = get_instance(self.hass)
        await instance.async_block_till_done()

        def run() -> Any:
            with session_scope(session=instance.get_session()) as session:
                return function(session)

        return await instance.async_add_executor_job(run)

    async def add(self, name: str, days: int, per_day: int = 1) -> None:
        """Rows from `days` ago until now."""
        now = time.time()

        def write(session: Any) -> None:
            meta = session.execute(select(StatesMeta).where(StatesMeta.entity_id == name)).scalar()
            if meta is None:
                meta = StatesMeta(entity_id=name)
                attributes = StateAttributes(shared_attrs="{}", hash=next(self._ids))
                session.add_all([meta, attributes])
                session.flush()
            else:
                attributes = session.execute(select(StateAttributes)).scalars().first()
            session.add_all(
                States(
                    metadata_id=meta.metadata_id,
                    attributes_id=attributes.attributes_id,
                    state=str(i),
                    last_updated_ts=now - (i + 0.5) / per_day * DAY,
                )
                for i in range(days * per_day)
            )

        await self._db(write)

    async def add_others(self, days: int) -> None:
        """Events, 5-minute and hourly statistics, one a day."""
        now = time.time()

        def write(session: Any) -> None:
            kind, data = EventTypes(event_type="made_up"), EventData(shared_data="{}", hash=1)
            stat = StatisticsMeta(
                statistic_id="made:up", source="made", has_sum=False, name="x", mean_type=1
            )
            session.add_all([kind, data, stat])
            session.flush()
            for i in range(days):
                at = now - (i + 0.5) * DAY
                session.add_all(
                    [
                        Events(
                            event_type_id=kind.event_type_id, data_id=data.data_id, time_fired_ts=at
                        ),
                        StatisticsShortTerm(metadata_id=stat.id, start_ts=at, mean=1.0),
                        Statistics(metadata_id=stat.id, start_ts=at, mean=1.0),
                    ]
                )

        await self._db(write)

    async def count(self, name: str) -> int:
        """Rows of one name."""
        return await self._db(
            lambda s: s.execute(
                select(func.count())
                .select_from(States)
                .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
                .where(StatesMeta.entity_id == name)
            ).scalar_one()
        )

    async def others(self) -> tuple[int, int, int]:
        """Made-up events, 5-minute rows, hourly rows."""
        return await self._db(
            lambda s: (
                s.execute(
                    select(func.count())
                    .select_from(Events)
                    .join(EventTypes, Events.event_type_id == EventTypes.event_type_id)
                    .where(EventTypes.event_type == "made_up")
                ).scalar_one(),
                s.execute(select(func.count()).select_from(StatisticsShortTerm)).scalar_one(),
                s.execute(select(func.count()).select_from(Statistics)).scalar_one(),
            )
        )

    async def drop(self, name: str, rows: int) -> None:
        """Somebody else deletes the newest rows of a reading."""

        def delete(session: Any) -> None:
            for state in session.execute(
                select(States)
                .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
                .where(StatesMeta.entity_id == name)
                .order_by(States.last_updated_ts)
                .limit(rows)
            ).scalars():
                session.delete(state)

        await self._db(delete)


@pytest.fixture
def history(ready: HomeAssistant) -> History:
    """Made-up history."""
    return History(ready)


@pytest.fixture(autouse=True)
def quick() -> Any:
    """No waiting between looks at the database."""
    with patch.object(keeper_module, "POLL", 0):
        yield


@pytest.fixture
async def keeper(ready: HomeAssistant) -> AsyncGenerator[Keeper]:
    """The integration, set up as from the screen."""
    entry = MockConfigEntry(domain=DOMAIN, title="History Keeper")
    entry.add_to_hass(ready)
    assert await ready.config_entries.async_setup(entry.entry_id)
    await ready.async_block_till_done()
    yield entry.runtime_data
    # Home Assistant does this before the recorder closes; the recorder's test fixture does not
    await entry.runtime_data.async_stop()


async def keep(keeper: Keeper, *names: str, standard: int = 30, more: Any = ()) -> None:
    """Choose readings to keep forever, plus other groups."""
    result = await keeper.async_set_rules(
        standard, [{"id": "forever", "items": list(names)}, *more], confirmed=True
    )
    assert result["saved"]


async def for_real(keeper: Keeper) -> dict[str, Any]:
    """Practice mode off and run."""
    await keeper.async_act("practice_off")
    run = await keeper.async_run()
    assert run is not None
    return run
