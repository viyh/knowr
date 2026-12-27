// The Activity page: the access log, newest first, filtered and searched, and what's kept of each operation.

import * as api from "./api.js";
import { link, state, titleOf } from "./app.js";
import { copier, count, date, day, facts, fill, full, h, icon, seconds, time } from "./dom.js";
import { openClaim, openPanel } from "./drawer.js";
import { info } from "./help.js";
import { heading } from "./views.js";

const PAGE = 50;
const FEW = 2;
const MANY = 20;
const TYPING = 300;

/** Every action, by type: its name, its sign and look, and what it did, in words that can depend on why it failed, what set
 * it off, or its form. */
const TYPES = {
  read: ["Reading", {
    ask: ["Questions", "search", "", "Asked", { prompt: "Got notes for a prompt", session: "Got the rules for a session", search: "Searched", page: "Read a page", map: "Read the list of pages", start: "Read the rules and what knowr covers", history: "Asked about the past" }],
    view: ["Things opened", "pages", "", "Opened", { page: "Opened a page", claim: "Opened a claim", source: "Opened a source", change: "Opened a change", disputes: "Opened the disputes", search: "Searched", log: "Opened a question and its answer" }],
  }],
  write: ["Adding", {
    tell: ["Sources told", "plus", "in", "Added a source"],
    vacuum: ["Files vacuumed", "vacuum", "in", "Sent changed files"],
    distill: ["Distilling", "sliders", "", "Distilled a change", { worksheet: "Took a change to distill" }],
  }],
  review: ["Deciding and changing", {
    approve: ["Approved", "check", "good", "Approved a change"],
    reject: ["Rejected", "close", "", "Rejected a change"],
    redo: ["Sent back", "redo", "", "Sent a change back to be distilled again"],
    undo: ["Undone", "undo", "wait", "Undid a change"],
    recheck: ["Rechecked", "review", "", "Checked waiting changes against the approval rules", { preview: "Looked at which waiting changes would apply" }],
    apply: ["Applied after waiting", "check", "good", "Applied a change after its wait"],
    settle: ["Disputes settled", "dispute", "good", "Settled a dispute"],
    archive: ["Archived", "archive", "", "Archived"],
    unarchive: ["Unarchived", "undo", "", "Unarchived"],
    erase: ["Erased", "erase", "bad", "Erased a source", { preview: "Looked at what erasing a source takes out" }],
    keywords: ["Keywords", "pencil", "", "Changed a page's keywords"],
  }],
  upkeep: ["Upkeep", {
    check: ["Related claims", "review", "", "Opened checks of related claims"],
    defrag: ["Defrag", "tiles", "", "Looked for what to defrag", { open: "Opened changes to defrag" }],
    clean: ["Cleaning up", "erase", "", "Cleaned up", { replaced: "Dropped older versions of sources", deleted: "Took in that files were deleted", withdrawn: "Removed claims whose files were deleted", uncollected: "Stopped collecting files", logs: "Deleted old logs" }],
    lint: ["Lint", "check", "", "Checked the space for problems"],
    rebuild: ["Index rebuilds", "restart", "", "Rebuilt the index"],
    reindex: ["Reindexing", "restart", "", "Had the search model read every claim again"],
  }],
  admin: ["Running knowr", {
    start: ["Started", "play", "good", "Started"],
    stop: ["Stopped", "off", "", "Stopped", { lost: "Stopped reporting" }],
    connect: ["Connected", "link", "good", "Connected"],
    disconnect: ["Disconnected", "link", "", "Disconnected", { lost: "Disconnected" }],
    "sign-in": ["Sign-ins", "key", "", "Signed in to the web UI", { link: "Made a sign-in link", token: "Used a token that isn't valid" }],
    pause: ["Paused", "pause", "wait", "Paused"],
    resume: ["Resumed", "play", "good", "Resumed"],
    restart: ["Restarted", "restart", "", "Restarted"],
    retry: ["Tried again", "redo", "", "Had a change tried again"],
    settings: ["Settings", "sliders", "", "Changed settings"],
    model: ["Models", "sliders", "", "Changed a model", { use: "Chose a model", save: "Saved a model", remove: "Removed a model" }],
    space: ["Spaces", "plus", "", "Created a space"],
    token: ["Tokens", "key", "", "Changed a token", { create: "Created a token", revoke: "Revoked a token" }],
    member: ["Members", "key", "", "Changed a member", { save: "Saved a member's rights", remove: "Removed a member's rights", revoke: "Revoked a member's tokens" }],
  }],
};
const ACTIONS = Object.assign({}, ...Object.values(TYPES).map(([, actions]) => actions));
/** The filter for everything but reading. */
export const CHANGES = Object.keys(TYPES).filter((type) => type !== "read").map((type) => ["type", type]);

