"""Identity and time rules, without Home Assistant."""

import random

from custom_components.history_keeper.const import DAY
from custom_components.history_keeper.model import FOREVER, Book, Snapshot

NOW = 2_000_000_000.0


def entry(id_: str, name: str, unique: str | None = None, **more):
    return {
        "id": id_,
        "entity_id": name,
        "platform": more.pop("platform", "zha"),
        "unique_id": unique or id_,
        "device_id": more.pop("device_id", None),
        "original_name": more.pop("original_name", None),
        "unit": None,
        "device_class": None,
        "created": more.pop("created", 0),
        "disabled": False,
        **more,
    }


def world(*entries, devices=(), states=()):
    names = [e["entity_id"] for e in entries] + list(states)
    return Snapshot(
        list(entries),
        list(devices),
        {n: {"name": n, "available": True} for n in names},
    )


def book(snap: Snapshot, *forever: str, rules=()) -> Book:
    b = Book()
    b.set_rules(30, [{"id": "forever", "items": list(forever)}, *rules], snap, NOW)
    return b


def kept(b: Book, snap: Snapshot, *names: str) -> list[float]:
    decided = b.decide(names, snap)
    return [decided[n].days for n in names]


def test_chain_of_renames_keeps_every_name() -> None:
    b = book(world(entry("1", "sensor.a")), "sensor.a")
    for name in ("sensor.b", "sensor.c", "sensor.d"):
        b.look(world(entry("1", name)), {}, NOW)
    snap = world(entry("1", "sensor.d"))
    assert kept(b, snap, "sensor.a", "sensor.b", "sensor.c", "sensor.d") == [FOREVER] * 4


def test_two_readings_swap_names() -> None:
    b = book(world(entry("1", "sensor.a"), entry("2", "sensor.b")), "sensor.a")
    snap = world(entry("2", "sensor.a"), entry("1", "sensor.b"))
    b.look(snap, {}, NOW)
    # it can't tell whose rows are whose under sensor.a, so both stay
    assert kept(b, snap, "sensor.a", "sensor.b") == [FOREVER, FOREVER]
    assert [i.entity_id for i in b.longer()] == ["sensor.b"]


def test_new_hidden_id_same_unique_id() -> None:
    b = book(world(entry("1", "sensor.a", "serial-7")), "sensor.a")
    b.look(world(), {}, NOW)
    snap = world(entry("9", "sensor.new_name", "serial-7"))
    b.look(snap, {}, NOW + DAY)
    [item] = b.longer()
    assert (item.registry_id, item.entity_id, item.missing_since) == ("9", "sensor.new_name", None)
    assert kept(b, snap, "sensor.a", "sensor.new_name") == [FOREVER, FOREVER]


def test_other_reading_takes_the_name() -> None:
    b = book(world(entry("1", "sensor.a")), "sensor.a")
    snap = world(entry("5", "sensor.a", platform="mqtt"))
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.a") == [FOREVER]


def test_shorter_rule_does_not_carry_over_to_a_stranger() -> None:
    rule = {"id": "s", "name": "Short", "days": 3, "items": ["sensor.a"]}
    b = book(world(entry("1", "sensor.a")), rules=[rule])
    assert kept(b, world(entry("1", "sensor.a")), "sensor.a") == [3]
    snap = world(entry("5", "sensor.a", platform="mqtt"))
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.a") == [30]


def test_earlier_name_never_gets_shorter() -> None:
    rule = {"id": "s", "name": "Short", "days": 3, "items": ["sensor.a"]}
    b = book(world(entry("1", "sensor.a")), rules=[rule])
    snap = world(entry("1", "sensor.b"))
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.a", "sensor.b") == [30, 3]


def test_vanished_device_keeps_its_members_and_their_time() -> None:
    device = {"id": "d", "name": "Gauge", "identifiers": ["zha|1"]}
    rule = {"id": "g", "name": "Gauge", "days": None, "devices": ["d"]}
    b = book(world(entry("1", "sensor.a", device_id="d"), devices=[device]), rules=[rule])
    b.look(world(), {}, NOW)
    b.look(world(), {}, NOW + 300 * DAY)
    assert kept(b, world(), "sensor.a") == [FOREVER]
    # back with a new device ID and an extra reading
    again = {"id": "e", "name": "Gauge 2", "identifiers": ["zha|1"]}
    snap = world(
        entry("7", "sensor.a", "1", device_id="e"),
        entry("8", "sensor.extra", device_id="e"),
        devices=[again],
    )
    b.look(snap, {}, NOW + 301 * DAY)
    assert kept(b, snap, "sensor.a", "sensor.extra") == [FOREVER, FOREVER]


