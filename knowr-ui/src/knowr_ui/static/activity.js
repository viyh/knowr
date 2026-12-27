// The Activity page: the access log, newest first, filtered and searched, and what's kept of each operation.

import * as api from "./api.js";
import { link, state, titleOf } from "./app.js";
import { copier, count, date, day, facts, fill, full, h, icon, seconds, time } from "./dom.js";
import { openClaim } from "./drawer.js";
import { info } from "./help.js";
import { heading } from "./views.js";

const PAGE = 50;
const FEW = 2;
const MANY = 20;
const TYPING = 300;
const LONG = 12;
const SHORT = 8;
const SAVED = "knowr-activity";

/** Every action, by type: its sign and look, and a description, which can depend on its reason, trigger, or mode. */
const TYPES = {
  read: {
    ask: ["search", "", "Asked", { prompt: "Got notes for a prompt", session: "Got the rules for a session", search: "Searched", page: "Read a page", map: "Read the list of pages", start: "Read the rules and what knowr covers", history: "Asked about the past" }],
    view: ["pages", "", "Opened", { page: "Opened a page", claim: "Opened a claim", source: "Opened a source", change: "Opened a change", disputes: "Opened the disputes", search: "Searched", log: "Opened a question and its answer" }],
  },
  write: {
    tell: ["plus", "in", "Added a source"],
    vacuum: ["vacuum", "in", "Sent changed files"],
    distill: ["sliders", "", "Distilled a change", { worksheet: "Took a change to distill" }],
  },
  review: {
    approve: ["check", "good", "Approved a change"],
    reject: ["close", "", "Rejected a change"],
    redo: ["redo", "", "Sent a change back to be distilled again"],
    undo: ["undo", "wait", "Undid a change"],
    recheck: ["review", "", "Checked waiting changes against the approval rules", { preview: "Looked at which waiting changes would apply" }],
    apply: ["check", "good", "Applied a change after its wait"],
    settle: ["dispute", "good", "Settled a dispute"],
    archive: ["archive", "", "Archived"],
    unarchive: ["undo", "", "Unarchived"],
    erase: ["erase", "bad", "Erased a source", { preview: "Looked at what erasing a source takes out" }],
    keywords: ["pencil", "", "Changed a page's keywords"],
  },
  upkeep: {
    check: ["review", "", "Opened checks of related claims"],
    defrag: ["tiles", "", "Looked for what to defrag", { open: "Opened changes to defrag" }],
    clean: ["erase", "", "Cleaned up", { replaced: "Dropped older versions of sources", deleted: "Took in that files were deleted", withdrawn: "Removed claims whose files were deleted", uncollected: "Stopped collecting files", logs: "Deleted old logs" }],
    lint: ["check", "", "Checked the space for problems"],
    rebuild: ["restart", "", "Rebuilt the index"],
    reindex: ["restart", "", "Had the search model read every claim again"],
  },
  admin: {
    start: ["play", "good", "Started"],
    stop: ["off", "", "Stopped", { lost: "Stopped reporting" }],
    connect: ["link", "good", "Connected"],
    disconnect: ["link", "", "Disconnected", { lost: "Disconnected" }],
    "sign-in": ["key", "", "Signed in", { setup: "Set up knowr", link: "Made a sign-in link", token: "Invalid token" }],
    "sign-out": ["out", "", "Signed out", { everywhere: "Signed out everywhere" }],
    password: ["key", "", "Changed a password"],
    pause: ["pause", "wait", "Paused"],
    resume: ["play", "good", "Resumed"],
    restart: ["restart", "", "Restarted"],
    retry: ["redo", "", "Had a change tried again"],
    settings: ["sliders", "", "Changed settings"],
    model: ["sliders", "", "Changed a model", { use: "Chose a model", save: "Saved a model", remove: "Removed a model" }],
    space: ["sliders", "", "Created a space", { rename: "Renamed a space", default: "Changed the default space" }],
    client: ["key", "", "Changed a client", { create: "Added a client", regenerate: "Regenerated a token", remove: "Removed a client" }],
    device: ["sliders", "", "Changed a device", { request: "A device asked to connect", approve: "Approved a device", refuse: "Refused a device", connect: "Connected a device", rename: "Renamed a device", remove: "Removed a device" }],
    link: ["link", "", "Changed a link", { create: "Linked to another knowr", remove: "Removed a link" }],
    user: ["key", "", "Changed a user", { create: "Added a user", remove: "Removed a user" }],
    token: ["key", "", "Changed a token", { create: "Created a token", revoke: "Revoked a token" }],
    member: ["key", "", "Changed a member", { save: "Saved a member's rights", remove: "Removed a member's rights", revoke: "Revoked a member's tokens" }],
  },
};
const ACTIONS = Object.assign({}, ...Object.values(TYPES));
/** The filter for everything but reading. */
export const CHANGES = Object.keys(TYPES).filter((type) => type !== "read").map((type) => ["type", type]);