/** What each filter offers, and what it asks for. The first is chosen until another is. */
const PERIODS = { "7d": ["Last 7 days", 7], "1d": ["Today", 1], "30d": ["Last 30 days", 30], "90d": ["Last 90 days", 90], "365d": ["Last year", 365], all: ["All time", null] };
const CAUSES = { used: ["Agents and people", ["call", "prompt"]], call: ["Asked directly", ["call"]], prompt: ["Prompts", ["prompt"]], session: ["Sessions", ["session"]], auto: ["knowr itself", ["auto"]], any: ["Everything", []] };
const RESULTS = { any: ["Any result", []], ok: ["Worked", ["ok"]], problems: ["Refused or failed", ["refused", "failed"]] };
const HOW = { mcp: "MCP tool", hook: "Hook", cli: "Command line", web: "Web UI", api: "API", internal: "knowr itself" };
const WHY = { call: "An agent or a person", prompt: "A prompt", session: "A session", auto: "knowr itself" };

// One record

/** What a record's operation did: its sign, its look, and its words. */
function describe({ action, mode, trigger, reason }) {
  const [, sign, look, text, forms = {}] = ACTIONS[action] ?? [action, "info", "", action];
  return [sign, look, forms[reason] ?? forms[trigger] ?? forms[mode] ?? text];
}

/** How it ended, if it didn't work. */
const ending = ({ action, outcome, reason }) => outcome !== "ok" && !ACTIONS[action]?.[4]?.[reason]
  && h("span", { class: `chip ${outcome === "failed" ? "remove" : "change"}` }, reason ? `${outcome}: ${reason.replaceAll("-", " ")}` : outcome);

const linkIn = (space, view, name, ...text) => h("a", { href: `#/${[space, view, name].map(encodeURIComponent).join("/")}` }, text);
const pageLink = (space, path) => linkIn(space, "page", path, space === state.space ? titleOf(path) : path);
const listed = (nodes) => nodes.map((node, index) => [index > 0 && (index < nodes.length - 1 ? ", " : nodes.length > 2 ? ", and " : " and "), node]);

/** What it gave or changed, in one line. */
function touched({ space, action, mode, outcome, claims, pages, sources, changes, targets }) {
  if (pages.length) {
    const more = pages.length - FEW;
    const names = [...pages.slice(0, FEW).map((path) => pageLink(space, path)), ...(more > 0 ? [count(more, "more page")] : [])];
    return [claims.length > 0 && `${count(claims.length, "claim")} on `, listed(names)];
  }
  if (claims.length) return count(claims.length, "claim");
  if (targets.length && mode !== "log") return listed([...targets.slice(0, FEW), ...(targets.length > FEW ? [`${targets.length - FEW} more`] : [])]);
  if (sources.length > 1 || (sources.length && !changes.length)) return count(sources.length, "source");
  if (changes.length === 1) return linkIn(space, "change", changes[0], h("code", null, changes[0]));
  if (changes.length) return count(changes.length, "change");
  return action === "ask" && outcome === "ok" && "Nothing found";
}

const signed = (record) => {
  const [sign, look] = describe(record);
  return h("span", { class: `sign ${record.outcome === "failed" ? "bad" : look}` }, icon(sign));
};
const opener = (record) => h("button", { class: "link", onclick: (event) => openRecord(record.id, event.currentTarget) }, describe(record)[2]);
const elsewhere = ({ space }) => space && space !== state.space && h("span", { class: "tag" }, space);

/** Records as a short list, for a box on another page. */
export const activityList = (records) => h("ol", { class: "log" }, records.map((record) => h("li", null, signed(record),
  h("div", null, opener(record), " ", h("span", { class: "touched" }, touched(record)), " ", ending(record), elsewhere(record), " ", h("span", { class: "faint" }, record.client_id ?? record.client)),
  h("time", { datetime: record.time, title: full(record.time), class: "faint" }, day(record.time) === "Today" ? time(record.time) : `${day(record.time)}, ${time(record.time)}`))));

const took = (ms) => (ms < 1000 ? `${ms} ms` : seconds(ms / 1000));

