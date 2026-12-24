// The Health page: what each part of knowr is doing now. It asks every few seconds and redraws only what changed.

import * as api from "./api.js";
import { link, refresh, state, toast } from "./app.js";
import { connecting, docs } from "./connect.js";
import { count, day, fill, full, h, icon, script, time } from "./dom.js";
import { info } from "./help.js";

const EVERY = 3000;
const HOUR = 3600;
const SHORTEST = 300;
const GAP = 45;
const WIDTH = 300;
const HEIGHT = 46;
const MANY = 10;
const RESTARTING = 60;
const LOW_DISK = 1024 ** 3;
const RANKS = ["bad", "wait", "", "good"];
const SVG = "http://www.w3.org/2000/svg";
const SIGNS = {
  source: ["plus", "in"], applied: ["check", "good"], waiting: ["review", "wait"], unprocessed: ["redo", ""], rejected: ["close", ""], undone: ["undo", "bad"],
  model: ["restart", ""], pause: ["pause", "wait"], resume: ["play", "good"], restart: ["restart", ""], again: ["redo", ""], problem: ["alert", "bad"], part: ["health", ""], token: ["key", ""], "sign-in": ["key", ""], setting: ["sliders", ""],
};
const RESULTS = { applied: "Applied", waiting: "Waiting", unprocessed: "Failed" };

let offset = 0;
const opened = new Set();
let revoking = null;
let switching = null;
let finding = null;
let resending = false;
const period = h("span", { class: "period" });

// Values