/** What each filter offers, and what it asks for. The first is chosen until another is. */
const PERIODS = { "7d": ["Last 7 days", 7], "1d": ["Today", 1], "30d": ["Last 30 days", 30], "90d": ["Last 90 days", 90], "365d": ["Last year", 365], all: ["All time", null] };
const TRIGGERS = { used: ["call or prompt", ["call", "prompt"]], call: ["call", ["call"]], prompt: ["prompt", ["prompt"]], session: ["session", ["session"]], auto: ["auto", ["auto"]], any: ["Any trigger", []] };
const OUTCOMES = { any: ["Any outcome", []], ok: ["ok", ["ok"]], problems: ["refused or failed", ["refused", "failed"]] };

// One record

/** What a record's action looks like: its sign, its look, and its description. */
function describe({ action, mode, trigger, reason }) {
  const [sign, look, text, forms = {}] = ACTIONS[action] ?? ["info", ""];
  return [sign, look, forms[reason] ?? forms[trigger] ?? forms[mode] ?? text];
}

/** How it ended, if it didn't work. */
const ending = ({ action, outcome, reason }) => outcome !== "ok" && !ACTIONS[action]?.[3]?.[reason]
  && h("span", { class: `chip ${outcome === "failed" ? "remove" : "change"}` }, reason ? `${outcome}: ${reason}` : outcome);

/** A space's name now, by its ID, if the user can still use it. */
const named = (id) => state.spaces.find((space) => space.id === id)?.name;
/** The name that an operation's space has now, if the user can still use it. */
const spaceOf = ({ space_id: id }) => named(id);
const linkIn = (record, view, name, ...text) => (spaceOf(record) ? h("a", { href: `#/${[spaceOf(record), view, name].map(encodeURIComponent).join("/")}` }, text) : text);
const pageLink = (record, path) => linkIn(record, "page", path, spaceOf(record) === state.space ? titleOf(path) : path);
const listed = (nodes) => nodes.map((node, index) => [index > 0 && (index < nodes.length - 1 ? ", " : nodes.length > 2 ? ", and " : " and "), node]);

/** What it gave or changed, in one line. */
function touched(record) {
  const { action, mode, outcome, claims, pages, sources, changes, targets } = record;
  if (pages.length) return [claims.length > 0 && `${count(claims.length, "claim")} on `, few(pages, (path) => pageLink(record, path), "page")];
  if (claims.length) return count(claims.length, "claim");
  if (["client", "user"].includes(action) && targets.length > 1) return withId(targets[1], targets[0]);
  if (targets.length && mode !== "log") return few(targets, (name) => name);
  if (sources.length > 1 || (sources.length && !changes.length)) return count(sources.length, "source");
  if (changes.length === 1) return linkIn(record, "change", changes[0], h("code", null, changes[0]));
  if (changes.length) return count(changes.length, "change");
  return action === "ask" && outcome === "ok" && "Nothing found";
}