const row = (record) => {
  const open = opener(record);
  return h("tr", { onclick: (event) => { if (!event.target.closest("a, button")) open.click(); } },
    h("td", { class: "at" }, h("time", { datetime: record.time, title: full(record.time) }, time(record.time))),
    h("td", { class: "what" }, h("div", null, signed(record), h("div", null, open, " ", ending(record), elsewhere(record)))),
    h("td", { class: "touched" }, touched(record) || null),
    h("td", { class: "client" }, record.client_id ?? record.client),
    h("td", { class: "amount" }, record.duration_ms ? took(record.duration_ms) : "-"));
};

/** Everything kept of one operation. */
function openRecord(id, from) {
  return openPanel("Activity", () => api.logged(id), ({ record, text }) => {
    const { space, claims, pages, changes, sources, targets } = record;
    const here = space === state.space;
    const size = (characters) => characters > 0 && `${count(characters, "character")}, about ${count(Math.ceil(characters / 4), "token")}`;
    const part = (name, items, show) => items.length > 0 && h("section", null, h("h3", null, `${name} `, h("span", { class: "number" }, items.length)), longer(items, show));
    const back = () => openRecord(id, from);
    return [
      h("p", { class: "lead with-info" }, describe(record)[2], ending(record)),
      facts([
        ["When", full(record.time)],
        ["Client", [record.client_id ?? record.client, record.client_version].filter(Boolean).join(" ")],
        ["Through", HOW[record.interface]],
        ["Set off by", WHY[record.trigger]],
        record.person && ["Who", record.person],
        record.token && ["Token", record.token],
        space && ["Space", space],
        ["Took", took(record.duration_ms)],
        record.found !== null && ["Matches", record.found.toLocaleString(), record.close === false && ", none close"],
        size(record.input_chars) && ["Sent", size(record.input_chars)],
        size(record.output_chars) && ["Got back", size(record.output_chars)],
        record.status !== null && ["HTTP status", record.status],
      ]),
      text && [text.query && h("section", null, h("h3", null, "Question"), h("p", { class: "kept-text" }, text.query)),
        text.error && h("section", null, h("h3", null, "Error"), h("p", { class: "kept-text" }, text.error)),
        text.answer && h("section", null, h("h3", null, "Answer"), h("pre", { class: "kept-text" }, text.answer)),
        text.redacted && h("p", { class: "callout" }, "The text had something that looks like a secret, so it wasn't kept.")],
      !text && record.action === "ask" && h("section", null, h("p", { class: "faint" }, "What was asked and answered wasn't kept. The debug log keeps it while it's on, in ", h("a", { href: link("configuration", "general") }, "Configuration"), ".")),
      part("Pages", pages, (path) => pageLink(space, path)),
      part("Claims", claims, (claim) => (here ? h("button", { class: "link", onclick: () => openClaim(claim, from, back) }, h("code", null, claim)) : h("code", null, claim))),
      part("Changes", changes, (change) => linkIn(space, "change", change, h("code", null, change))),
      part("Sources", sources, (source) => h("code", { title: "The checksum at the end of the source's file name" }, source)),
      part(record.mode === "log" ? "Records" : "Names", targets, (name) => (record.mode === "log" ? h("button", { class: "link", onclick: () => openRecord(name, from) }, h("code", null, name)) : name)),
      record.session && h("section", null, h("h3", null, "Session"), h("p", { class: "with-info" }, h("code", null, record.session), copier(record.session))),
      h("section", null, h("h3", null, "Record"), h("p", { class: "with-info" }, h("code", null, record.id), copier(record.id))),
    ];
  }, { from, row: from?.closest("tr, li") });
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
    period: among("period", PERIODS), by: among("by", CAUSES), result: among("result", RESULTS), client: asked.get("client") ?? "", search: asked.get("search") ?? "",
    did: ["changes", ...Object.keys(TYPES), ...Object.keys(ACTIONS)].includes(asked.get("did")) ? asked.get("did") : "",
  };
}

/** The start of a period: midnight here, as many days back as it covers, today included. */
function start(period) {
  const days = PERIODS[period][1];
  const now = new Date();
  return days && new Date(now.getFullYear(), now.getMonth(), now.getDate() - days + 1);
}