const seconds = (value) => {
  if (value < 60) return `${value < 10 ? Math.round(value * 10) / 10 : Math.round(value)} s`;
  const minutes = Math.floor(value / 60);
  if (minutes < 60) return `${minutes} min ${Math.floor(value % 60)} s`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ${minutes % 60} min` : count(Math.floor(hours / 24), "day");
};
const size = (bytes) => {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  while (bytes >= 1024 && index < units.length - 1) {
    bytes /= 1024;
    index++;
  }
  return `${bytes >= 10 || index === 0 ? Math.round(bytes) : bytes.toFixed(1)} ${units[index]}`;
};
const elapsed = (iso) => Math.max(0, (Date.now() + offset - new Date(iso)) / 1000);

/** A length of time that counts up while it's on the page. */
export const since = (iso, after = "") => {
  const node = h("span", { "data-since": iso, "data-after": after, title: full(iso) });
  tick(node);
  return node;
};
const tick = (node) => {
  const text = seconds(Math.floor(elapsed(node.dataset.since))) + node.dataset.after;
  if (node.textContent !== text) node.textContent = text;
};

// Pieces

/** Text with a capital first and a period last. */
const sentence = (text) => `${text.replace(/^./, (letter) => letter.toUpperCase()).replace(/[.\s]+$/, "")}.`;
const facts = (rows, look = "") => h("dl", { class: `facts-list ${look}` }, rows.filter(Boolean).map(([name, ...value]) => h("div", null, h("dt", null, name), h("dd", null, value))));
const none = (...text) => h("p", { class: "none" }, text);
const changeLink = (space, change) => h("a", { href: `#/${encodeURIComponent(space)}/change/${encodeURIComponent(change)}`, class: "path" }, change);

/** A part's status: its icon, its look, and its words. */
function judge(part, busy, next) {
  return next && part.status === "running" ? ["restart", "wait", "Switching"]
    : part.restarting && elapsed(part.seen) < RESTARTING ? ["restart", "wait", "Restarting"]
    : part.status === "lost" ? ["alert", "bad", "Not reporting"]
    : part.status === "stopped" ? (part.restarting ? ["alert", "bad", "Didn't restart"] : ["close", "", "Stopped"])
    : part.state.problem ? ["alert", "bad", "Has a problem"]
    : part.paused ? ["pause", "wait", busy ? "Pausing" : "Paused"]
    : busy ? ["health", "good", "Working"] : ["check", "good", "Ready"];
}
const sign = ([name, look, text]) => h("span", { class: `standing ${look}` }, icon(name), text);
const standing = (...about) => sign(judge(...about));
const worst = (all) => all.reduce((one, other) => (RANKS.indexOf(other[1]) < RANKS.indexOf(one[1]) ? other : one));

const LOOKS = { pause: "mark-hold", resume: "mark-go", restart: "mark-again" };

/** Pause or Resume, and Restart, for a watcher, or without Restart, for one folder of the vacuum. */
function controls(part, body, name, update, restarts = true) {
  const act = (action, sign, label, message) => h("button", {
    class: LOOKS[action],
    "data-act": `${action} ${name}`,
    "aria-label": `${label} ${name}`,
    onclick: async (event) => {
      event.currentTarget.disabled = true;
      try {
        await api.control(action, body);
        toast(message);
      } catch (error) {
        toast(error.message, { bad: true });
      }
      await update();
    },
  }, icon(sign), label);
  const running = part.status === "running" && !part.restarting;
  return h("div", { class: "controls" },
    part.paused ? act("resume", "play", "Resume", `Resumed ${name}`) : running && act("pause", "pause", "Pause", `Paused ${name}`),
    restarts && running && act("restart", "restart", "Restart", `Restarting ${name}`));
}

const watchers = (health) => health.parts.filter((part) => part.part === "process");
const replaced = (health, part) => health.processing.model !== null && part.state.name !== health.processing.model;

const OFF = ["off", "", "Off"];
const vacuums = (health) => health.parts.filter((part) => part.part === "vacuum");
const heldFolders = (part) => part.state.folders.filter((folder) => part.held.includes(folder.name));

/** The status of each component, as one icon, look, and words. */
const STATUS = {
  processing: (health) => watchers(health).length ? worst(watchers(health).map((part) => judge(part, part.state.working, replaced(health, part)))) : OFF,
  searching: (health) => FINDING[health.search.status],
  vacuum: (health) => vacuums(health).length ? worst(vacuums(health).map((part) => {
    const [status, held, all] = [judge(part, false), heldFolders(part).length, part.state.folders.length];
    return !held || status[1] !== "good" ? status : ["pause", "wait", held === all ? "Paused" : `${held} of ${all} paused`];
  })) : OFF,
  connections: (health) => health.services.some((service) => !service.running) ? ["alert", "bad", "Stopped"]
    : sessions(health).length ? worst(sessions(health).map((part) => judge(part, false)))
    : health.services.some((service) => service.name.startsWith("MCP")) ? ["check", "good", "Ready"] : OFF,
};

const TILES = { processing: "Processing", searching: "Search", vacuum: "Vacuum", connections: "MCP" };
/** The status of each component, in a tile that leads to its box on the Health page. */
export const tiles = (health) => Object.entries(TILES).map(([box, name]) => {
  const [picture, look, words] = STATUS[box](health);
  return h("a", { class: `tile ${look}`, href: link("health", box) }, icon(picture), h("div", null, h("strong", null, name), h("span", null, words)));
});
/** What's wrong, in a few words each, with the box on the Health page that says more. */
export const troubles = (health) => [
  ...Object.entries(TILES).map(([box, name]) => [STATUS[box](health), box, name]).filter(([[, look]]) => look === "bad").map(([[, , words], box, name]) => [`${name}: ${words.toLowerCase()}`, box]),
  ...(health.storage.free < LOW_DISK ? [["Low disk space"]] : []),
];
export const statuses = (health) => Object.values(STATUS).map((status) => status(health));

/** Whether processing, the vacuum, or one of its folders is paused. */
export const holding = (health) => health.parts.some((part) => part.paused || (part.part === "vacuum" && heldFolders(part).length > 0));

/** The status of processing, and its buttons. */
export function processingStatus(health, update) {
  const parts = watchers(health);
  return [sign(STATUS.processing(health)), parts.length > 0 && controls(parts.find((part) => part.status === "running") ?? parts[0], { part: "process" }, "processing", update)];
}

function vacuumStatus(health, update) {
  const parts = vacuums(health);
  return [sign(STATUS.vacuum(health)), parts.length > 0 && controls(parts.find((part) => part.status === "running") ?? parts[0], { part: "vacuum" }, "the vacuum", update)];
}

/** The model that processes, in a list to choose another from, and what a switch means before it's made. */
export function chooser(health, redraw, update, { reasons = true, beside } = {}) {
  const { model: chosen, models } = health.processing;
  if (!models.length) return [];
  const parts = watchers(health);
  const part = parts.find((item) => item.status === "running");
  const wanted = models.find((item) => item.name === switching && item.name !== chosen);
  const pick = (name) => {
    switching = name;
    redraw();
  };
  const change = async (event) => {
    event.currentTarget.disabled = true;
    try {
      await api.useModel(wanted.name);
      toast(part ? `Switching to ${wanted.name}` : `${wanted.name} is chosen`);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    switching = null;
    await update();
    redraw();
  };
  const waiting = part?.state.queue ?? 0;
  return [
    h("div", { class: "chooser" }, h("label", null, h("span", null, "Model"),
      h("select", { "data-act": "choose a model", onchange: (event) => pick(event.target.value) },
        chosen === null && h("option", { value: "", selected: !wanted, disabled: true }, "Choose a model"),
        models.map(({ name, model, problem }) => h("option", { value: name, selected: name === (wanted?.name ?? chosen), disabled: Boolean(problem) && name !== chosen },
          name === model ? name : `${name} (${model})`)))),
      beside),
    reasons && models.filter((item) => item.problem && item.name !== chosen).map((item) => h("p", { class: "why" }, `${item.name} can't be chosen yet: ${item.problem}.`)),
    wanted && h("div", { class: "switch", role: "group", "aria-label": `Switch to ${wanted.name}` },
      h("div", null,
        h("strong", null, `Switch to ${wanted.name}?`),
        h("p", null, [
          part?.state.working && `${part.state.name} finishes the change it's on first.`,
          waiting > 0 && `${count(waiting, "change")} ${waiting === 1 ? "is" : "are"} waiting to be processed.`,
          part?.paused && "Processing stays paused until you resume it.",
          wanted.leaves && "The text it processes may be sent remotely.",
          wanted.limit ? `It makes at most ${count(wanted.limit, "request")} a day.` : wanted.leaves && "It has no daily limit on requests.",
        ].filter(Boolean).join(" "))),
      h("div", { class: "controls" },
        h("button", { class: "primary", "data-act": "switch the model", onclick: change }, "Switch"),
        h("button", { onclick: () => pick(null) }, "Cancel"))),
  ];
}

const FAILURES = { length: "too long", missed: "missed", ungrounded: "not in the cited lines", reference: "wrong reference", format: "badly formed", secret: "secret", consistency: "contradictory", duplicate: "duplicate", apply: "couldn't apply" };

/** How many problems of each kind failed tries had, most first. */
const failures = (counts) => Object.entries(counts ?? {}).sort((a, b) => b[1] - a[1]).map(([kind, number]) => `${number.toLocaleString()} ${FAILURES[kind] ?? kind}`).join(", ");

function processing(health) {
  const { model: chosen, models } = health.processing;
  const parts = watchers(health);
  if (!parts.length) return none("No model is running. New sources are searchable right away, and agents can turn them into claims. To do that automatically, start a model with ", h("code", null, script("knowr-process")), ".");
  return parts.map((part) => {
    const { name, model, working, queue, checked, interval, totals, runs, limit, used, problem, given_up: failed } = part.state;
    const next = replaced(health, part);
    const done = totals.applied + totals.waiting + totals.unprocessed;
    return h("div", { class: "part-now" },
      (parts.length > 1 || !models.length) && h("header", null, h("h3", null, name), model !== name && h("code", null, model), parts.length > 1 && standing(part, working, next)),
      next && part.status === "running" && h("p", { class: "now" }, working ? `${chosen} takes over once this change is done.` : `${chosen} takes over in a few seconds.`),
      problem && h("p", { class: "problem" }, sentence(problem)),
      part.status === "running" ? h("p", { class: "now" }, working
        ? ["Working on ", changeLink(working.space, working.change), " for ", since(working.since), working.requests > 1 && `, on request ${working.requests} to the model`]
        : part.paused ? "New sources stay unprocessed until you resume it."
        : checked ? ["Nothing to do. Checked ", since(checked, " ago"), `, and checks every ${seconds(interval)}.`] : "Starting.")
        : h("p", { class: "now" }, "Last reported ", since(part.seen, " ago")),
      facts([
        ["In the queue", queue.toLocaleString()],
        ["Processed", done ? `${(done - totals.unprocessed).toLocaleString()} of ${done.toLocaleString()}` : "None yet"],
        parts.length > 1 && done > 0 && ["Average time", seconds(totals.seconds / done)],
        totals.tokens > 0 && ["Tokens written", totals.tokens.toLocaleString()],
        parts.length > 1 && totals.tokens > 0 && ["Speed", `${Math.round(totals.tokens / totals.seconds)} tokens/s`],
        failed > 0 && [["Failed every try", info("failed")], failed.toLocaleString()],
        limit && ["Requests today", `${used} of ${limit}`],
        part.status === "running" && ["Running for", since(part.started)],
      ]),
      failures(totals.failed) && facts([[["Why tries failed", info("tries")], failures(totals.failed)]], "wide"),
      runs.length > 0 && h("table", { class: "runs" },
        h("thead", null, h("tr", null, ["Change", "Result", "Tries", "Why tries failed", "Took", "Finished"].map((title) => h("th", { scope: "col" }, title)))),
        h("tbody", null, runs.slice(0, 5).map((run) => h("tr", null,
          h("td", null, changeLink(run.space, run.change)),
          h("td", null, h("span", { class: `status ${run.status === "unprocessed" ? "undone" : run.status}` }, RESULTS[run.status])),
          h("td", null, run.tries), h("td", { class: "faint" }, failures(run.failed)), h("td", null, seconds(run.seconds)), h("td", null, time(run.when)))))));
  });
}

const FINDING = {
  ready: ["check", "good", "Ready"], connecting: ["restart", "wait", "Connecting"], reading: ["health", "good", "Reading claims"], problem: ["alert", "bad", "Has a problem"], off: OFF, missing: ["close", "", "Not included"],
};

/** What's wrong with the search model, without its name, which is next to it. */
export const searchProblem = ({ model, problem }) => problem && h("p", { class: "problem" }, sentence(problem.startsWith(`${model}: `) ? problem.slice(model.length + 2) : problem));

/** Has every claim read again. It asks first when that sends them beyond this computer. */
function reindexing({ search }, redraw, update) {
  const { model, models, status, claims } = search;
  if (["off", "missing", "connecting"].includes(status)) return {};
  const used = models.find((item) => item.name === model);
  const ask = (open) => {
    resending = open;
    redraw();
  };
  const start = async (event) => {
    event.currentTarget.disabled = true;
    try {
      await api.reindex();
      toast("Reindexing every claim");
    } catch (error) {
      toast(error.message, { bad: true });
    }
    resending = false;
    await update();
    redraw();
  };
  return {
    button: h("button", { "data-act": "reindex", disabled: status === "reading" || resending, class: "mark-again", onclick: used?.leaves ? () => ask(true) : start }, icon("restart"), "Reindex"),
    question: resending && used?.leaves && h("div", { class: "switch", role: "group", "aria-label": "Reindex" },
      h("div", null, h("strong", null, "Reindex every claim?"),
        h("p", null, `All ${claims.toLocaleString()} are sent to ${used.host} again, which may cost money. Until it's done, searches match words, and the claims it has read.`)),
      h("div", { class: "controls" },
        h("button", { class: "primary", "data-act": "reindex every claim", onclick: start }, "Reindex"),
        h("button", { onclick: () => ask(false) }, "Cancel"))),
  };
}

export const searchStatus = (health) => sign(STATUS.searching(health));

/** The model that searches, in a list to choose another from, and what a switch means before it's made. */
export function searchChooser(health, redraw, update, { beside, question } = {}) {
  const { model: chosen, models, enabled } = health.search;
  const wanted = models.find((item) => item.name === finding && item.name !== chosen);
  const known = models.some((item) => item.name === chosen);
  const pick = (name) => {
    finding = name;
    redraw();
  };
  const change = async (event) => {
    event.currentTarget.disabled = true;
    event.currentTarget.textContent = "Trying it...";
    try {
      await api.useSearchModel(wanted.name);
      toast(enabled ? `Switching to ${wanted.name}` : `${wanted.name} is chosen`);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    finding = null;
    await update();
    redraw();
  };
  return [
    h("div", { class: "chooser" }, h("label", null, h("span", null, "Model"),
      h("select", { "data-act": "choose a search model", onchange: (event) => pick(event.target.value) },
        !known && h("option", { value: chosen, selected: !wanted, disabled: true }, chosen),
        models.map((item) => h("option", { value: item.name, selected: item.name === (wanted?.name ?? chosen), disabled: Boolean(item.problem) && item.name !== chosen },
          `${item.name === "built-in" ? "Built in" : item.name} (${item.model})`)))),
      beside),
    question,
    models.filter((item) => item.problem && item.name !== chosen).map((item) => h("p", { class: "why" }, `${item.name} can't be chosen yet: ${item.problem}.`)),
    wanted && h("div", { class: "switch", role: "group", "aria-label": `Switch to ${wanted.name}` },
      h("div", null,
        h("strong", null, `Switch to ${wanted.name}?`),
        h("p", null, [
          wanted.host && `Every claim, and everything searched for, is sent to ${wanted.host}.`,
          enabled && "It reads every claim first. Until it's done, searches match words, and the claims it has read.",
        ].filter(Boolean).join(" "))),
      h("div", { class: "controls" },
        h("button", { class: "primary", "data-act": "switch the search model", onclick: change }, "Switch"),
        h("button", { onclick: () => pick(null) }, "Cancel"))),
  ];
}

function searching(health) {
  const { model: chosen, models, status, problem, read, claims, cutoffs, searches, average } = health.search;
  const used = models.find((item) => item.name === chosen);
  const setting = h("a", { href: link("configuration", "search") }, "Search settings");
  if (status === "off") return h("p", { class: "now" }, "Searches match words only, and no search model is running. Turn it on in ", setting, ".");
  if (status === "missing") return h("p", { class: "now" }, "Searches match words only, because this knowr doesn't include the built-in model.");
  return h("div", { class: "part-now" },
    searchProblem(health.search),
    used && h("p", { class: "address", title: used.url }, "URL: ", h("code", null, used.url ?? "local (knowr container)")),
    (problem || status === "reading") && h("p", { class: "now" }, problem ? "Searches match words only until it answers. knowr tries it again with the next search, and every few minutes."
      : `Reading your claims: ${read.toLocaleString()} of ${claims.toLocaleString()}. Until it's done, searches match words, and the claims it has read.`),
    facts([
      [["Claims read", info("read")], `${read.toLocaleString()} of ${claims.toLocaleString()}`],
      ["Searches", searches ? searches.toLocaleString() : "None yet"],
      ["Time added", average === null ? "-" : `${Math.max(1, Math.round(average * 1000))} ms`],
      [["Search cutoff", info("cutoff")], cutoffs ? cutoffs[0].toFixed(2) : "-"],
      [["Notes cutoff", info("notes")], cutoffs ? cutoffs[1].toFixed(2) : "-"],
    ], "single"));
}

function vacuum(health, update) {
  const parts = vacuums(health);
  if (!parts.length) return none("No vacuum is reporting. Start one with ", h("code", null, script("knowr-vacuum")), " to collect your agents' memory files.");
  return parts.map((part) => {
    const { folders, checked, interval, settle, problem } = part.state;
    const sum = (key) => folders.reduce((all, folder) => all + folder[key], 0);
    const [files, settling, skipped, sent] = ["files", "settling", "skipped", "sent"].map(sum);
    const last = folders.map((folder) => folder.last_sent).filter(Boolean).sort((a, b) => b.when.localeCompare(a.when))[0];
    const several = folders.length > 1;
    const alone = !several && part.held.includes(folders[0].name);
    return h("div", { class: "part-now" },
      (parts.length > 1 || !several) && h("header", null, h("h3", null, several ? count(folders.length, "folder") : folders[0].name), parts.length > 1 && standing(part, false)),
      problem && h("p", { class: "problem" }, sentence(problem)),
      h("p", { class: "now" }, part.paused ? "New and changed files aren't sent until you resume it." : checked ? ["Checked ", since(part.status === "running" ? checked : part.seen, " ago"), `, and checks every ${seconds(interval)}.`] : "Starting."),
      facts([
        ["Files watched", files.toLocaleString()],
        settling > 0 && ["Changed, not sent yet", `${settling.toLocaleString()} (sent after ${seconds(settle)} without a change)`],
        ["Last sent", last ? [count(last.files, "file"), ", ", since(last.when, " ago")] : "Nothing yet"],
        ["Sent in all", sent.toLocaleString()],
        skipped > 0 && [["Skipped", info("unread")], count(skipped, "file")],
        part.status === "running" && ["Running for", since(part.started)],
      ]),
      (several || alone) && h("table", { class: "folders" },
        h("thead", null, h("tr", null, ["Folder", "Status", "Files", "Not sent yet", "Last sent", "Sent in all"].map((title) => h("th", { scope: "col" }, title)), h("th", { scope: "col", "aria-label": "Actions" }))),
        h("tbody", null, folders.map((folder) => folderRow(part, folder, update)))));
  });
}

/** One vacuum folder, with a pause of its own. */
function folderRow(part, folder, update) {
  const own = part.held.includes(folder.name);
  const shown = { ...part, state: folder, paused: own || part.paused, restarting: false };
  return h("tr", null,
    h("td", null, h("strong", null, folder.name)),
    h("td", null, standing(shown, false)),
    h("td", null, folder.files.toLocaleString()),
    h("td", null, folder.settling.toLocaleString()),
    h("td", null, folder.last_sent ? [count(folder.last_sent.files, "file"), ", ", since(folder.last_sent.when, " ago")] : "Nothing yet"),
    h("td", null, folder.sent.toLocaleString()),
    h("td", null, controls({ ...shown, paused: own }, { part: "vacuum", folder: folder.name }, `vacuuming ${folder.name}`, update, false)));
}

/** Rows up to a limit, and a button that shows the rest. */
function longList(name, limit, items, build, redraw) {
  const open = opened.has(name);
  return [
    build(open ? items : items.slice(0, limit)),
    items.length > limit && h("button", { class: "link", onclick: () => { opened[open ? "delete" : "add"](name); redraw(); } }, open ? "Show fewer" : `Show all ${items.length}`),
  ];
}

const sessions = (health) => health.parts.filter((part) => part.part === "mcp");

function connections(health, redraw, update) {
  const act = async (event, run, message) => {
    event.currentTarget.disabled = true;
    try {
      await run();
      toast(message);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    revoking = null;
    await update();
    redraw();
  };
  const ask = (token) => {
    revoking = token;
    redraw();
  };
  const leave = (part) => part.leaving ? h("span", { class: "faint" }, "Disconnecting")
    : h("button", { class: "mark-hold", "data-act": `disconnect ${part.id}`, onclick: (event) => act(event, () => api.disconnect(part.id), "It ends within a few seconds. Its agent can connect again.") }, icon("out"), "Disconnect");
  const revoke = ({ token }) => revoking !== token ? h("button", { class: "mark-remove", "data-act": `revoke ${token}`, onclick: () => ask(token) }, icon("close"), "Revoke")
    : [h("span", null, "Revoke it for good?"), h("button", { class: "danger", "data-act": `revoke ${token}`, "aria-label": `Revoke ${token} for good`, onclick: (event) => act(event, () => api.revoke(token), `Revoked ${token}`) }, "Revoke"), h("button", { onclick: () => ask(null) }, "Cancel")];
  const rows = [
    ...sessions(health).map((part) => [part.state.client ?? "An MCP client", "Open session", part.started, since(part.started), part.state.calls, leave(part)]),
    ...health.tokens.map((token) => [token.client ?? "An HTTP client", `Token ${token.token}`, token.last, since(token.last, " ago"), token.requests, revoke(token)]),
  ].sort((a, b) => b[2].localeCompare(a[2]));
  return [
    rows.length === 0 ? none("No agent is connected right now.") : longList("connections", MANY, rows, (shown) => h("table", null,
      h("thead", null, h("tr", null, ["Client", "Connects with", "Open for, or last used", "Calls"].map((title) => h("th", { scope: "col" }, title)), h("th", { scope: "col", "aria-label": "Actions" }))),
      h("tbody", null, shown.map(([client, how, , when, calls, action]) => h("tr", null, h("td", null, h("strong", null, client)), h("td", null, how), h("td", null, when), h("td", null, calls.toLocaleString()), h("td", null, h("div", { class: "controls" }, action)))))), redraw),
    facts([
      ...health.services.map((service) => [service.name, service.running ? "Running" : h("span", { class: "problem" }, "Stopped")]),
      health.refused.count > 0 && [["Refused requests", info("refused")], [health.refused.count.toLocaleString(), ", last ", since(health.refused.last, " ago")]],
    ]),
  ];
}

const shape = (tag, attributes) => {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
};

/** A line over the last span seconds, with the latest value next to it. Pointing at the line shows the value there. */
function plot(name, points, show, floor, span) {
  const end = Math.floor((Date.now() + offset) / 1000);
  points = points.filter(([moment]) => moment >= end - span);
  if (!points.length) return none("No recent samples.");
  const peak = Math.max(...points.map(([, value]) => value));
  const top = Math.max(peak * 1.15, floor);
  const x = (moment) => ((moment - end + span) / span) * WIDTH;
  const y = (value) => HEIGHT - 1 - (value / top) * (HEIGHT - 4);
  let line = "";
  let fillPath = "";
  let first = null;
  points.forEach(([moment, value], index) => {
    const at = `${x(moment).toFixed(1)} ${y(value).toFixed(1)}`;
    if (index === 0 || moment - points[index - 1][0] > GAP) {
      if (first !== null) fillPath += `L${x(points[index - 1][0]).toFixed(1)} ${HEIGHT}Z`;
      first = moment;
      line += `M${at}`;
      fillPath += `M${x(moment).toFixed(1)} ${HEIGHT}L${at}`;
    } else {
      line += `L${at}`;
      fillPath += `L${at}`;
    }
  });
  fillPath += `L${x(points.at(-1)[0]).toFixed(1)} ${HEIGHT}Z`;
  const svg = shape("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, preserveAspectRatio: "none", role: "img", "aria-label": `${name}: now ${show(points.at(-1)[1])}, peak ${show(peak)}` });
  const cursor = shape("path", { class: "cursor", d: "" });
  svg.append(shape("path", { class: "base", d: `M0 ${HEIGHT - 0.5}H${WIDTH}` }), shape("path", { class: "area", d: fillPath }), shape("path", { class: "line", d: line }), cursor);
  const value = h("strong", null, show(points.at(-1)[1]));
  const note = h("span", { class: "faint" }, `peak ${show(peak)}`);
  const rest = [value.textContent, note.textContent];
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const moment = end - span + ((event.clientX - box.left) / box.width) * span;
    const near = points.reduce((best, point) => (Math.abs(point[0] - moment) < Math.abs(best[0] - moment) ? point : best));
    cursor.setAttribute("d", `M${x(near[0]).toFixed(1)} 0V${HEIGHT}`);
    value.textContent = show(near[1]);
    note.textContent = `at ${time(near[0] * 1000)}`;
  });
  svg.addEventListener("pointerleave", () => {
    cursor.setAttribute("d", "");
    [value.textContent, note.textContent] = rest;
  });
  return h("div", { class: "plot" }, h("div", { class: "plot-text" }, h("span", null, name), value, note), svg);
}

function resources(health) {
  const { knowr, model } = health.resources;
  if (!knowr.length && !model) return none("Nothing to show yet. CPU and memory appear after about 20 seconds, when knowr runs in a container.");
  const now = Math.floor((Date.now() + offset) / 1000);
  const span = Math.min(HOUR, Math.max(SHORTEST, now - Math.min(...[knowr, model?.points ?? []].filter((points) => points.length).map((points) => points[0][0]))));
  fill(period, span === HOUR ? "last hour" : `last ${Math.round(span / 60)} min`);
  return [
    knowr.length > 0 && h("div", { class: "used" }, h("h3", null, "knowr"),
      plot("CPU", knowr.map(([moment, cpu]) => [moment, cpu]), (value) => `${value < 10 ? value.toFixed(1) : Math.round(value)}%`, 10, span),
      plot("Memory", knowr.map(([moment, , memory]) => [moment, memory]), size, 1, span)),
    model && h("div", { class: "used" }, h("h3", null, `${model.name}, in Ollama`), h("p", null, loading(model)),
      plot("Memory", model.points.map(([moment, memory]) => [moment, memory]), (value) => value ? size(value) : "0 GB", 1, span)),
  ];
}

/** Whether Ollama has the model loaded, and where. */
function loading({ answering, points }) {
  const [, memory, gpu] = points.at(-1);
  if (!answering) return "Ollama isn't answering.";
  if (!memory) return "Not loaded. Ollama loads it when there's something to process.";
  return gpu >= memory ? "Loaded, all on the GPU." : gpu ? `Loaded, ${Math.round((100 * gpu) / memory)}% on the GPU.` : "Loaded, on the CPU.";
}

function activity(health, redraw) {
  if (!health.events.length) return none("Nothing yet.");
  return longList("activity", MANY, health.events, (shown) => h("ol", { class: "log" }, shown.map((event) => {
    const [sign, look] = SIGNS[event.kind] ?? ["info", ""];
    return h("li", null, h("span", { class: `sign ${look}` }, icon(sign)), h("div", null, event.text, event.change && event.kind !== "rejected" && [" ", changeLink(event.space, event.change)]),
      h("time", { datetime: event.when, title: full(event.when), class: "faint" }, day(event.when) === "Today" ? time(event.when) : `${day(event.when)}, ${time(event.when)}`));
  })), redraw);
}

function metrics(health) {
  const { pages, claims, unprocessed, disputes } = state.overview;
  const { searches, storage, vacuumed } = health;
  const waiting = state.open.filter((item) => item.status === "waiting").length;
  const totals = health.parts.filter((part) => part.part === "process").map((part) => part.state.totals);
  const sum = (...keys) => totals.reduce((all, item) => keys.reduce((part, key) => part + item[key], all), 0);
  const [took, tokens, done] = [sum("seconds"), sum("tokens"), sum("applied", "waiting", "unprocessed")];
  const open = sessions(health).length;
  const recent = health.tokens.filter((token) => elapsed(token.last) < HOUR).length;
  const cell = (name, about, value, note, target) => h("div", null, h("dt", null, target ? h("a", { href: link(target) }, name) : name, about), h("dd", null, h("strong", null, value), h("span", null, note)));
  return [
    h("h3", null, "What knowr holds"),
    h("dl", null,
      cell("Pages", info("page"), pages.length.toLocaleString(), "in this space", "pages"),
      cell("Claims", info("claim"), claims.toLocaleString(), "on those pages"),
      cell("Unprocessed", info("unprocessed"), unprocessed.toLocaleString(), unprocessed === 1 ? "source" : "sources", "home"),
      cell("Waiting", info("waiting"), waiting.toLocaleString(), "for you", "review"),
      cell("Disputes", info("dispute"), disputes.toLocaleString(), "open", "disputes"),
      cell("Data", info("data"), size(storage.used), storage.free < LOW_DISK ? h("span", { class: "problem" }, `Only ${size(storage.free)} free`) : `${size(storage.free)} free`)),
    h("h3", null, "How it's doing"),
    h("dl", null,
      cell("Searches", info("searches"), searches.hour.toLocaleString(), "in the last hour"),
      cell("Search time", info("answering"), searches.average === null ? "-" : `${Math.round(searches.average * 1000)} ms`, "on average"),
      cell("Processing", info("speed"), tokens && took ? Math.round(tokens / took).toLocaleString() : "-", "tokens/s"),
      cell("Per change", info("pace"), done ? seconds(took / done) : "-", "on average"),
      cell("Vacuumed", info("vacuumed"), count(vacuumed.hour, "file"), "in the last hour"),
      cell("Connections", info("connections"), (open + recent).toLocaleString(), recent ? `${open} open, ${count(recent, "token")}` : "open now")),
  ];
}

// The page

/** What every part of knowr is doing, and how far this browser's clock is from knowr's. */
export async function read() {
  const health = await api.health();
  offset = new Date(health.now) - Date.now();
  return health;
}

/** Runs update every few seconds for as long as a page is shown, and keeps its times counting. */
export function follow(page, update, failed) {
  let shown = false;
  let asked = Date.now();
  let asking = false;
  const timer = setInterval(async () => {
    if (page.isConnected) shown = true;
    else if (shown) return clearInterval(timer);
    if (document.hidden) return;
    page.querySelectorAll("[data-since]").forEach(tick);
    if (asking || Date.now() - asked < EVERY) return;
    asking = true;
    try {
      await update();
    } catch (error) {
      if (error.status === 401) return location.reload();
      failed?.(error);
    } finally {
      asked = Date.now();
      asking = false;
    }
  }, 1000);
}

/** The page, scrolled to one of its boxes if the address names it. */
export async function healthView(wanted) {
  let [health, agents] = await Promise.all([read(), api.setups()]);
  const live = h("p", { class: "live" });
  const boxes = {
    metrics: [h("div", { class: "metrics" }), metrics, (now) => [now.storage, now.searches, now.vacuumed, now.tokens, now.parts.map((part) => [part.part, part.state.totals]), state.overview, state.open]],
    model: [h("div"), (now) => chooser(now, () => draw("model"), update), (now) => [now.processing, watchers(now).map((part) => [part.id, part.status, part.paused, part.state.name, Boolean(part.state.working), switching && part.state.queue])]],
    processing: [h("div"), processing, (now) => [now.processing, watchers(now)]],
    finder: [h("div"), (now) => searchChooser(now, () => draw("finder"), update, { question: reindexing(now, redrawSearch, update).question }), (now) => [now.search.model, now.search.models, now.search.enabled, now.search.status]],
    searching: [h("div"), searching, (now) => now.search],
    vacuum: [h("div"), (now) => vacuum(now, update), vacuums],
    connections: [h("div"), (now) => connections(now, () => draw("connections"), update), (now) => [now.parts.filter((part) => part.part === "mcp").map(({ seen, ...part }) => part), now.tokens, now.services, now.refused]],
    resources: [h("div"), resources, (now) => now.resources],
    activity: [h("div"), (now) => activity(now, () => draw("activity")), (now) => now.events],
  };
  const heads = {
    processing: [h("div", { class: "status-row" }), (now) => processingStatus(now, update), (now) => [STATUS.processing(now), now.processing.model, watchers(now).map((part) => [part.id, part.status, part.paused, part.restarting, part.state.name, Boolean(part.state.problem), Boolean(part.state.working)])]],
    searching: [h("div", { class: "status-row" }), (now) => [searchStatus(now), h("div", { class: "controls" }, reindexing(now, redrawSearch, update).button)], (now) => [now.search.model, now.search.models, now.search.status]],
    vacuum: [h("div", { class: "status-row" }), (now) => vacuumStatus(now, update), (now) => [STATUS.vacuum(now), ...vacuums(now).map((part) => [part.id, part.status, part.paused, part.held, part.restarting, Boolean(part.state.problem)])]],
    connections: [h("div", { class: "status-row" }), (now) => sign(STATUS.connections(now)), (now) => STATUS.connections(now)],
  };
  for (const [name, head] of Object.entries(heads)) boxes[`${name} status`] = head;
  const redrawSearch = () => {
    draw("finder");
    draw("searching status");
  };
  const drawn = {};
  const update = async () => {
    health = await read();
    if (health.events[0]?.when !== drawn.latest) await refresh();
    drawn.latest = health.events[0]?.when;
    draw();
  };
  const draw = (only) => {
    for (const [name, [box, build, uses]] of Object.entries(boxes)) {
      const key = JSON.stringify(uses(health));
      if (only ? only !== name : drawn[name] === key || box.querySelector("svg:hover, button:active, button.info[aria-describedby]")) continue;
      drawn[name] = key;
      const focused = box.contains(document.activeElement) && document.activeElement.dataset.act;
      fill(box, build(health));
      if (focused) (box.querySelector(`[data-act="${CSS.escape(focused)}"]`) ?? box.querySelector("[data-act]"))?.focus();
    }
    fill(live, h("span", { class: "dot" }), h("span", null, `Live. knowr ${health.version}, running for `, since(health.started)));
    live.classList.remove("stale");
  };
  const title = (name, words) => h("h2", null, words, " ", info(name), name === "resources" && period);
  const box = (name, words) => h("section", { class: "box", "data-reveal": name === wanted ? "start" : null }, heads[name] ? h("div", { class: "box-head" }, title(name, words), heads[name][0]) : title(name, words), name === "processing" && boxes.model[0], name === "searching" && boxes.finder[0], boxes[name][0], name === "connections" && h("details", { class: "connect" }, h("summary", null, icon("chevron"), "Connect an agent"), connecting(agents)),
    name === "vacuum" && docs("vacuum.md", "How the vacuum works, and what it can collect"));
  draw();
  const page = h("div", { class: "column wide health" },
    h("header", { class: "heading" }, h("div", null, h("h1", null, "Health"), live)),
    h("section", { class: "box", "aria-label": "Metrics" }, boxes.metrics[0]),
    box("processing", "Processing"), box("searching", "Search"), box("vacuum", "Vacuum"), box("connections", "Connections"), box("resources", "Resources"), box("activity", "Activity"));
  follow(page, update, (error) => {
    fill(live, h("span", { class: "dot" }), "Not updating: ", error.message);
    live.classList.add("stale");
  });
  return page;
}