const signed = (record) => {
  const [sign, look] = describe(record);
  return h("span", { class: `sign ${record.outcome === "failed" ? "bad" : look}` }, icon(sign));
};
const actionOf = (record) => [h("strong", null, record.action), " ", h("span", { class: "does" }, describe(record)[2])];
/** The spaces it's about, unless that's only the one that's open. */
const elsewhere = (record) => (record.spaces.length > 1 ? h("span", { class: "tag", title: record.spaces.map((id) => named(id) ?? id).join(", ") }, few(record.spaces, (id) => named(id) ?? cut(id)))
  : record.space && spaceOf(record) !== state.space && h("span", { class: "tag" }, spaceOf(record) ?? record.space));

/** Up to a few of some items, and how many more there are. */
const few = (items, show, thing) => items.length > 0 && listed([...items.slice(0, FEW).map(show), ...(items.length > FEW ? [thing ? count(items.length - FEW, `more ${thing}`) : `${items.length - FEW} more`] : [])]);
const cut = (id) => (id.length > LONG ? `${id.slice(0, SHORT)}\u2026` : id);
/** A name, and an ID in short; hovering shows the whole ID. */
const withId = (name, id, short = id) => [name, " ", h("span", { class: "faint", title: id }, `(${cut(short)})`)];
const took = (ms) => (ms < 1000 ? `${ms} ms` : seconds(ms / 1000));
const characters = (size) => count(size, "character");
const inTokens = (size) => [characters(size), h("div", { class: "faint" }, `about ${count(Math.ceil(size / 4), "token")}`)];
const code = (text) => text && h("code", null, text);
const copied = (text) => text && h("span", { class: "with-info" }, code(text), copier(text));

/** The client's given name, or else what its program calls itself. */
const nameOf = ({ client, client_name: name }) => name ?? client;

/** The client's name, and its ID in short. An ID that starts with the program is cut to the rest. */
function clientOf(record) {
  const { client, client_id: id } = record;
  return id ? withId(nameOf(record), id, id.startsWith(`${client}@`) ? id.slice(client.length + 1) : id) : nameOf(record);
}

/** A field's name in the log as a label, without its unit: "client_id" is "Client ID", and "duration_ms" is "Duration". */
function labelOf(name) {
  const words = name.replace(/_(ms|chars)$/, "").replaceAll("_", " ").replace(/\bid$/, "ID");
  return words[0].toUpperCase() + words.slice(1);
}

/** What's kept of an operation besides what it touched, as the details group it, by each field's name in the log: what its
 * column shows, and what the details show, if that's more. */
const GROUPS = {
  Action: {
    time: [({ time: at }) => full(at)],
    action: [({ action }) => action],
    type: [({ type }) => type],
    mode: [({ mode }) => mode],
    trigger: [({ trigger }) => trigger],
    space: [(record) => spaceOf(record) ?? record.space, ({ space }) => space],
  },
  Outcome: {
    outcome: [({ outcome }) => outcome, ({ outcome }) => h("span", { class: `chip ${LOOKS[outcome]}` }, outcome)],
    reason: [({ reason }) => reason],
    status: [({ status }) => status],
    duration_ms: [({ duration_ms: ms }) => took(ms)],
    input_chars: [({ input_chars: size }) => size && characters(size), ({ input_chars: size }) => size && inTokens(size)],
    output_chars: [({ output_chars: size }) => size && characters(size), ({ output_chars: size }) => size && inTokens(size)],
    found: [({ found }) => found?.toLocaleString()],
    close: [({ close }) => close?.toString()],
  },
  Client: {
    client: [clientOf, ({ client }) => client],
    client_name: [({ client_name: name }) => name],
    client_version: [({ client_version: version }) => version],
    interface: [(record) => record.interface],
    user: [({ user }) => user],
    token: [({ token }) => token],
  },
  IDs: {
    id: [({ id }) => code(id), ({ id }) => copied(id)],
    session: [({ session }) => session && h("code", { title: session }, cut(session)), ({ session }) => copied(session)],
    client_id: [({ client_id: id }) => code(id), ({ client_id: id }) => copied(id)],
    user_id: [({ user_id: id }) => code(id), ({ user_id: id }) => copied(id)],
    space_id: [({ space_id: id }) => code(id), ({ space_id: id }) => copied(id)],
  },
};
const LOOKS = { ok: "add", refused: "change", failed: "remove" };

