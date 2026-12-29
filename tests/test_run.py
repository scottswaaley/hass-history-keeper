"""The nightly run against a real recorder."""

import asyncio
import threading
import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.history_keeper import database
from custom_components.history_keeper import keeper as keeper_module
from custom_components.history_keeper.const import DAY

from .conftest import for_real, keep


def does_nothing(instance, entity_filter, purge_before) -> bool:
    """Says it is done, and is not."""
    return True


async def test_practice_deletes_nothing(keeper, history) -> None:
    await history.add("sensor.rain", 400)
    await history.add("sensor.noise", 400)
    await history.add_others(400)
    await keep(keeper, "sensor.rain")
    run = await keeper.async_run()
    assert run["result"] == "good"
    assert run["planned"] == 370 * 3
    assert run["deleted"] == 0
    assert await history.count("sensor.noise") == 400
    assert keeper.state["last_good"]


async def test_real_run(keeper, history) -> None:
    await history.add("sensor.rain", 400)
    await history.add("sensor.noise", 400)
    await history.add("sensor.power", 400)
    await history.add("sensor.removed_long_ago", 400)
    await history.add_others(400)
    await keep(
        keeper,
        "sensor.rain",
        more=[
            {"name": "Power", "days": 7, "items": ["sensor.power"]},
        ],
    )
    run = await for_real(keeper)
    assert run["result"] == "good", run
    assert run["deleted"] == run["planned"]
    assert await history.count("sensor.rain") == 400
    assert await history.count("sensor.noise") == 30
    assert await history.count("sensor.power") == 7
    assert await history.count("sensor.removed_long_ago") == 30
    events, short, hourly = await history.others()
    assert (events, short, hourly) == (30, 30, 400)
    again = await keeper.async_run()
    assert again["planned"] == 0


async def test_many_batches(keeper, history) -> None:
    for i in range(23):
        await history.add(f"sensor.n{i}", 40)
    await history.add("sensor.rain", 40)
    await keep(keeper, "sensor.rain")
    with patch.object(keeper_module, "PURGE_BATCH", 5):
        run = await for_real(keeper)
    assert run["deleted"] == 230
    assert await history.count("sensor.rain") == 40


async def test_rename_then_run(keeper, history, ready) -> None:
    """Home Assistant moves the history along; the reading stays protected."""
    registry = er.async_get(ready)
    registry.async_get_or_create("sensor", "zha", "u1", suggested_object_id="rain")
    ready.states.async_set("sensor.rain", "1")
    await history.add("sensor.rain", 100)
    await keep(keeper, "sensor.rain")
    registry.async_update_entity("sensor.rain", new_entity_id="sensor.rain_total")
    ready.states.async_remove("sensor.rain")
    ready.states.async_set("sensor.rain_total", "2")
    await ready.async_block_till_done()
    await get_instance(ready).async_block_till_done()
    run = await for_real(keeper)
    assert run["result"] == "good", run
    assert await history.count("sensor.rain_total") >= 100
    assert [i.entity_id for i in keeper.book.longer()] == ["sensor.rain_total"]


async def test_rename_onto_used_name(keeper, history, ready) -> None:
    """Home Assistant can't move the history then; both halves stay."""
    registry = er.async_get(ready)
    registry.async_get_or_create("sensor", "zha", "u1", suggested_object_id="rain")
    await history.add("sensor.rain", 100)
    await history.add("sensor.rain_total", 90)
    await keep(keeper, "sensor.rain")
    registry.async_update_entity("sensor.rain", new_entity_id="sensor.rain_total")
    await ready.async_block_till_done()
    await get_instance(ready).async_block_till_done()
    assert await history.count("sensor.rain") == 100  # not moved
    await for_real(keeper)
    assert await history.count("sensor.rain") == 100
    assert await history.count("sensor.rain_total") == 90