/** What to ask the server for. */
function asks({ period, by, did, client, result, search }) {
  const since = start(period);
  return [
    ...(since ? [["since", since.toISOString()]] : []), ...CAUSES[by][1].map((trigger) => ["trigger", trigger]), ...RESULTS[result][1].map((outcome) => ["outcome", outcome]),
    ...(did === "changes" ? CHANGES : did ? [[did in TYPES ? "type" : "action", did]] : []),
    ...(client ? [["client", client]] : []), ...(search ? [["search", search]] : []),
  ];
}

export function activityView(narrowed) {
  const chosen = choices(narrowed);
  const usual = choices();
  let turn = 0;
  let next = null;
  let shown = 0;
  let starts = null;
  let wanted = [];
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
          shown = 0;
          starts = found.starts;
          table.replaceChildren(h("thead", null, h("tr", null, [["Time", "at"], ["What it did"], ["What it touched"], ["Client", "client"], ["Took", "amount"]].map(([name, look]) => h("th", { scope: "col", class: look }, name)))));
          list.removeAttribute("aria-busy");
          offer(found.clients);
        }
        add(found.records);
        left -= found.records.length;
        next = found.next;
        list.hidden = shown === 0;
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
    return h("span", null, shown ? "That's all of it." : starts ? "Nothing matches." : "Nothing is logged yet.", short);
  };
  const add = (records) => {
    for (const record of records) {
      const name = day(record.time);
      let group = table.lastElementChild;
      if (group.dataset.day !== name) {
        group = h("tbody", { "data-day": name }, h("tr", { class: "day-row" }, h("th", { scope: "rowgroup", colspan: "5" }, name)));
        table.append(group);
      }
      group.append(row(record));
    }
    shown += records.length;
  };

  /** Keeps what's chosen in the address, so Back undoes it, and typing takes one step. */
  const choose = (values, step = "pushState") => {
    Object.assign(chosen, values);
    const text = new URLSearchParams(Object.entries(chosen).filter(([name, value]) => value !== usual[name])).toString();
    history[step](null, "", text ? link("activity", text) : link("activity"));
    draw();
    more(true);
  };
  const pick = (name, label, ...options) => h("select", { "aria-label": label, onchange: (event) => choose({ [name]: event.target.value }) }, options);
  const option = (name) => ([value, words]) => h("option", { value, selected: value === chosen[name] }, Array.isArray(words) ? words[0] : words);
  const offered = (name, label, choices) => pick(name, label, Object.entries(choices).map(option(name)));
  const selects = {
    period: offered("period", "Time", PERIODS),
    by: offered("by", "Set off by", CAUSES),
    did: pick("did", "Action", [["", "Any action"], ["changes", "Anything but reading"]].map(option("did")),
      Object.entries(TYPES).map(([type, [name, actions]]) => h("optgroup", { label: name }, option("did")([type, `${name}: all`]), Object.entries(actions).map(option("did"))))),
    client: pick("client", "Client"),
    result: offered("result", "Result", RESULTS),
  };
  const offer = (clients) => {
    if (selects.client === document.activeElement && selects.client.options.length) return;
    fill(selects.client, [["", "Any client"], ...[...new Set([...clients, ...(chosen.client ? [chosen.client] : [])])].map((client) => [client, client])].map(option("client")));
  };
  offer([]);
  let timer;
  const type = () => {
    clearTimeout(timer);
    const search = field.value.trim();
    if (search !== chosen.search) choose({ search }, chosen.search && search ? "replaceState" : "pushState");
  };
  const field = h("input", { type: "search", class: "picker", placeholder: "Search the log", "aria-label": "Search the log", autocomplete: "off", spellcheck: "false", value: chosen.search, onchange: type, oninput: () => { clearTimeout(timer); timer = setTimeout(type, TYPING); } });
  const clear = h("button", { class: "link", onclick: () => { field.value = ""; choose(usual); } }, "Clear");
  /** Shows which filters are on. */
  const draw = () => {
    for (const [name, select] of Object.entries(selects)) {
      select.value = chosen[name];
      select.classList.toggle("on", chosen[name] !== usual[name]);
    }
    clear.hidden = Object.keys(usual).every((name) => chosen[name] === usual[name]);
  };
  draw();
  more(true);
  return h("div", { class: "column wide activity" },
    heading(["Activity ", info("activity")], "What agents, people, and knowr itself did.", h("button", { onclick: () => more(true) }, icon("restart"), "Refresh")),
    h("div", { class: "filter-chips search-filters", role: "group", "aria-label": "Filters" }, h("span", { class: "with-info" }, field, info("searching_log")), Object.values(selects), clear),
    list, foot);
}