/** What an operation touched, by each field's name in the log: how to show one. */
const PARTS = {
  claims: (claim, record) => (spaceOf(record) === state.space ? h("button", { class: "link", onclick: (event) => openClaim(claim, event.currentTarget) }, code(claim)) : code(claim)),
  pages: (path, record) => pageLink(record, path),
  sources: (source) => h("code", { title: "The checksum at the end of the source's file name" }, source),
  changes: (change, record) => linkIn(record, "change", change, code(change)),
  spaces: (id) => named(id) ?? code(id),
  targets: (name, { mode }) => (mode === "log" ? h("a", { href: link("activity", new URLSearchParams({ period: "all", trigger: "any", search: name })) }, code(name)) : name),
};

/** The columns that can be shown or hidden: each one's label, and what it shows. The time and the action always show. */
const { time: _time, action: _action, ...optional } = Object.assign({}, ...Object.values(GROUPS));
const COLUMNS = {
  touched: ["What it touched", touched],
  ...Object.fromEntries(Object.entries(optional).map(([name, [show]]) => [name, [labelOf(name), show]])),
  ...Object.fromEntries(Object.entries(PARTS).map(([name, show]) => [name, [labelOf(name), (record) => few(record[name], (item) => show(item, record))]])),
};
const DEFAULTS = ["touched", "client", "user"];

/** Which columns this browser shows. Only what differs from the defaults is kept. */
const columns = {
  saved: () => JSON.parse(localStorage.getItem(SAVED) ?? "{}").columns ?? {},
  shown() {
    const saved = this.saved();
    return Object.keys(COLUMNS).filter((name) => saved[name] ?? DEFAULTS.includes(name));
  },
  show(name, on) {
    const { [name]: _, ...others } = this.saved();
    localStorage.setItem(SAVED, JSON.stringify({ columns: on === DEFAULTS.includes(name) ? others : { ...others, [name]: on } }));
  },
  reset: () => localStorage.removeItem(SAVED),
};

/** The details that are open, by record, so a list that's drawn again keeps them. */
const opened = new Map();

/** The + that opens a record's details, and closes them. place puts them in the list, or takes them out. */
function expander(record, place) {
  const button = h("button", { class: "quiet expander", "aria-label": `Details: ${record.action}, ${full(record.time)}`, onclick: () => {
    if (!opened.delete(record.id)) opened.set(record.id, detailsOf(record));
    update();
  } });
  const update = () => {
    const details = opened.get(record.id);
    fill(button, details ? icon("minus") : icon("plus"));
    button.setAttribute("aria-expanded", String(Boolean(details)));
    place(details);
  };
  update();
  return button;
}
const toggles = (button) => (event) => { if (!event.target.closest("a, button")) button.click(); };

/** Records as a short list, for a box on another page. */
export const activityList = (records) => h("ol", { class: "log" }, records.map((record) => {
  const place = h("div", { class: "details" });
  const button = expander(record, (details) => { fill(place, details); place.hidden = !details; });
  return h("li", null, h("div", { class: "entry-line", onclick: toggles(button) }, button, signed(record),
    h("div", null, actionOf(record), " ", h("span", { class: "touched" }, touched(record)), " ", ending(record), elsewhere(record), " ", h("span", { class: "faint" }, clientOf(record))),
    h("time", { datetime: record.time, title: full(record.time), class: "faint" }, day(record.time) === "Today" ? time(record.time) : `${day(record.time)}, ${time(record.time)}`)), place);
}));

/** A record's row, and the one under it for its details. */
function rows(record, names) {
  const place = h("td", { colspan: names.length + 3 });
  const under = h("tr", { class: "details" }, place);
  const button = expander(record, (details) => { fill(place, details); under.hidden = !details; });
  return [h("tr", { onclick: toggles(button) },
    h("td", { class: "opens" }, button),
    h("td", { class: "at" }, h("time", { datetime: record.time, title: full(record.time) }, time(record.time))),
    h("td", { class: "action" }, h("div", null, signed(record), h("div", null, actionOf(record), " ", ending(record), elsewhere(record)))),
    names.map((name) => h("td", { class: name }, COLUMNS[name][1](record)))), under];
}

