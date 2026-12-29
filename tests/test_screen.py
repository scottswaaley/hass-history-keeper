"""Setup, entities, actions and what the page talks to."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_capture_events

from custom_components.history_keeper.const import DOMAIN

from .conftest import keep


async def test_add_from_the_screen(ready) -> None:
    flow = await ready.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert flow["type"] == "form"
    done = await ready.config_entries.flow.async_configure(flow["flow_id"], {})
    await ready.async_block_till_done()
    assert done["type"] == "create_entry"
    assert "history-keeper" in ready.data["frontend_panels"]
    assert ready.data["frontend_panels"]["history-keeper"].require_admin
    again = await ready.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert again["reason"] == "single_instance_allowed"
    [entry] = ready.config_entries.async_entries(DOMAIN)
    assert await ready.config_entries.async_remove(entry.entry_id)
    assert "history-keeper" not in ready.data["frontend_panels"]


async def test_entities_and_actions(keeper, history, ready) -> None:
    await history.add("sensor.noise", 60)
    names = {
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(ready), keeper.entry.entry_id)
    }
    assert names == {
        "binary_sensor.history_keeper_problem",
        "button.history_keeper_preview",
        "sensor.history_keeper_last_good_run",
        "sensor.history_keeper_rows_deleted_last_night",
        "sensor.history_keeper_database_size",
        "sensor.history_keeper_growth_per_day",
        "switch.history_keeper_practice_mode",
    }
    events = async_capture_events(ready, "history_keeper_run")
    assert ready.states.get("switch.history_keeper_practice_mode").state == "on"
    result = await ready.services.async_call(
        DOMAIN, "preview", {}, blocking=True, return_response=True
    )
    assert result["rows"] == 30
    await ready.services.async_call(
        "button", "press", {"entity_id": "button.history_keeper_preview"}, blocking=True
    )
    assert "history_keeper_preview" in ready.data["persistent_notification"]
    await ready.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.history_keeper_practice_mode"}, blocking=True
    )
    await ready.services.async_call(DOMAIN, "run_now", {}, blocking=True)
    await ready.async_block_till_done()
    assert events[0].data["deleted"] == 30
    assert ready.states.get("sensor.history_keeper_rows_deleted_last_night").state == "30"
    assert ready.states.get("sensor.history_keeper_last_good_run").state != "unknown"
    assert float(ready.states.get("sensor.history_keeper_database_size").state) > 0
    await ready.services.async_call(DOMAIN, "pause", {}, blocking=True)
    assert (await keeper.async_run())["result"] == "held"
    await ready.services.async_call(DOMAIN, "resume", {}, blocking=True)
    assert (await keeper.async_run())["result"] == "good"


async def test_page_connection(keeper, history, ready, hass_ws_client) -> None:
    await history.add("sensor.rain", 60)
    await history.add("sensor.old_one", 60)
    ready.states.async_set("sensor.rain", "1", {"friendly_name": "Rain"})
    await keep(keeper, "sensor.rain")
    client = await hass_ws_client(ready)
    await client.send_json_auto_id({"type": "history_keeper/subscribe"})
    assert (await client.receive_json())["success"]
    data = (await client.receive_json())["event"]
    [forever] = data["rules"]
    assert data["items"][forever["items"][0]]["label"] == "Rain"
    assert "sensor.old_one" in data["removed"]

    async def ask(message):
        await client.send_json_auto_id(message)
        while (answer := await client.receive_json())["type"] != "result":
            pass
        return answer

    draft = {"standard": 30, "rules": [{**forever, "items": []}]}
    for extra in ("members",):
        draft["rules"][0].pop(extra)
    draft["rules"][0]["devices"] = []
    preview = await ask({"type": "history_keeper/preview", **draft})
    assert preview["result"]["shorter"][0]["name"] == "sensor.rain"
    # the draft changed nothing
    assert len(keeper.book.longer()) == 1
    saved = await ask({"type": "history_keeper/save", **draft})
    assert saved["result"]["saved"] is False
    assert len(keeper.book.longer()) == 1
    saved = await ask({"type": "history_keeper/save", **draft, "confirmed": True})
    assert saved["result"]["saved"] is True
    assert not keeper.book.longer()
    phones = await ask({"type": "history_keeper/phones", "phones": []})
    assert phones["result"] == {"reached": False}
    assert (await ask({"type": "history_keeper/act", "action": "run"}))["success"]
    await ready.async_block_till_done(wait_background_tasks=True)
    assert keeper.state["runs"][-1]["result"] == "good"
    assert not (await ask({"type": "history_keeper/act", "action": "nonsense"}))["success"]


async def test_page_is_for_admins(keeper, ready, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(ready, hass_read_only_access_token)
    for kind in ("subscribe", "act", "save", "preview", "phones"):
        await client.send_json_auto_id(
            {"type": f"history_keeper/{kind}", "action": "run", "standard": 1, "rules": []}
            if kind in ("act",)
            else {"type": f"history_keeper/{kind}"}
        )
        answer = await client.receive_json()
        assert not answer["success"]