def test_short_group_is_not_matched_by_device_name_alone() -> None:
    device = {"id": "d", "name": "Plug", "identifiers": ["zha|1"]}
    rule = {"id": "g", "name": "Plugs", "days": 2, "devices": ["d"]}
    b = book(world(entry("1", "sensor.a", device_id="d"), devices=[device]), rules=[rule])
    other = {"id": "x", "name": "Plug", "identifiers": ["zha|99"]}
    snap = world(entry("2", "sensor.z", device_id="x"), devices=[other])
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.z") == [30]


def test_own_setting_beats_group_and_longest_group_wins() -> None:
    snap = world(entry("1", "sensor.a", platform="p"), entry("2", "sensor.b", platform="p"))
    b = book(
        snap,
        rules=[
            {"id": "g1", "name": "P", "days": 100, "integrations": ["p"]},
            {"id": "g2", "name": "P too", "days": 50, "integrations": ["p"]},
            {"id": "own", "name": "Own", "days": 5, "items": ["sensor.b"]},
        ],
    )
    assert kept(b, snap, "sensor.a", "sensor.b") == [100, 5]


def test_recorder_moved_history_to_an_unknown_name() -> None:
    b = book(world(states=["sensor.a"]), "sensor.a")
    b.look(world(states=["sensor.a"]), {7: "sensor.a"}, NOW)
    b.look(world(), {7: "sensor.moved"}, NOW)
    assert kept(b, world(), "sensor.moved") == [FOREVER]


def test_reading_without_unique_id_that_gets_one() -> None:
    b = book(world(states=["sensor.a"]), "sensor.a")
    b.look(world(entry("1", "sensor.a")), {}, NOW)
    snap = world(entry("1", "sensor.b"))
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.a", "sensor.b") == [FOREVER, FOREVER]


def test_storage_round_trip() -> None:
    b = book(world(entry("1", "sensor.a")), "sensor.a")
    b.with_holds(b.decide(["sensor.a"], world(entry("1", "sensor.a"))), NOW, commit=True)
    assert Book(b.as_dict()).as_dict() == b.as_dict()


def test_nothing_ever_kept_becomes_deletable_by_itself() -> None:
    """Thousands of random renames, removals and returns: once kept, always kept."""
    for seed in range(300):
        rng = random.Random(seed)
        entries = {str(i): entry(str(i), f"sensor.n{i}", f"u{i}") for i in range(6)}
        gone: dict[str, dict] = {}
        b = book(world(*entries.values()), "sensor.n0", "sensor.n1")
        # every name a kept reading (by unique ID) ever had
        names = {"sensor.n0", "sensor.n1"}
        for step in range(40):
            act = rng.choice(["rename", "remove", "return", "swap"])
            if act == "rename" and entries:
                e = rng.choice(list(entries.values()))
                free = [
                    n
                    for i in range(10)
                    if (n := f"sensor.n{i}") not in {x["entity_id"] for x in entries.values()}
                ]
                e["entity_id"] = rng.choice(free)
            elif act == "swap" and len(entries) > 1:
                x, y = rng.sample(list(entries.values()), 2)
                x["entity_id"], y["entity_id"] = y["entity_id"], x["entity_id"]
            elif act == "remove" and entries:
                key = rng.choice(list(entries))
                gone[key] = entries.pop(key)
            elif act == "return" and gone:
                e = gone.pop(rng.choice(list(gone)))
                if e["entity_id"] in {x["entity_id"] for x in entries.values()}:
                    e["entity_id"] = f"sensor.r{step}"
                if rng.random() < 0.5:
                    e["id"] = f"{e['id']}x{step}"  # forgotten by Home Assistant
                entries[e["id"]] = e
            snap = world(*[dict(e) for e in entries.values()])
            b.look(snap, {}, NOW + step * DAY)
            names |= {e["entity_id"] for e in entries.values() if e["unique_id"] in ("u0", "u1")}
            assert set(kept(b, snap, *names)) == {FOREVER}, (seed, step, act)


def test_returns_after_a_stranger_took_its_name() -> None:
    b = book(world(entry("1", "sensor.a", "mine")), "sensor.a")
    b.look(world(entry("5", "sensor.a", "stranger")), {}, NOW)
    snap = world(entry("5", "sensor.a", "stranger"), entry("9", "sensor.z", "mine"))
    b.look(snap, {}, NOW)
    assert kept(b, snap, "sensor.a", "sensor.z") == [FOREVER, FOREVER]
