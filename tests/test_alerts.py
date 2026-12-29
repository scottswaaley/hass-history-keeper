"""Every alert is caused on purpose, and must reach the phone and Repairs."""

import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from custom_components.history_keeper import alerts, database
from custom_components.history_keeper import keeper as keeper_module
from custom_components.history_keeper.const import DAY, DOMAIN

from .conftest import for_real, keep

PATCHES = []


@pytest.fixture
async def phone(keeper, ready):
    """A phone with the app, and the two scripts."""
    entry = MockConfigEntry(domain="mobile_app")
    entry.add_to_hass(ready)
    device = dr.async_get(ready).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mobile_app", "p1")}, name="Phone"
    )
    er.async_get(ready).async_get_or_create(
        "notify", "mobile_app", "p1", device_id=device.id, config_entry=entry
    )
    keeper.state["phones"] = [device.id]
    sent = async_mock_service(ready, "script", "notify_phone")
    cleared = async_mock_service(ready, "script", "clear_phone_notification")
    return device.id, sent, cleared


def issues(hass) -> set[str]:
    return {i for d, i in ir.async_get(hass).issues if d == DOMAIN}


def panel_notes(hass) -> set[str]:
    return set(hass.data["persistent_notification"])


async def cause(key, keeper, history, hass, freezer) -> None:
    """Bring about one problem."""
    await history.add("sensor.rain", 60)
    await history.add("sensor.noise", 60)
    hass.states.async_set("sensor.rain", "1")
    await keep(keeper, "sensor.rain")
    match key:
        case "kept_rows_fell":
            await keeper.async_run()
            await history.drop("sensor.rain", 3)
            await keeper.async_run()
        case "global_days":
            get_instance(hass).keep_days = 30
        case "late":
            freezer.tick(51 * 3600)
        case "internals":
            keeper.state["allowed"] = "something else"
            patcher = patch.object(database, "TESTED_SCHEMA", 1)
            patcher.start()
            PATCHES.append(patcher)
        case "unusual":
            with patch.object(keeper_module, "UNUSUAL_FLOOR", 1):
                await for_real(keeper)
        case "missing":
            hass.states.async_remove("sensor.rain")
            await keeper.async_look()
            freezer.tick(DAY + 60)
        case "silent":
            hass.states.async_set("sensor.rain", "unavailable")
            await keeper.async_look()
            freezer.tick(DAY + 60)
        case "not_recorded":
            get_instance(hass).entity_filter = lambda _: False
        case "disk":
            keeper.state["min_free"] = 10**18
        case "growth":
            today = int(time.time() // DAY)
            total, sizes = 0, []
            for i in range(15, 0, -1):
                total += 100_000_000 if i <= 4 else 20_000_000
                sizes.append([today - i, total])
            keeper.state["sizes"] = [*sizes[:-1], [today - 1, total]]
            real = database.size
            patcher = patch.object(
                database,
                "size",
                lambda i: database.Size(0, total + 100_000_000, real(i).disk_free),
            )
            patcher.start()
            PATCHES.append(patcher)
        case "paused":
            await keeper.async_act("pause")
            freezer.tick(8 * DAY)
        case "shorter_soon":
            await keep(keeper)
        case "replaced":
            entry = MockConfigEntry(domain="zha")
            entry.add_to_hass(hass)
            registry = er.async_get(hass)

            def make(unique: str, name: str) -> None:
                registry.async_get_or_create(
                    "sensor",
                    "zha",
                    unique,
                    suggested_object_id=name,
                    original_name="Rain",
                    unit_of_measurement="mm",
                    config_entry=entry,
                )
                hass.states.async_set(f"sensor.{name}", "1")

            make("a", "gauge")
            await keep(keeper, "sensor.gauge")
            registry.async_remove("sensor.gauge")
            hass.states.async_remove("sensor.gauge")
            await keeper.async_look()
            make("b", "gauge_two")
    await keeper.async_look()


@pytest.mark.parametrize("key", sorted(alerts.TITLES))
async def test_every_alert(key, keeper, history, ready, freezer, phone) -> None:
    device, sent, _ = phone
    try:
        await cause(key, keeper, history, ready, freezer)
        problem = next(p for p in keeper.problems if p.key == key)
        assert key in issues(ready)
        calls = [c for c in sent if c.data["tag"] == f"history_keeper_{key}"]
        if problem.level == alerts.QUIET:
            assert not calls
        else:
            assert len(calls) == 1
            assert calls[0].data["devices"] == [device]
            assert calls[0].data["message"] == problem.text
        assert ready.states.get("binary_sensor.history_keeper_problem").state == "on"
        # looking again an hour later does not send it again
        await keeper.async_look()
        assert len([c for c in sent if c.data["tag"] == f"history_keeper_{key}"]) == len(calls)
    finally:
        for patcher in PATCHES:
            patcher.stop()
        PATCHES.clear()


async def test_over_means_gone_everywhere(keeper, history, ready, freezer, phone) -> None:
    _, _, cleared = phone
    await cause("silent", keeper, history, ready, freezer)
    assert "silent" in issues(ready)
    ready.states.async_set("sensor.rain", "2")
    await keeper.async_look()
    assert not issues(ready)
    assert [c.data["tag"] for c in cleared] == ["history_keeper_silent"]
    assert ready.states.get("binary_sensor.history_keeper_problem").state == "off"


async def test_urgent_repeats_daily(keeper, history, ready, freezer, phone) -> None:
    _, sent, _ = phone
    await cause("global_days", keeper, history, ready, freezer)
    freezer.tick(timedelta(hours=25))
    await keeper.async_look()
    assert len([c for c in sent if c.data["tag"] == "history_keeper_global_days"]) == 2


@pytest.mark.parametrize("how", ["no phone", "phone gone", "script fails", "no script"])
async def test_falls_back_to_notification(how, keeper, history, ready, freezer, phone) -> None:
    device, _, _ = phone
    match how:
        case "no phone":
            keeper.state["phones"] = []
        case "phone gone":
            dr.async_get(ready).async_remove_device(device)
        case "script fails":
            async_mock_service(
                ready, "script", "notify_phone", raise_exception=RuntimeError("no signal")
            )
        case "no script":
            ready.services.async_remove("script", "notify_phone")
    await cause("silent", keeper, history, ready, freezer)
    assert "history_keeper_silent" in panel_notes(ready)


@pytest.mark.parametrize("key", sorted(alerts.FIXABLE))
async def test_repairs_button(key, keeper, history, ready, freezer) -> None:
    try:
        await cause(key, keeper, history, ready, freezer)
        manager = repairs_flow_manager(ready)
        flow = await manager.async_init(DOMAIN, data={"issue_id": key})
        assert flow["step_id"] == "confirm"
        assert flow["description_placeholders"]["text"]
        done = await manager.async_configure(flow["flow_id"], {})
        assert done["type"] == "create_entry"
        assert key not in issues(ready)
    finally:
        for patcher in PATCHES:
            patcher.stop()
        PATCHES.clear()


def test_texts_match() -> None:
    import json
    from pathlib import Path

    folder = Path(alerts.__file__).parent
    strings = json.loads((folder / "strings.json").read_text())
    assert strings == json.loads((folder / "translations/en.json").read_text())
    assert set(strings["issues"]) == set(alerts.TITLES)
    for key, title in alerts.TITLES.items():
        assert strings["issues"][key]["title"] == title
        assert ("fix_flow" in strings["issues"][key]) == (key in alerts.FIXABLE)
