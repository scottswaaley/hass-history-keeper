"""Which reading is which, and how long its history stays.

Pure logic, no database access. The rule behind everything here: a reading is
followed by Home Assistant's hidden registry ID, then by the unique ID of its
integration, then by its name. Every name it ever had stays protected. When it
is not clear whose history something is, the longer time wins.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from .const import DAY, DEFAULT_STANDARD_DAYS, FOREVER_NEEDS, HOLD_DAYS

FOREVER = math.inf
KEEP_RULE = "forever"  # id of the built-in "Keep forever" list


def to_days(value: int | None) -> float:
    """Stored days (None: forever) as a number that compares."""
    return FOREVER if value is None else float(value)


def from_days(value: float) -> int | None:
    """The other way round, for JSON."""
    return None if value == FOREVER else int(value)


@dataclass
class Item:
    """One reading, followed through renames and replacements."""

    id: str
    entity_id: str
    names: list[str]
    registry_id: str | None = None
    platform: str | None = None
    unique_id: str | None = None
    device_id: str | None = None
    device_name: str | None = None
    label: str | None = None
    original_name: str | None = None
    unit: str | None = None
    device_class: str | None = None
    metadata_ids: list[int] = field(default_factory=list)
    missing_since: float | None = None
    # there, but without a value (battery empty, out of range)
    silent_since: float | None = None
    dismissed: list[str] = field(default_factory=list)
    # it was already gone when the user added it, so its absence is no news
    known_gone: bool = False
    # who it was before something else took its name: (registry ID, platform, unique ID)
    former: list[list[str | None]] = field(default_factory=list)

    @property
    def domain(self) -> str:
        """Domain of the entity ID."""
        return self.entity_id.split(".", 1)[0]

    def called(self, entity_id: str) -> None:
        """Take a new name and keep the old ones."""
        self.entity_id = entity_id
        if entity_id not in self.names:
            self.names.append(entity_id)


@dataclass
class Rule:
    """A number of days for some readings, devices or whole integrations."""

    id: str
    name: str
    days: int | None
    items: list[str] = field(default_factory=list)
    devices: list[dict[str, Any]] = field(default_factory=list)
    integrations: list[str] = field(default_factory=list)
    # readings a device or integration brought in; they stay when it disappears
    members: dict[str, int] = field(default_factory=dict)


@dataclass
class Snapshot:
    """What Home Assistant knows right now; a plain copy, so tests can build one."""

    # registry entries: dicts with id, entity_id, platform, unique_id, device_id, ...
    entries: list[dict[str, Any]] = field(default_factory=list)
    # devices: dicts with id, name, identifiers (list of strings)
    devices: list[dict[str, Any]] = field(default_factory=list)
    # entity_id -> {"name", "unit", "device_class", "available"} for everything with a state
    states: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Index what is looked up by."""
        self.by_id = {e["id"]: e for e in self.entries}
        self.by_name = {e["entity_id"]: e for e in self.entries}
        self.by_unique = {
            (e["entity_id"].split(".", 1)[0], e["platform"], e["unique_id"]): e
            for e in self.entries
        }
        self.device_by_id = {d["id"]: d for d in self.devices}

    def owned(self, entity_id: str) -> bool:
        """Whether something uses this name now."""
        return entity_id in self.by_name or entity_id in self.states


@dataclass
class Decision:
    """How long one name in the database is kept, and why."""

    days: float
    why: str = "standard"
    held_until: float | None = None