async def test_device_vanishes_and_returns(keeper, history, ready, freezer) -> None:
    """The history of a removed device stays, and its return is noticed."""
    entry = MockConfigEntry(domain="zha")
    entry.add_to_hass(ready)
    devices, entities = dr.async_get(ready), er.async_get(ready)

    def pair(identifier: str, unique_id: str, name: str = "gauge"):
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("zha", identifier)}, name="Rain gauge"
        )
        return device, entities.async_get_or_create(
            "sensor",
            "zha",
            unique_id,
            suggested_object_id=name,
            device_id=device.id,
            config_entry=entry,
            original_name="Tips",
            unit_of_measurement="mm",
        )

    device, reading = pair("aa", "aa-1")
    ready.states.async_set("sensor.gauge", "1")
    await history.add("sensor.gauge", 100)
    await keep(keeper, more=[{"name": "Gauge", "days": None, "devices": [device.id]}])

    devices.async_remove_device(device.id)
    ready.states.async_remove("sensor.gauge")
    await ready.async_block_till_done()
    assert entities.async_get("sensor.gauge") is None
    run = await for_real(keeper)
    assert run["result"] == "good", run
    assert await history.count("sensor.gauge") >= 100
    assert "missing" not in {p.key for p in keeper.problems}
    freezer.tick(timedelta(days=2))
    await keeper.async_look()
    assert "missing" in {p.key for p in keeper.problems}

    # the same device again
    _, back = pair("aa", "aa-1")
    assert back.id == reading.id
    ready.states.async_set("sensor.gauge", "1")
    await keeper.async_look()
    assert not keeper.problems, keeper.problems

    # broken for good, a new one of the same kind under another name
    devices.async_remove_device(
        devices.async_get_device_by_identifier(("zha", "aa"), entry.entry_id).id
    )
    ready.states.async_remove("sensor.gauge")
    await ready.async_block_till_done()
    await keeper.async_look()
    freezer.tick(timedelta(hours=1))
    pair("bb", "bb-1", "gauge_new")
    ready.states.async_set("sensor.gauge_new", "1")
    await ready.async_block_till_done()
    await keeper.async_look()
    assert {p.key for p in keeper.problems} == {"replaced"}
    await keeper.async_act("replaced")
    assert not keeper.problems, keeper.problems
    [item] = keeper.book.longer()
    assert item.entity_id == "sensor.gauge_new"
    assert "sensor.gauge" in item.names
    await keeper.async_run()
    assert await history.count("sensor.gauge") >= 100


async def test_other_deletion_stops_everything(keeper, history, ready) -> None:
    await history.add("sensor.rain", 100)
    await history.add("sensor.noise", 100)
    await keep(keeper, "sensor.rain")
    await for_real(keeper)
    await history.drop("sensor.rain", 5)
    await history.add("sensor.noise", 100)
    before = await history.count("sensor.noise")
    run = await keeper.async_run()
    assert run["result"] == "stopped"
    assert keeper.problems[0].key == "kept_rows_fell"
    assert await history.count("sensor.noise") == before
    # and it stays stopped until the user says so
    assert (await keeper.async_run())["result"] == "held"
    await keeper.async_act("kept_rows_fell")
    assert (await keeper.async_run())["result"] == "good"


async def test_loss_during_run_stops_it(keeper, history) -> None:
    """If a batch ever took kept rows, the next batch must not start."""
    await history.add("sensor.rain", 100)
    await history.add("sensor.a", 100)
    await history.add("sensor.b", 100)
    await keep(keeper, "sensor.rain")
    real = database.count_between
    calls = 0

    def fewer(instance, windows):
        nonlocal calls
        calls += 1
        rows = real(instance, windows)
        return rows if calls < 2 else {m: n - 1 for m, n in rows.items()}

    with (
        patch.object(keeper_module, "PURGE_BATCH", 1),
        patch.object(database, "count_between", fewer),
    ):
        run = await for_real(keeper)
    assert run["result"] == "stopped"
    assert sorted([await history.count("sensor.a"), await history.count("sensor.b")]) == [30, 100]


