// The History Keeper page. Plain web component, no build step.
// All text goes in through text nodes, so names from Home Assistant can't inject HTML.

const h = (tag, props = {}, ...children) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
};

const FOREVER = "forever";
const num = (n) => Number(n || 0).toLocaleString();
const gb = (b) => `${(b / 1e9).toFixed(b < 1e10 ? 2 : 0)} GB`;
const size = (b) => (b >= 1e9 ? gb(b) : `${Math.round(b / 1e6)} MB`);
const time = (s, o = {}) =>
  s ? new Date(s * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", ...o }) : "never";
const day = (s) => time(s, { hour: undefined, minute: undefined });
const days = (d) => (d === null || d === undefined ? "forever" : d === 1 ? "1 day" : `${num(d)} days`);

const CSS = `
:host { display:block; height:100%; overflow:auto; background:var(--primary-background-color); color:var(--primary-text-color);
  font-family:var(--ha-font-family-body, Roboto, sans-serif); font-size:14px; line-height:1.45; }
* { box-sizing:border-box; }
header { position:sticky; top:0; z-index:5; display:flex; align-items:center; gap:12px; min-height:56px; padding:0 16px;
  background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
header h1 { font-size:20px; font-weight:400; margin:0; flex:1; }
main { max-width:860px; margin:0 auto; padding:16px 16px 96px; display:grid; gap:16px; }
section { background:var(--card-background-color); border-radius:var(--ha-card-border-radius,12px);
  border:1px solid var(--divider-color); padding:16px; min-width:0; }
h2 { font-size:16px; font-weight:500; margin:0 0 4px; }
p { margin:4px 0; } .dim { color:var(--secondary-text-color); } .small { font-size:12px; }
.row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.line { display:flex; align-items:center; gap:8px; padding:8px 0; border-top:1px solid var(--divider-color); }
.line:first-child { border-top:0; } .grow { flex:1; min-width:0; overflow-wrap:anywhere; }
.facts { display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; margin-top:12px; }
.facts b { display:block; font-size:18px; font-weight:500; font-variant-numeric:tabular-nums; }
.bad { border-left:4px solid var(--error-color); } .warn { border-left:4px solid var(--warning-color); }
.good { border-left:4px solid var(--success-color); }
button { font:inherit; min-height:36px; padding:0 14px; border-radius:18px; border:1px solid var(--divider-color);
  background:none; color:var(--primary-color); cursor:pointer; }
button.main { background:var(--primary-color); color:var(--text-primary-color,#fff); border-color:transparent; }
button.danger { background:var(--error-color); color:#fff; border-color:transparent; }
button:disabled { opacity:.5; cursor:default; }
button:focus-visible, input:focus-visible, select:focus-visible, summary:focus-visible { outline:2px solid var(--primary-color); outline-offset:2px; }
input, select { font:inherit; min-height:36px; padding:0 10px; border-radius:8px; border:1px solid var(--divider-color);
  background:var(--primary-background-color); color:inherit; max-width:100%; }
input[type=number] { width:90px; } input[type=checkbox] { min-height:0; width:18px; height:18px; }
.menu { border:1px solid var(--divider-color); border-radius:8px; margin-top:4px; max-height:280px; overflow:auto; }
.menu button { display:block; width:100%; border:0; border-radius:0; text-align:left; padding:8px 12px; color:inherit; height:auto; }
.menu button:hover, .menu button:focus { background:var(--secondary-background-color); }
.tag { font-size:12px; padding:1px 8px; border-radius:10px; background:var(--secondary-background-color); white-space:nowrap; }
.group { border:1px solid var(--divider-color); border-radius:8px; padding:12px; margin-top:12px; }
.scroll { overflow-x:auto; } table { border-collapse:collapse; width:100%; }
td, th { text-align:left; padding:6px 8px 6px 0; border-top:1px solid var(--divider-color); vertical-align:top; }
th { font-weight:500; border-top:0; } td.n, th.n { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
.savebar { position:sticky; bottom:12px; z-index:4; box-shadow:0 4px 16px rgba(0,0,0,.3); border-color:var(--primary-color); }
summary { cursor:pointer; padding:4px 0; }
`;

const ACTIONS = {
  kept_rows_fell: ["I've checked, go on"],
  unusual: ["Allow for one night"],
  internals: ["Run on this version anyway"],
  missing: ["That's expected"],
  paused: ["Resume", "resume"],
};

class HistoryKeeperPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.append(h("style", {}, CSS), (this._root = h("div")));
    this._search = {};
    this._open = {};
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first && this.isConnected) this._connect();
  }
  set narrow(v) { this._narrow = v; }
  set panel(v) { this._panel = v; }

  connectedCallback() { if (this._hass) this._connect(); }
  disconnectedCallback() { this._drop?.(); this._drop = null; }

  async _connect() {
    if (this._drop) return;
    this._drop = () => {};
    try {
      this._drop = await this._hass.connection.subscribeMessage(
        (d) => { this._data = d; if (!this._dirty) this._reset(); this._error = null; this._render(); },
        { type: "history_keeper/subscribe" });
    } catch (e) { this._drop = null; this._error = e.message || String(e); this._render(); }
  }

  _reset() {
    this._dirty = false; this._result = null;
    const d = this._data;
    this._draft = {
      standard: d.standard,
      rules: d.rules.map((r) => ({ id: r.id, name: r.name, days: r.days, items: [...r.items],
        devices: r.devices.map((x) => x.id), integrations: [...r.integrations] })),
    };
  }

  async _ask(message, key = message.type) {
    this._busy = key; this._error = null; this._render();
    try { return await this._hass.callWS(message); }
    catch (e) { this._error = e.message || String(e); return null; }
    finally { this._busy = null; this._render(); }
  }

  _act(action, item) { return this._ask({ type: "history_keeper/act", action, item }, action + (item || "")); }

  _edit(change) { change(this._draft); this._dirty = true; this._result = null; this._note = null; this._render(); }

  _payload() {
    return { standard: this._draft.standard, rules: this._draft.rules.map((r) => ({ ...r, id: r.id || undefined })) };
  }

  async _preview() {
    const r = await this._ask({ type: "history_keeper/preview", ...this._payload() });
    if (r) { this._result = r; this._render(); }
  }

  async _save(confirmed) {
    const r = await this._ask({ type: "history_keeper/save", ...this._payload(), confirmed });
    if (!r) return;
    if (r.saved) { this._reset(); this._note = "Saved."; setTimeout(() => { this._note = null; this._render(); }, 4000); }
    else this._result = { ...r, asking: true };
    this._render();
  }

  // -- drawing ---------------------------------------------------------------

  _render() {
    const active = this.shadowRoot.activeElement;
    const key = active?.dataset?.key;
    const at = key && active.selectionStart;
    const top = this.scrollTop;
    this._root.replaceChildren(
      h("header", {}, this._narrow ? h("ha-menu-button") : null, h("h1", {}, "History Keeper"),
        this._data ? h("span", { class: "small" }, `v${this._data.version}`) : null),
      h("main", {}, this._error ? h("section", { class: "bad", role: "alert" }, this._error) : null,
        this._data ? this._body() : this._error ? null : h("p", { class: "dim" }, "Loading…")));
    const menu = this._root.querySelector("ha-menu-button");
    if (menu) { menu.hass = this._hass; menu.narrow = this._narrow; }
    this.scrollTop = top;
    if (key) {
      const again = [...this._root.querySelectorAll("[data-key]")].find((e) => e.dataset.key === key);
      again?.focus({ preventScroll: true });
      try { if (again && at !== null) again.setSelectionRange(at, at); } catch { /* number fields */ }
    }
  }

  _body() {
    return [this._status(), this._problems(), this._suggestions(), this._keep(), this._groups(), this._rest(),
      this._bar(), this._previewBox(), this._phones(), this._biggest(), this._runs(), this._log()];
  }

  _btn(text, click, cls = "", busyKey) {
    return h("button", { class: cls, type: "button", onclick: click, disabled: Boolean(this._busy) },
      busyKey && this._busy === busyKey ? "One moment…" : text);
  }

  _status() {
    const d = this._data, last = d.runs.at(-1);
    const urgent = d.problems.some((p) => p.level === "urgent");
    const text = d.running ? `${d.running}…`
      : !d.settled ? "Home Assistant has just started. Checks begin after 10 minutes."
      : d.paused_at ? `Paused since ${day(d.paused_at)}`
      : d.problems.length ? `${d.problems.length === 1 ? "One thing needs" : `${d.problems.length} things need`} a look`
      : "Everything is fine";
    return h("section", { class: urgent ? "bad" : d.problems.length || d.paused_at ? "warn" : "good" },
      h("div", { class: "row" }, h("h2", { class: "grow" }, text),
        d.running ? this._btn("Stop", () => this._act("pause"))
          : d.paused_at ? this._btn("Resume", () => this._act("resume"), "main", "resume")
          : [this._btn("Pause", () => this._act("pause"), "", "pause"),
             this._btn(d.practice ? "Practise now" : "Run now", () => this._act("run"), "", "run")]),
      h("p", { class: "dim" }, d.practice
        ? "Practice mode: every night it counts what it would delete, and deletes nothing."
        : "Old history is deleted every night, except what you keep."),
      h("div", { class: "row" }, d.practice
        ? this._leaving ? [h("span", { class: "grow" }, this._leaving.rows
              ? `The next run would delete ${num(this._leaving.rows)} rows for good. Start deleting for real?`
              : "Nothing is old enough to delete yet. Start deleting for real?"),
            this._btn("Yes, start", async () => { this._leaving = null; await this._act("practice_off"); }, "danger"),
            this._btn("Not yet", () => { this._leaving = null; this._render(); })]
          : this._btn("Turn practice mode off", async () => {
              const r = await this._ask({ type: "history_keeper/preview", standard: d.standard, rules: this._saved() });
              if (r) { this._leaving = r; this._render(); } }, "", "history_keeper/preview")
        : this._btn("Back to practice mode", () => this._act("practice_on"), "", "practice_on")),
      h("div", { class: "facts" },
        h("div", {}, h("b", {}, d.size ? gb(d.size.used) : "?"), h("span", { class: "dim small" }, "database")),
        h("div", {}, h("b", {}, d.growth === null ? "not yet known" : `${d.growth >= 0 ? "+" : ""}${Math.round(d.growth / 1e6)} MB`), h("span", { class: "dim small" }, "a day, last week")),
        h("div", {}, h("b", {}, d.size?.disk_free ? gb(d.size.disk_free) : "?"), h("span", { class: "dim small" }, "free on the disk")),
        h("div", {}, h("b", {}, last ? time(last.at) : "never"), h("span", { class: "dim small" }, last ? `last run: ${last.result}` : "last run")),
        h("div", {}, h("b", {}, d.paused_at ? "paused" : time(d.next)), h("span", { class: "dim small" }, "next run"))));
  }

  _saved() {
    return this._data.rules.map((r) => ({ id: r.id, name: r.name, days: r.days, items: r.items,
      devices: r.devices.map((x) => x.id), integrations: r.integrations }));
  }

  _problems() {
    return this._data.problems.filter((p) => p.key !== "replaced").map((p) => {
      const [label, action = p.key] = ACTIONS[p.key] || [];
      return h("section", { class: p.level === "urgent" ? "bad" : "warn" }, h("h2", {}, p.title), h("p", {}, p.text),
        label ? h("div", { class: "row" }, this._btn(label, () => this._act(action), "", action)) : null);
    });
  }

  _suggestions() {
    const s = this._data.suggestions;
    if (!s.length) return null;
    return h("section", { class: "warn" }, h("h2", {}, "Was this replaced?"),
      h("p", { class: "dim" }, "Linking keeps the old history and treats the new reading the same way."),
      s.map((x) => h("div", { class: "line" }, h("div", { class: "grow" }, x.old, h("br"), h("span", { class: "dim" }, `now ${x.new}?`)),
        this._btn("Link", () => this._act("replaced", x.item), "main", "replaced" + x.item),
        this._btn("No", () => this._act("not_replaced", x.item), "", "not_replaced" + x.item))));
  }

  _item(id, remove) {
    const i = this._data.items[id], s = i ? null : this._hass.states[id];
    const label = i?.label || s?.attributes.friendly_name || id;
    const entity = i?.entity_id || id;
    return h("div", { class: "line" }, h("div", { class: "grow" }, label, h("div", { class: "dim small" }, entity,
        i?.earlier.length ? `, earlier ${i.earlier.join(", ")}` : "")),
      i?.missing_since ? h("span", { class: "tag" }, "gone, history kept") : i?.silent_since ? h("span", { class: "tag" }, "no value") : null,
      remove ? this._btn("Remove", remove) : null);
  }

  // search box over readings (and devices, integrations)
  _adder(key, rule, wide) {
    const q = (this._search[key] || "").trim().toLowerCase();
    const found = [];
    if (q) {
      const d = this._data, taken = new Set(rule.items.map((i) => d.items[i]?.entity_id || i));
      const hit = (...t) => q.split(/\s+/).every((w) => t.some((x) => x && x.toLowerCase().includes(w)));
      if (wide) {
        d.integrations.filter((i) => hit(i) && !rule.integrations.includes(i)).slice(0, 4).forEach((i) =>
          found.push([`Everything from ${i}`, "integration", (r) => r.integrations.push(i)]));
        d.devices.filter((x) => hit(x.name) && !rule.devices.includes(x.id)).slice(0, 8).forEach((x) =>
          found.push([x.name, "device, all its readings", (r) => r.devices.push(x.id)]));
      }
      Object.values(this._hass.states).filter((s) => !taken.has(s.entity_id) && hit(s.entity_id, s.attributes.friendly_name)).slice(0, 20)
        .forEach((s) => found.push([s.attributes.friendly_name || s.entity_id, s.entity_id, (r) => r.items.push(s.entity_id)]));
      d.removed.filter((n) => !taken.has(n) && hit(n)).slice(0, 8).forEach((n) =>
        found.push([n, "removed from Home Assistant, history still there", (r) => r.items.push(n)]));
    }
    const index = this._draft.rules.indexOf(rule);
    return h("div", {}, h("input", { type: "search", style: "width:100%", "data-key": key, value: this._search[key] || "",
        "aria-label": "Add a reading", placeholder: wide ? "Add a reading, device or integration" : "Add a reading: rain, creek, sensor.…",
        oninput: (e) => { this._search[key] = e.target.value; this._render(); } }),
      q ? h("div", { class: "menu" }, found.length ? found.map(([a, b, add]) => h("button", { type: "button", onclick: () => {
        this._search[key] = ""; this._edit((x) => add(x.rules[index])); } }, a, h("div", { class: "dim small" }, b)))
        : h("p", { class: "dim", style: "padding:0 12px" }, "Nothing found")) : null);
  }

  _keep() {
    const rule = this._draft.rules.find((r) => r.id === FOREVER);
    const holds = Object.entries(this._data.holds);
    return h("section", {}, h("h2", {}, "Keep forever"),
      h("p", { class: "dim" }, "Followed through renames and replacements. Taking one off waits 7 days before anything is deleted."),
      rule.items.length ? rule.items.map((id) => this._item(id, () => this._edit(() => { rule.items = rule.items.filter((x) => x !== id); })))
        : h("p", {}, "Nothing yet."),
      this._adder("keep", rule, false),
      holds.length ? h("p", { class: "small" }, `Waiting: ${holds.map(([n, u]) => `${n} until ${day(u)}`).join(", ")}`) : null);
  }

  _daysInput(value, set, key, forever) {
    return h("span", { class: "row" },
      forever ? h("select", { "aria-label": "How long", onchange: (e) => set(e.target.value === "f" ? null : 90) },
        h("option", { value: "d", selected: value !== null }, "days"), h("option", { value: "f", selected: value === null }, "forever")) : null,
      value === null ? null : h("input", { type: "number", min: 1, max: 36500, value, "data-key": key, "aria-label": "Days",
        onchange: (e) => { const n = Math.round(Number(e.target.value)); if (n >= 1 && n <= 36500) set(n); else this._render(); } }),
      value === null || forever ? null : "days");
  }

  _groups() {
    const d = this._data;
    return h("section", {}, h("h2", {}, "Groups with their own time"),
      h("p", { class: "dim" }, "For readings, whole devices or integrations. A reading's own setting beats a group; between groups the longer time wins."),
      this._draft.rules.map((rule, n) => rule.id === FOREVER ? null : h("div", { class: "group" },
        h("div", { class: "row" }, h("input", { class: "grow", value: rule.name || "", "aria-label": "Name of the group", "data-key": `name${n}`,
            onchange: (e) => this._edit(() => { rule.name = e.target.value.slice(0, 80) || "Group"; }) }),
          this._daysInput(rule.days, (v) => this._edit(() => { rule.days = v; }), `days${n}`, true),
          this._btn("Remove", () => this._edit((x) => { x.rules.splice(n, 1); }))),
        rule.integrations.map((i) => h("div", { class: "line" }, h("div", { class: "grow" }, `Everything from ${i}`),
          this._btn("Remove", () => this._edit(() => { rule.integrations = rule.integrations.filter((x) => x !== i); })))),
        rule.devices.map((id) => h("div", { class: "line" }, h("div", { class: "grow" },
            d.devices.find((x) => x.id === id)?.name || d.rules.flatMap((r) => r.devices).find((x) => x.id === id)?.name || id,
            h("div", { class: "dim small" }, "device")),
          this._btn("Remove", () => this._edit(() => { rule.devices = rule.devices.filter((x) => x !== id); })))),
        rule.items.map((id) => this._item(id, () => this._edit(() => { rule.items = rule.items.filter((x) => x !== id); }))),
        this._adder(`add${n}`, rule, true))),
      h("div", { class: "row", style: "margin-top:12px" }, this._btn("Add a group", () => this._edit((x) =>
        x.rules.push({ name: "New group", days: 90, items: [], devices: [], integrations: [] })))));
  }

  _rest() {
    return h("section", {}, h("div", { class: "row" }, h("h2", { class: "grow" }, "Everything else"),
        this._daysInput(this._draft.standard, (v) => this._edit((x) => { x.standard = v; }), "standard", false)),
      h("p", { class: "dim" }, "Also old events and 5-minute statistics. Hourly statistics are never deleted, so long-term graphs stay for everything."));
  }

  _bar() {
    // the note stands beside the button, so nothing moves when it goes
    if (!this._dirty) return h("div", { class: "row" }, this._btn("Preview tonight", () => this._preview(), "", "history_keeper/preview"),
      this._note ? h("span", { role: "status" }, this._note) : null);
    return h("section", { class: "savebar" }, h("div", { class: "row" }, h("span", { class: "grow" }, "Not saved yet"),
      this._btn("Discard", () => { this._reset(); this._render(); }),
      this._btn("Preview", () => this._preview(), "", "history_keeper/preview"),
      this._btn("Save", () => this._save(false), "main", "history_keeper/save")));
  }

  _previewBox() {
    const r = this._result;
    if (!r) return null;
    return h("section", { class: r.asking ? "warn" : "" },
      r.shorter.length ? [h("h2", {}, `${r.shorter.length === 1 ? "One reading" : `${num(r.shorter.length)} readings`} would be kept shorter`),
        h("div", { class: "scroll" }, h("table", {}, h("tr", {}, h("th", {}, "Reading"), h("th", {}, "Now"), h("th", {}, "Then")),
          r.shorter.slice(0, 50).map((x) => h("tr", {}, h("td", { class: "grow" }, x.name), h("td", {}, days(x.from)), h("td", {}, days(x.to)))))),
        r.shorter.length > 50 ? h("p", { class: "dim" }, `and ${num(r.shorter.length - 50)} more`) : null,
        h("p", {}, "Deleted history can't be brought back except from a backup. Readings that were kept forever wait 7 days first.")] : null,
      r.asking ? h("div", { class: "row" }, this._btn("Yes, keep them shorter", () => this._save(true), "danger", "history_keeper/save"),
        this._btn("Cancel", () => { this._result = null; this._render(); })) : null,
      h("h2", { style: "margin-top:8px" }, `The next run ${this._data.practice ? "would delete" : "deletes"} ${num(r.rows)} rows`),
      h("p", { class: "dim" }, `${num(r.kept)} ${r.kept === 1 ? "name is" : "names are"} kept forever. ${num(r.events)} of the rows are events, ${num(r.short_term)} are 5-minute statistics.`),
      r.readings.length ? h("div", { class: "scroll" }, h("table", {}, h("tr", {}, h("th", {}, "Reading"), h("th", { class: "n" }, "Rows"), h("th", { class: "n" }, "Keeps")),
        r.readings.slice(0, this._open.preview ? 1000 : 15).map((x) => h("tr", {}, h("td", {}, x.name), h("td", { class: "n" }, num(x.rows)), h("td", { class: "n" }, days(x.days)))))) : null,
      r.readings.length > 15 && !this._open.preview ? this._btn(`Show all ${num(r.readings.length)}`, () => { this._open.preview = true; this._render(); }) : null);
  }

  _phones() {
    const d = this._data, chosen = this._phonesDraft || d.phones;
    return h("section", {}, h("h2", {}, "Tell me on"),
      h("p", { class: "dim" }, "Problems always show in Repairs too. Without a phone they become a Home Assistant notification. Nothing is sent while all is well."),
      d.phone_choices.length ? d.phone_choices.map((p) => h("label", { class: "line" }, h("input", { type: "checkbox", checked: chosen.includes(p.id),
        onchange: (e) => { this._phonesDraft = e.target.checked ? [...chosen, p.id] : chosen.filter((x) => x !== p.id); this._render(); } }), p.name))
        : h("p", {}, "No phone with the Home Assistant app found."),
      h("div", { class: "row" }, this._btn("Save and send a test", async () => {
        const r = await this._ask({ type: "history_keeper/phones", phones: chosen });
        if (r) { this._phonesDraft = null; this._phoneNote = r.reached ? "Sent to the phone." : "Sent as a Home Assistant notification."; this._render(); }
      }, "", "history_keeper/phones"), this._phoneNote ? h("span", { role: "status" }, this._phoneNote) : null));
  }

  _biggest() {
    const u = this._usage, rows = (u?.entities || []).map((e) => ({ name: e.entity_id || "unknown",
      bytes: (e.states_bytes || 0) + (e.attributes_bytes || 0), states: e.states })).sort((a, b) => b.bytes - a.bytes || b.states - a.states);
    return h("section", {}, h("h2", {}, "Biggest readings"),
      u ? h("div", { class: "scroll" }, h("table", {}, h("tr", {}, h("th", {}, "Reading"), h("th", { class: "n" }, "Size"), h("th", { class: "n" }, "Rows")),
          rows.slice(0, 20).map((r) => h("tr", {}, h("td", {}, r.name), h("td", { class: "n" }, r.bytes ? size(r.bytes) : "?"), h("td", { class: "n" }, num(r.states))))))
        : h("p", { class: "dim" }, "Reads the whole database, which can take a minute or two."),
      h("div", { class: "row" }, this._btn(u ? "Measure again" : "Measure", async () => {
        const r = await this._ask({ type: "recorder/database_usage", refresh: true });
        if (r) { this._usage = r; this._render(); } }, "", "recorder/database_usage")));
  }

  _runs() {
    const runs = [...this._data.runs].reverse();
    if (!runs.length) return null;
    return h("section", {}, h("details", { open: this._open.runs, ontoggle: (e) => { this._open.runs = e.target.open; } },
      h("summary", {}, `Last ${runs.length === 1 ? "run" : `${runs.length} runs`}`),
      h("div", { class: "scroll" }, h("table", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "Result"), h("th", { class: "n" }, "Deleted")),
        runs.map((r) => h("tr", {}, h("td", {}, time(r.at)), h("td", {}, r.result, r.note ? h("div", { class: "dim small" }, r.note) : null),
          h("td", { class: "n" }, r.practice ? `practice, ${num(r.planned)}` : num(r.deleted))))))));
  }

  _log() {
    const log = [...this._data.log].reverse();
    if (!log.length) return null;
    return h("section", {}, h("details", { open: this._open.log, ontoggle: (e) => { this._open.log = e.target.open; } },
      h("summary", {}, "What changed"), log.map((l) => h("div", { class: "line" }, h("span", { class: "dim small" }, time(l.at)), h("span", { class: "grow" }, l.text)))));
  }
}

if (!customElements.get("history-keeper-panel")) customElements.define("history-keeper-panel", HistoryKeeperPanel);