/** Everything kept of one operation, in groups or as the log's JSON. */
function detailsOf(record) {
  const json = JSON.stringify(record, null, 2);
  const body = h("div");
  const views = { Details: grouped(record), JSON: h("pre", { class: "json" }, colored(json)) };
  const buttons = Object.keys(views).map((name) => h("button", { onclick: () => show(name) }, name));
  const show = (name) => {
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.textContent === name));
    fill(body, views[name]);
  };
  show("Details");
  return h("div", { class: "record" },
    h("div", { class: "record-head" }, h("div", { class: "segments", role: "group", "aria-label": "Show as" }, buttons), copier(json, "Copy JSON")), body);
}

/** A record's fields in groups. Only a question's text, or an error's, has to be asked for. */
function grouped(record) {
  const given = ([, value]) => value !== null && value !== undefined && value !== false && value !== "";
  const group = (name, fields) => fields.length > 0 && h("section", null, h("h3", null, name), facts(fields));
  const said = h("div", { class: "said-text" });
  if (record.action === "ask" || record.outcome !== "ok") showText(record, said);
  return [
    h("div", { class: "groups" },
      Object.entries(GROUPS).map(([name, fields]) => group(name, Object.entries(fields).map(([field, [show, whole = show]]) => [labelOf(field), whole(record)]).filter(given))),
      group("What it touched", Object.entries(PARTS).filter(([name]) => record[name].length > 0).map(([name, show]) => [[labelOf(name), h("span", { class: "number" }, record[name].length)], longer(record[name], (item) => show(item, record))]))),
    said];
}

/** JSON with each field's name marked. */
const colored = (json) => json.split(/^( *"\w+"):/m).map((part, index) => (index % 2 ? [h("span", { class: "field" }, part), ":"] : part));

/** Fills in what was asked and answered, or what went wrong, if the debug log has it. */
async function showText(record, place) {
  try {
    const { text } = await api.logged(record.id);
    const part = (name, words, tag = "p") => words && h("section", null, h("h3", null, name), h(tag, { class: "kept-text" }, words));
    fill(place, text ? [part("Question", text.query), part("Error", text.error), part("Answer", text.answer, "pre"), text.redacted && h("p", { class: "callout" }, "The text had something that looks like a secret, so it wasn't kept.")]
      : record.action === "ask" && h("p", { class: "faint" }, "What was asked and answered wasn't kept. The debug log keeps it while it's on, in ", h("a", { href: link("configuration", "general") }, "Configuration"), "."));
  } catch (error) {
    fill(place, h("p", { class: "problem", role: "alert" }, error.message));
  }
}

/** The first of some items in a row, and a button for the rest. */
function longer(items, show) {
  const list = h("ul", { class: "names" });
  const add = (some) => list.append(...some.map((item) => h("li", null, show(item))));
  add(items.slice(0, MANY));
  const rest = items.slice(MANY);
  const more = rest.length > 0 && h("button", { class: "link", onclick: () => { add(rest); more.remove(); } }, `Show ${rest.length} more`);
  return [list, more];
}

// The page

/** What the address chooses, with the first choice for anything it leaves out. */
function choices(narrowed) {
  const asked = new URLSearchParams(narrowed);
  const among = (name, offered) => (asked.get(name) in offered ? asked.get(name) : Object.keys(offered)[0]);
  return {
    period: among("period", PERIODS), trigger: among("trigger", TRIGGERS), outcome: among("outcome", OUTCOMES), client: asked.get("client") ?? "", space: asked.get("space") ?? "", search: asked.get("search") ?? "",
    action: ["changes", ...Object.keys(TYPES), ...Object.keys(ACTIONS)].includes(asked.get("action")) ? asked.get("action") : "",
  };
}

/** The start of a period: midnight here, as many days back as it covers, today included. */
function start(period) {
  const days = PERIODS[period][1];
  const now = new Date();
  return days && new Date(now.getFullYear(), now.getMonth(), now.getDate() - days + 1);
}