class Book:
    """The user's settings plus everything remembered about the readings."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        """Load from storage; an empty book keeps 30 days and practises."""
        data = data or {}
        self.standard: int = data.get("standard", DEFAULT_STANDARD_DAYS)
        self.items = {i["id"]: Item(**i) for i in data.get("items", [])}
        self.rules = {r["id"]: Rule(**r) for r in data.get("rules", [])}
        if KEEP_RULE not in self.rules:
            self.rules = {KEEP_RULE: Rule(KEEP_RULE, "Keep forever", None), **self.rules}
        # name -> days in force after the last look, only where not the standard
        self.memory: dict[str, int | None] = data.get("memory", {})
        self.holds: dict[str, dict[str, Any]] = data.get("holds", {})

    def as_dict(self) -> dict[str, Any]:
        """For storage."""
        return {
            "standard": self.standard,
            "items": [asdict(i) for i in self.items.values()],
            "rules": [asdict(r) for r in self.rules.values()],
            "memory": self.memory,
            "holds": self.holds,
        }

    # -- readings ----------------------------------------------------------

    def item_for(self, entity_id: str, snap: Snapshot) -> Item:
        """The record of a reading, made if there is none."""
        entry = snap.by_name.get(entity_id)
        for item in self.items.values():
            if entry and item.registry_id == entry["id"]:
                return item
            if item.entity_id == entity_id and not (entry and item.registry_id):
                return item
        item = Item(uuid4().hex, entity_id, [entity_id])
        self.items[item.id] = item
        self._describe(item, entry, snap)
        item.known_gone = not snap.owned(entity_id)
        return item

    @staticmethod
    def _describe(item: Item, entry: dict[str, Any] | None, snap: Snapshot) -> None:
        """Note what helps to recognise this reading later."""
        if entry:
            item.called(entry["entity_id"])
            item.registry_id = entry["id"]
            item.platform = entry["platform"]
            item.unique_id = entry["unique_id"]
            item.original_name = entry.get("original_name") or item.original_name
            item.unit = entry.get("unit") or item.unit
            item.device_class = entry.get("device_class") or item.device_class
            item.device_id = entry.get("device_id")
            if device := snap.device_by_id.get(item.device_id or ""):
                item.device_name = device["name"]
        if state := snap.states.get(item.entity_id):
            item.label = state.get("name") or item.label
            item.unit = state.get("unit") or item.unit
            item.device_class = state.get("device_class") or item.device_class

    def _follow(self, item: Item, snap: Snapshot, now: float) -> str | None:
        """Find the reading again; a note when something about it changed."""
        before = item.entity_id
        entry = snap.by_id.get(item.registry_id or "")
        note = None
        if entry is None and item.unique_id is not None:
            # removed and added again after Home Assistant forgot its hidden ID
            entry = snap.by_unique.get((item.domain, item.platform, item.unique_id))
            note = "came back" if entry else None
        if entry is None and (same_name := snap.by_name.get(item.entity_id)):
            # something else took its place under the same name: same history
            entry = same_name
            if item.registry_id:
                note = "was replaced under the same name"
                item.former.append([item.registry_id, item.platform, item.unique_id])
                for rule in self.rules.values():
                    # keeping longer carries over, keeping shorter needs a new yes
                    if item.id in rule.items and to_days(rule.days) < self.standard:
                        rule.items.remove(item.id)
                        note = f"{note}, so it is no longer in {rule.name}"
        if entry is None and item.entity_id in snap.states:
            self._describe(item, None, snap)
            item.missing_since, item.known_gone = None, False
            return None
        if entry is None:
            if item.missing_since is None:
                item.missing_since = now
                return None if item.known_gone else "is gone from Home Assistant, its history stays"
            return None
        self._describe(item, entry, snap)
        was_missing, item.missing_since = item.missing_since is not None, None
        item.known_gone = False
        if item.entity_id != before:
            return f"was renamed from {before}"
        return note or ("is back" if was_missing else None)

    def look(self, snap: Snapshot, meta: dict[int, str], now: float) -> list[tuple[Item, str]]:
        """Bring every record up to date with Home Assistant and the database."""
        notes = [
            (item, note) for item in self.items.values() if (note := self._follow(item, snap, now))
        ]
        notes.extend(self._welcome_back(snap))
        self._merge_twins()
        for item in self.items.values():
            state = snap.states.get(item.entity_id)
            entry = snap.by_name.get(item.entity_id) or {}
            there = item.missing_since is None and not entry.get("disabled")
            if there and not (state and state.get("available", True)):
                item.silent_since = item.silent_since or now
            else:
                item.silent_since = None
        for rule in self.rules.values():
            self._gather(rule, snap, now)
        tracked = {name for i in self.items.values() for name in i.names}
        for item in self.items.values():
            for metadata_id in item.metadata_ids:
                # the recorder moved the history to a name we never saw
                name = meta.get(metadata_id)
                if name and name not in tracked and not snap.owned(name):
                    item.names.append(name)
                    tracked.add(name)
        by_name: dict[str, list[int]] = {}
        for metadata_id, name in meta.items():
            by_name.setdefault(name, []).append(metadata_id)
        for item in self.items.values():
            item.metadata_ids = [m for name in item.names for m in by_name.get(name, ())]
        return notes

    def _welcome_back(self, snap: Snapshot) -> list[tuple[Item, str]]:
        """A reading whose name went to something else returns under another name."""
        notes = []
        for item in list(self.items.values()):
            for former in list(item.former):
                registry_id, platform, unique_id = former
                entry = snap.by_id.get(registry_id or "") or snap.by_unique.get(
                    (item.domain, platform, unique_id)
                )
                if not entry:
                    continue
                item.former.remove(former)
                if entry["id"] == item.registry_id:
                    continue
                back = self.item_for(entry["entity_id"], snap)
                for rule in self.rules.values():
                    if item.id in rule.items and back.id not in rule.items:
                        rule.items.append(back.id)
                    elif item.id in rule.members:
                        rule.members.setdefault(back.id, rule.members[item.id])
                notes.append((back, "is back, and kept like before"))
        return notes

    def _merge_twins(self) -> None:
        """Two records that turn out to be one reading become one."""
        seen: dict[str, Item] = {}
        for item in list(self.items.values()):
            if not item.registry_id or item.missing_since is not None:
                continue
            if first := seen.get(item.registry_id):
                self.join(item.id, first.id)
            else:
                seen[item.registry_id] = item

    def join(self, old_id: str, new_id: str) -> None:
        """The old record's names and rules go to the new one."""
        old, new = self.items.pop(old_id), self.items[new_id]
        new.names = list(dict.fromkeys([*new.names, *old.names]))
        new.former.extend(old.former)
        new.metadata_ids = list(dict.fromkeys([*new.metadata_ids, *old.metadata_ids]))
        for rule in self.rules.values():
            rule.items = list(dict.fromkeys(new_id if i == old_id else i for i in rule.items))
            if old_id in rule.members:
                rule.members[new_id] = rule.members.pop(old_id)

    def _gather(self, rule: Rule, snap: Snapshot, now: float) -> None:
        """Readings of the rule's devices and integrations, also ones added later."""
        if not rule.devices and not rule.integrations:
            rule.members = {}
            return
        wanted: set[str] = set()
        for device in rule.devices:
            found = snap.device_by_id.get(device["id"])
            if found is None:
                known = set(device.get("identifiers") or [])
                matches = [d for d in snap.devices if known & set(d["identifiers"])]
                if not matches and to_days(rule.days) >= self.standard:
                    matches = [d for d in snap.devices if d["name"] == device["name"]]
                # by name only when there is exactly one, a guess is no match
                found = matches[0] if len(matches) == 1 else None
            if found:
                device.update(
                    id=found["id"], name=found["name"], identifiers=list(found["identifiers"])
                )
                wanted.add(found["id"])
        here: set[str] = set()
        for entry in snap.entries:
            if entry.get("device_id") in wanted or entry["platform"] in rule.integrations:
                item = self.item_for(entry["entity_id"], snap)
                rule.members[item.id] = int(now)
                here.add(item.id)
        for item_id in list(rule.members):
            item = self.items.get(item_id)
            if item is None or (item_id not in here and item.missing_since is None):
                # it is there, but belongs to something else now
                del rule.members[item_id]

    def suggestions(self, snap: Snapshot) -> list[dict[str, Any]]:
        """New readings that look like the successor of a missing one."""
        used: set[str] = set()
        found = []
        for item in self.items.values():
            if item.missing_since is None or not self.rules_of(item.id):
                continue
            best: tuple[int, dict[str, Any]] | None = None
            for entry in snap.entries:
                if (
                    entry["entity_id"].split(".", 1)[0] != item.domain
                    or entry["id"] in used
                    or entry["id"] in item.dismissed
                    or (entry.get("created") or 0) < item.missing_since - DAY
                ):
                    continue
                device = snap.device_by_id.get(entry.get("device_id") or "") or {}
                score = (
                    3 * bool(item.device_name and device.get("name") == item.device_name)
                    + 3
                    * bool(item.original_name and entry.get("original_name") == item.original_name)
                    + bool(item.unit and entry.get("unit") == item.unit)
                    + bool(item.device_class and entry.get("device_class") == item.device_class)
                    + bool(entry["platform"] == item.platform)
                )
                if score >= 5 and (best is None or score > best[0]):
                    best = (score, entry)
            if best:
                used.add(best[1]["id"])
                found.append(
                    {
                        "item": item.id,
                        "old": item.entity_id,
                        "new": best[1]["entity_id"],
                        "registry_id": best[1]["id"],
                    }
                )
        return found

    # -- how long ----------------------------------------------------------

    def rules_of(self, item_id: str) -> list[tuple[int, Rule]]:
        """Rules for a reading with how directly they name it (higher: more)."""
        found = []
        for rule in self.rules.values():
            if item_id in rule.items:
                found.append((3, rule))
            elif item_id in rule.members:
                item = self.items.get(item_id)
                direct = item and any(d["id"] == item.device_id for d in rule.devices)
                found.append((2 if direct else 1, rule))
        return found

    def longer(self) -> list[Item]:
        """Readings the user wants kept longer than the rest."""
        return [
            item
            for item in self.items.values()
            if any(to_days(rule.days) > self.standard for _, rule in self.rules_of(item.id))
        ]

    def decide(self, names: Iterable[str], snap: Snapshot) -> dict[str, Decision]:
        """Days for every name in the database, without the holds."""
        by_name: dict[str, list[Item]] = {}
        for item in self.items.values():
            for name in item.names:
                by_name.setdefault(name, []).append(item)
        result = {}
        for name in names:
            decision = Decision(float(self.standard))
            older: list[tuple[Rule, Item]] = []
            current: list[tuple[int, float, Rule]] = []
            for item in by_name.get(name, ()):
                is_now = item.entity_id == name and (
                    item.missing_since is None or not snap.owned(name)
                )
                for weight, rule in self.rules_of(item.id):
                    if is_now:
                        current.append((weight, to_days(rule.days), rule))
                    else:
                        older.append((rule, item))
            if current:
                _, days, rule = max(current, key=lambda c: (c[0], c[1]))
                decision = Decision(days, rule.name)
            for rule, item in older:
                # an earlier name of a reading can only make it longer
                if to_days(rule.days) > decision.days:
                    decision = Decision(
                        to_days(rule.days), f"{rule.name}, earlier name of {item.entity_id}"
                    )
            result[name] = decision
        return result

    def with_holds(
        self, decisions: dict[str, Decision], now: float, *, commit: bool
    ) -> dict[str, Decision]:
        """Whatever is suddenly kept shorter stays as it was for a week."""
        result = dict(decisions)
        memory: dict[str, int | None] = {}
        holds: dict[str, dict[str, Any]] = {}
        for name, decision in decisions.items():
            before = to_days(self.memory[name]) if name in self.memory else None
            if before is not None and before > decision.days:
                hold = self.holds.get(name) or {"until": now + HOLD_DAYS * DAY}
                if now < hold["until"]:
                    result[name] = Decision(before, decision.why, hold["until"])
                    holds[name] = hold
                    memory[name] = from_days(before)
                    continue
            if decision.days != self.standard:
                memory[name] = from_days(decision.days)
        if commit:
            self.memory, self.holds = memory, holds
        return result

    def confirm(self, decisions: dict[str, Decision]) -> None:
        """The user saw these shorter times and said yes. Forever still waits a week."""
        for name, decision in decisions.items():
            if name in self.memory and self.memory[name] is not None:
                self.memory[name] = from_days(decision.days)
                self.holds.pop(name, None)

    def needed_days(self) -> int:
        """The smallest global number of days Home Assistant itself has to run with."""
        days = [to_days(self.standard), *(to_days(d) for d in self.memory.values())]
        days += [
            to_days(r.days) for r in self.rules.values() if r.items or r.devices or r.integrations
        ]
        longest = max(days)
        return FOREVER_NEEDS if longest == FOREVER else int(longest)

    def set_rules(
        self, standard: int, rules: list[dict[str, Any]], snap: Snapshot, now: float
    ) -> None:
        """Take the user's draft: readings come as entity IDs or known records."""
        new: dict[str, Rule] = {}
        for draft in (
            [{"id": KEEP_RULE}, *rules]
            if not any(r.get("id") == KEEP_RULE for r in rules)
            else rules
        ):
            rule_id = draft.get("id") or uuid4().hex
            old = self.rules.get(rule_id)
            forever = rule_id == KEEP_RULE
            devices = []
            for device_id in draft.get("devices", []):
                earlier = old.devices if old else []
                known = next((d for d in earlier if d["id"] == device_id), None)
                if device := snap.device_by_id.get(device_id):
                    known = {
                        "id": device_id,
                        "name": device["name"],
                        "identifiers": list(device["identifiers"]),
                    }
                if known:
                    devices.append(known)
            new[rule_id] = Rule(
                rule_id,
                "Keep forever" if forever else (draft.get("name") or "Group"),
                None if forever else draft.get("days"),
                list(
                    dict.fromkeys(
                        i if i in self.items else self.item_for(i, snap).id
                        for i in draft.get("items", [])
                    )
                ),
                devices,
                list(draft.get("integrations", [])),
                dict(old.members) if old else {},
            )
        self.standard, self.rules = standard, new
        for rule in self.rules.values():
            self._gather(rule, snap, now)