async def test_unusual_amount_waits_for_yes(keeper, history) -> None:
    await history.add("sensor.rain", 60)
    await history.add("sensor.noise", 60)
    await keep(keeper, "sensor.rain")
    with patch.object(keeper_module, "UNUSUAL_FLOOR", 5):
        run = await for_real(keeper)
        assert run["result"] == "stopped"
        assert {p.key for p in keeper.problems} == {"unusual"}
        assert await history.count("sensor.noise") == 60
        await keeper.async_act("unusual")
        assert (await keeper.async_run())["deleted"] == 30
        # the yes was for one night
        await history.add("sensor.noise", 600)
        assert (await keeper.async_run())["result"] == "stopped"


async def test_practice_nights_set_the_usual(keeper, history) -> None:
    await history.add("sensor.noise", 60)
    with patch.object(keeper_module, "UNUSUAL_FLOOR", 5):
        await keeper.async_run()
        assert (await for_real(keeper))["result"] == "good"


async def test_backup_waits(keeper, history, ready) -> None:
    class Manager:
        class state:
            value = "create_backup"

    with patch.dict(ready.data, {"backup": Manager}):
        assert await keeper.async_run() is None
        assert keeper.state["last_try"] is None


async def test_changed_internals_pause(keeper, history) -> None:
    await history.add("sensor.noise", 60)
    with patch.object(database, "TESTED_SCHEMA", 1):
        assert (await for_real(keeper))["result"] == "held"
        assert {p.key for p in keeper.problems} == {"internals"}
        await keeper.async_act("internals")
        assert (await keeper.async_run())["result"] == "good"
    assert await history.count("sensor.noise") == 30


async def test_recorder_that_stops_deleting(keeper, history) -> None:
    await history.add("sensor.noise", 60)
    with (
        patch.object(keeper_module, "STALL_TIMEOUT", 0.2),
        patch("homeassistant.components.recorder.tasks.purge.purge_entity_data", does_nothing),
    ):
        run = await for_real(keeper)
    assert run["result"] == "stopped"
    assert "stopped deleting" in run["note"]


@pytest.mark.parametrize(
    ("action", "note"), [("pause", "paused"), ("practice_on", "practice mode was turned on")]
)
async def test_running_cleanup_can_be_stopped(action, note, keeper, history, ready) -> None:
    await history.add("sensor.noise", 60)
    await keeper.async_act("practice_off")
    with patch("homeassistant.components.recorder.tasks.purge.purge_entity_data", does_nothing):
        task = ready.async_create_task(keeper.async_run())
        async with asyncio.timeout(5):
            while not (keeper.running or "").startswith("Deleting"):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        await keeper.async_act(action)
        assert (await task)["note"] == note


async def test_late_and_survives_restart(keeper, history, ready, freezer) -> None:
    await history.add("sensor.rain", 60)
    await keep(keeper, "sensor.rain")
    assert not keeper.problems
    freezer.tick(timedelta(hours=51))
    await keeper.async_look()
    assert {p.key for p in keeper.problems} == {"late"}
    entry = keeper.entry
    assert await ready.config_entries.async_reload(entry.entry_id)
    again = entry.runtime_data
    assert again is not keeper
    assert [i.entity_id for i in again.book.longer()] == ["sensor.rain"]
    assert (await again.async_run())["result"] == "good"
    assert not again.problems


async def test_missed_night_is_caught_up(keeper, history, freezer) -> None:
    await history.add("sensor.noise", 60)
    await keeper._hourly(dt_util.utcnow())
    assert not keeper.state["runs"]
    freezer.tick(timedelta(hours=27))
    await keeper._hourly(dt_util.utcnow())
    assert len(keeper.state["runs"]) == 1