/** What to ask the server for. */
function asks({ period, trigger, action, client, space, outcome, search }) {
  const since = start(period);
  return [
    ...(since ? [["since", since.toISOString()]] : []), ...TRIGGERS[trigger][1].map((one) => ["trigger", one]), ...OUTCOMES[outcome][1].map((one) => ["outcome", one]),
    ...(action === "changes" ? CHANGES : action ? [[action in TYPES ? "type" : "action", action]] : []),
    ...(client ? [["client", client]] : []), ...(space ? [["space", space]] : []), ...(search ? [["search", search]] : []),
  ];
}

export function activityView(narrowed) {
  opened.clear();
  const chosen = choices(narrowed);
  const defaults = choices();
  let turn = 0;
  let next = null;
  let shown = [];
  let starts = null;
  let wanted = [];
  let names = [];
  const table = h("table");
  const list = h("div", { class: "box page-list activity-list", hidden: true }, table);
  const foot = h("div", { class: "list-foot", role: "status" });

  /** Adds the next page of records. What's found shows as it arrives, with how far back the search is. */
  const more = async (fresh = false) => {
    const mine = ++turn;
    let left = PAGE;
    if (fresh) {
      wanted = asks(chosen);
      next = null;
      list.setAttribute("aria-busy", "true");
    }
    try {
      do {
        const found = await api.log([...wanted, ["limit", left], ...(next ? [["after", next]] : [])]);
        if (mine !== turn) return;
        if (fresh) {
          fresh = false;
          shown = [];
          starts = found.starts;
          clearTable();
          list.removeAttribute("aria-busy");
          offer(found.clients);
        }
        add(found.records);
        left -= found.records.length;
        next = found.next;
        list.hidden = shown.length === 0;
        fill(foot, left > 0 && next ? [h("span", null, `Looking further back than ${date(next.slice(0, 24))}...`), h("button", { class: "link", onclick: stop }, "Stop")] : ended());
      } while (next && left > 0 && list.isConnected);
    } catch (error) {
      if (mine !== turn) return;
      if (error.status === 401) return location.reload();
      list.removeAttribute("aria-busy");
      fill(foot, h("span", { class: "problem" }, error.message), h("button", { class: "link", onclick: () => more(fresh) }, "Try again"));
    }
  };
  const stop = () => {
    turn++;
    fill(foot, h("button", { onclick: () => more() }, "Look further back"));
  };
  const ended = () => {
    if (next) return h("button", { onclick: () => more() }, "Show more");
    const since = start(chosen.period);
    const short = starts && (!since || new Date(`${starts}T00:00:00Z`) > since) && ` The log starts ${date(starts)}.`;
    return h("span", null, shown.length ? "That's all of it." : starts ? "Nothing matches." : "Nothing is logged yet.", short);
  };
  const clearTable = () => {
    names = columns.shown();
    table.replaceChildren(h("thead", null, h("tr", null, h("td", { class: "opens" }), [["Time", "at"], ["Action", "action"], ...names.map((name) => [COLUMNS[name][0], name])].map(([words, look]) => h("th", { scope: "col", class: look }, words)))));
  };
  const add = (records) => {
    shown.push(...records);
    addRows(records);
  };
  const addRows = (records) => {
    for (const record of records) {
      const name = day(record.time);
      let group = table.lastElementChild;
      if (group.dataset.day !== name) {
        group = h("tbody", { "data-day": name }, h("tr", { class: "day-row" }, h("th", { scope: "rowgroup", colspan: names.length + 3 }, name)));
        table.append(group);
      }
      group.append(...rows(record, names));
    }
  };

  /** The button that chooses the columns. What's listed is drawn again, without asking the server. */
  const redraw = () => {
    if (!shown.length) return;
    clearTable();
    addRows(shown);
  };
  const boxes = Object.entries(COLUMNS).map(([name, [words]]) => [name, words, h("input", { type: "checkbox", onchange: (event) => { columns.show(name, event.target.checked); redraw(); } })]);
  const check = () => { for (const [name, , box] of boxes) box.checked = columns.shown().includes(name); };
  const menu = h("div", { class: "column-menu", id: "columns", popover: "auto", role: "group", "aria-label": "Columns", ontoggle: (event) => {
    if (event.newState !== "open") return;
    const at = chooser.getBoundingClientRect();
    menu.style.top = `${at.bottom + 6}px`;
    menu.style.left = `${Math.max(12, Math.min(at.left, innerWidth - menu.offsetWidth - 12))}px`;
  } }, h("div", null, boxes.map(([, words, box]) => h("label", null, box, words))), h("button", { class: "link", onclick: () => { columns.reset(); check(); redraw(); } }, "Reset to defaults"));
  check();
  const chooser = h("button", { popovertarget: "columns" }, icon("sliders"), "Columns");

  /** Keeps what's chosen in the address, so Back undoes it, and typing takes one step. */
  const choose = (values, step = "pushState") => {
    Object.assign(chosen, values);
    const text = new URLSearchParams(Object.entries(chosen).filter(([name, value]) => value !== defaults[name])).toString();
    history[step](null, "", text ? link("activity", text) : link("activity"));
    draw();
    more(true);
  };
  const pick = (name, label, ...options) => h("select", { "aria-label": label, onchange: (event) => choose({ [name]: event.target.value }) }, options);
  const option = (name) => ([value, words]) => h("option", { value, selected: value === chosen[name] }, Array.isArray(words) ? words[0] : words);
  const offered = (name, label, choices) => pick(name, label, Object.entries(choices).map(option(name)));
  const selects = {
    period: offered("period", "Time", PERIODS),
    trigger: offered("trigger", "Trigger", TRIGGERS),
    action: pick("action", "Action", [["", "Any action"], ["changes", "All except read"]].map(option("action")),
      Object.entries(TYPES).map(([type, actions]) => h("optgroup", { label: type }, option("action")([type, `Any ${type}`]), Object.keys(actions).map((name) => option("action")([name, name]))))),
    client: pick("client", "Client"),
    ...(state.spaces.length > 1 || chosen.space ? { space: pick("space", "Space", [["", "Any space"], ...state.spaces.map(({ id, name }) => [id, name]), ...(chosen.space && !named(chosen.space) ? [[chosen.space, chosen.space]] : [])].map(option("space"))) } : {}),
    outcome: offered("outcome", "Outcome", OUTCOMES),
  };
  const offer = (clients) => {
    if (selects.client === document.activeElement && selects.client.options.length) return;
    const names = new Map(clients.map(({ id, name }) => [id, name === id || clients.filter((one) => one.name === name).length === 1 ? name : `${name} (${id})`]));
    if (chosen.client && !names.has(chosen.client)) names.set(chosen.client, chosen.client);
    fill(selects.client, [["", "Any client"], ...names].map(option("client")));
  };
  offer([]);
  let timer;
  const type = () => {
    clearTimeout(timer);
    const search = field.value.trim();
    if (search !== chosen.search) choose({ search }, chosen.search && search ? "replaceState" : "pushState");
  };
  const field = h("input", { type: "search", class: "picker", placeholder: "Search the log", "aria-label": "Search the log", autocomplete: "off", spellcheck: "false", value: chosen.search, onchange: type, oninput: () => { clearTimeout(timer); timer = setTimeout(type, TYPING); } });
  const clear = h("button", { class: "link", onclick: () => { field.value = ""; choose(defaults); } }, "Clear");
  /** Shows which filters are on. */
  const draw = () => {
    for (const [name, select] of Object.entries(selects)) {
      select.value = chosen[name];
      select.classList.toggle("on", chosen[name] !== defaults[name]);
    }
    clear.hidden = Object.keys(defaults).every((name) => chosen[name] === defaults[name]);
  };
  draw();
  more(true);
  return h("div", { class: "column wide activity" },
    heading(["Activity ", info("activity")], "What agents, people, and knowr itself did.", h("div", { class: "controls" }, chooser, menu, h("button", { onclick: () => more(true) }, icon("restart"), "Refresh"))),
    h("div", { class: "filter-chips search-filters", role: "group", "aria-label": "Filters" }, h("span", { class: "with-info" }, field, info("searching_log")), Object.values(selects), clear),
    list, foot);
}