@pytest.mark.parametrize("recorder_config", [{"purge_keep_days": 30, "commit_interval": 0}])
async def test_global_setting_too_short(keeper, history) -> None:
    await history.add("sensor.rain", 25)
    assert not keeper.problems
    await keep(keeper, "sensor.rain")
    assert {p.key for p in keeper.problems} == {"global_days"}
    assert keeper.problems[0].level == "urgent"
    assert (await for_real(keeper))["result"] == "held"


async def test_taking_forever_off_waits_a_week(keeper, history, freezer) -> None:
    await history.add("sensor.rain", 100)
    await keep(keeper, "sensor.rain")
    result = await keeper.async_set_rules(30, [], confirmed=False)
    assert not result["saved"]
    assert result["shorter"][0]["name"] == "sensor.rain"
    assert [i.entity_id for i in keeper.book.longer()] == ["sensor.rain"]
    await keep(keeper)
    assert {p.key for p in keeper.problems} == {"shorter_soon"}
    await for_real(keeper)
    assert await history.count("sensor.rain") == 100
    freezer.tick(8 * DAY)
    run = await keeper.async_run()
    assert run["result"] == "good", run
    assert await history.count("sensor.rain") == 22


async def test_shorter_but_not_forever_starts_next_night(keeper, history) -> None:
    await history.add("sensor.a", 100)
    await keep(keeper, more=[{"id": "x", "name": "Long", "days": 90, "items": ["sensor.a"]}])
    await keep(keeper, more=[{"id": "x", "name": "Long", "days": 10, "items": ["sensor.a"]}])
    await for_real(keeper)
    assert await history.count("sensor.a") == 10


async def test_excluded_and_silent(keeper, history, ready, freezer) -> None:
    ready.states.async_set("sensor.rain", "unavailable")
    await keep(keeper, "sensor.rain")
    assert not keeper.problems
    freezer.tick(timedelta(hours=25))
    await keeper.async_look()
    assert {p.key for p in keeper.problems} == {"silent"}
    ready.states.async_set("sensor.rain", "3")
    with patch.object(get_instance(ready), "entity_filter", lambda _: False):
        await keeper.async_look()
        assert {p.key for p in keeper.problems} == {"not_recorded"}


async def test_stopping_home_assistant_in_the_middle(keeper, history, ready) -> None:
    """The run gives up by itself before the recorder closes the database."""
    await history.add("sensor.rain", 60)
    await history.add("sensor.noise", 60)
    await keep(keeper, "sensor.rain")
    await keeper.async_act("practice_off")
    with patch("homeassistant.components.recorder.tasks.purge.purge_entity_data", does_nothing):
        task = ready.async_create_task(keeper.async_run())
        async with asyncio.timeout(5):
            while not (keeper.running or "").startswith("Deleting"):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        await ready.async_stop(force=True)
    assert task.done()
    assert task.result()["note"] == "Home Assistant is stopping"
    assert keeper.state["last_good"] is None
    # taken up again within the hour after the restart
    assert keeper.state["last_try"] < task.result()["at"] - DAY


@pytest.mark.parametrize("cancelled", [False, True])
async def test_stopping_waits_for_a_preview(cancelled, keeper, history) -> None:
    """A query must never be going on when the recorder closes its connections."""
    await history.add("sensor.noise", 40)
    started, finished = threading.Event(), threading.Event()
    older = database._older

    def slow(*args):
        started.set()
        time.sleep(0.5)
        rows = older(*args)
        finished.set()
        return rows

    with patch.object(database, "_older", slow):
        task = asyncio.create_task(keeper.async_preview())
        while not started.is_set():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        if cancelled:
            task.cancel()
            await asyncio.sleep(0)
        assert not finished.is_set()
        await keeper.async_stop()
        assert finished.is_set()
        assert not keeper.reading
    with pytest.raises((database.Closing, asyncio.CancelledError)):
        await task
    with pytest.raises(database.Closing):
        await keeper.async_preview()
