// The Health page: what each part of knowr is doing now. It asks every few seconds and redraws only what changed.

import { CHANGES, activityList } from "./activity.js";
import * as api from "./api.js";
import { link, press, refresh, state } from "./app.js";
import { connecting, copyable, guide } from "./connect.js";
import { box, count, facts, fill, full, h, hostCommand, icon, seconds } from "./dom.js";
import { TERMS, info } from "./help.js";

const EVERY = 3000;
const CLOSE = 2000;
const HOUR = 3600;
const SHORTEST = 300;
const GAP = 45;
const WIDTH = 300;
const HEIGHT = 46;
const MANY = 10;
const RANKS = ["bad", "wait", "", "good"];
const SVG = "http://www.w3.org/2000/svg";

let offset = 0;
const opened = new Set();
let doing = null;
let made = null;
let switching = null;
let picking = new Set();
let finding = null;
let resending = false;
const period = h("span", { class: "period" });

// Values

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
  const { since, after, step, more } = node.dataset;
  const spent = since ? Math.floor(elapsed(since)) : 0;
  const text = step ? seconds(Math.max(0, step - spent) + Number(more)) : seconds(spent) + after;
  if (node.textContent !== text) node.textContent = text;
};

/** For a section's header: how long some changes will take at the average of the last ones, counting down; null when that isn't known. */
function remaining(health, changes) {
  const part = watchers(health).find((item) => item.status === "running");
  const runs = part?.state.runs ?? [];
  if (!changes || !runs.length || part.paused) return null;
  const step = Math.ceil(runs.reduce((all, run) => all + run.seconds, 0) / runs.length);
  const { working } = part.state;
  const node = h("span", { "data-step": step, "data-more": step * (changes - 1), "data-since": working ? working.since : null });
  tick(node);
  return h("span", { class: "remaining" }, "Remaining: ", node, " ", info("remaining"));
}
/** What the time remaining comes from. */
const pace = (health) => watchers(health).map(({ status, paused, state: { queue, working, runs } }) => [status, paused, queue, working?.since, runs?.[0]?.when]);

// Pieces

/** Text with a capital first and a period last. */
const sentence = (text) => `${text.replace(/^./, (letter) => letter.toUpperCase()).replace(/[.\s]+$/, "")}.`;
const none = (...text) => h("p", { class: "none" }, text);
/** A change by its name, or by its ID when it has none, with a link to it. */
const changeLink = ({ space, change, name }) => h("a", { href: `#/${encodeURIComponent(space)}/change/${encodeURIComponent(change)}`, class: name ? "" : "path", title: name || null }, name?.replace(/\.$/, "") || change);

/** A part's status: its icon, its look, and its words. */
function judge(part, busy, next) {
  return next && part.status === "running" ? ["restart", "wait", "Switching"]
    : part.restarting && !part.overdue ? ["restart", "wait", "Restarting"]
    : part.status === "lost" && part.away ? ["close", "", "Away"]
    : part.status === "lost" ? ["alert", "bad", "Not reporting"]
    : part.status === "stopped" ? (part.restarting ? ["alert", "bad", "Didn't restart"] : ["close", "", "Stopped"])
    : part.state.problem ? ["alert", "bad", "Has a problem"]
    : part.paused ? ["pause", "wait", busy ? "Pausing" : "Paused"]
    : busy ? ["health", "good", "Working"] : ["check", "good", "Ready"];
}
const sign = ([name, look, text]) => h("span", { class: `standing ${look}` }, icon(name), text);
const standing = (...about) => sign(judge(...about));
const worst = (all) => all.reduce((one, other) => (RANKS.indexOf(other[1]) < RANKS.indexOf(one[1]) ? other : one));

/** The page of the documentation about each component, and what it covers. */
export const GUIDES = { distilling: ["distill.md", "How distill works"], defrag: ["defrag.md", "How defrag works"], searching: ["search.md", "How searching by meaning works, and adding a model"], vacuum: ["vacuum.md", "How the vacuum works, and what it can collect"] };
const LOOKS = { pause: "mark-hold", resume: "mark-go", restart: "mark-again" };

/** Pause or Resume, and Restart, for a watcher, or without Restart, for one folder of the vacuum. Only an administrator has them. */
function controls(part, body, name, update, restarts = true) {
  if (!state.user.admin) return null;
  const act = (action, sign, label, message) => h("button", {
    class: LOOKS[action],
    "data-act": `${action} ${name}`,
    "aria-label": `${label} ${name}`,
    onclick: async (event) => {
      await press(event.currentTarget, () => api.control(action, body), message);
      await update();
    },
  }, icon(sign), label);
  const running = part.status === "running" && !part.restarting;
  return h("div", { class: "controls" },
    part.paused ? act("resume", "play", "Resume", `Resumed ${name}`) : running && act("pause", "pause", "Pause", `Paused ${name}`),
    restarts && running && act("restart", "restart", "Restart", `Restarting ${name}`));
}

const watchers = (health) => health.parts.filter((part) => part.part === "distill");
const replaced = (health, part) => health.distilling.model !== null && part.state.name !== health.distilling.model;

const OFF = ["off", "", "Off"];
const vacuums = (health) => health.parts.filter((part) => part.part === "vacuum");
/** What a vacuum is called when there's more than one: its client's name. */
export const whose = (part) => part.client_name ?? "Without a client";
/** The vacuums that say how vacuuming goes: not one that's away or stopped, if another is running. */
const present = (parts) => parts.some((part) => part.status === "running") ? parts.filter((part) => part.status === "running" || (part.status === "lost" && !part.away)) : parts;
const heldFolders = (part) => part.state.folders.filter((folder) => part.held.includes(folder.name));

/** The status of each component, as one icon, look, and words. */
const STATUS = {
  distilling: (health) => watchers(health).length ? worst(watchers(health).map((part) => judge(part, part.state.working, replaced(health, part)))) : OFF,
  searching: (health) => FINDING[health.search.status],
  vacuum: (health) => {
    if (!vacuums(health).length) return OFF;
    const all = present(vacuums(health)).map((part) => {
      const [status, held, all] = [judge(part, false), heldFolders(part).length, part.state.folders.length];
      return !held || status[1] !== "good" ? status : ["pause", "wait", held === all ? "Paused" : `${held} of ${all} paused`];
    });
    const [status, paused] = [worst(all), all.filter(([, , words]) => words === "Paused").length];
    return status[2] === "Paused" && paused < all.length ? ["pause", "wait", `${paused} of ${all.length} paused`] : status;
  },
  connections: (health) => health.services.some((service) => !service.running) ? ["alert", "bad", "Stopped"]
    : sessions(health).length ? worst(sessions(health).map((part) => judge(part, false)))
    : health.services.some((service) => service.name.startsWith("MCP")) ? ["check", "good", "Ready"] : OFF,
};

const TILES = { vacuum: "Vacuum", distilling: "Distill", searching: "Search", connections: "MCP" };
/** The status of each component, in a tile that leads to its box on the Health page. */
export const tiles = (health) => Object.entries(TILES).map(([box, name]) => {
  const [picture, look, words] = STATUS[box](health);
  return h("a", { class: `tile ${look}`, href: link("health", box) }, icon(picture), h("div", null, h("strong", null, name), h("span", null, words)));
});
/** What's wrong, in a few words each, with the box on the Health page that says more. */
export const troubles = (health) => [
  ...Object.entries(TILES).map(([box, name]) => [STATUS[box](health), box, name]).filter(([[, look]]) => look === "bad").map(([[, , words], box, name]) => [`${name}: ${words.toLowerCase()}`, box]),
  ...(health.storage.low ? [["Low disk space"]] : []),
];
export const statuses = (health) => Object.values(STATUS).map((status) => status(health));

/** Whether distilling, the vacuum, or one of its folders is paused. */
export const holding = (health) => health.parts.some((part) => part.paused || (part.part === "vacuum" && heldFolders(part).length > 0));

/** The status of distilling, and its buttons. */
export function distillStatus(health, update) {
  const parts = watchers(health);
  const part = parts.find((item) => item.status === "running");
  return [sign(STATUS.distilling(health)), part && remaining(health, part.state.queue + (part.state.working ? 1 : 0)), parts.length > 0 && controls(parts.find((part) => part.status === "running") ?? parts[0], { part: "distill" }, "distilling", update)];
}

function vacuumStatus(health, update) {
  const parts = vacuums(health);
  return [sign(STATUS.vacuum(health)), parts.length === 1 && controls(parts[0], { part: "vacuum" }, "the vacuum", update)];
}

/** A question before something is done: what it is, what it means, and its two buttons. */
const question = (title, about, act, yes, run, cancel) => h("div", { class: "switch", role: "group", "aria-label": title },
  h("div", null, h("strong", null, `${title}?`), h("p", null, about)),
  h("div", { class: "controls" }, h("button", { class: "primary", "data-act": act, onclick: run }, yes), h("button", { onclick: cancel }, "Cancel")));

/** A list of models to choose one from. Those that can't be used yet can't be picked. */
const modelList = (act, models, chosen, wanted, named, pick, missing) => h("div", { class: "chooser" }, h("label", null, h("span", null, "Model"),
  h("select", { "data-act": act, onchange: (event) => pick(event.target.value) },
    missing !== null && h("option", { value: chosen ?? "", selected: !wanted, disabled: true }, missing),
    models.map((item) => h("option", { value: item.name, selected: item.name === (wanted?.name ?? chosen), disabled: Boolean(item.problem) && item.name !== chosen }, named(item))))));

/** Why each model that can't be chosen can't be. */
const reasonsNot = (models, chosen) => models.filter((item) => item.problem && item.name !== chosen).map((item) => h("p", { class: "why" }, `${item.name} can't be chosen yet: ${item.problem}.`));

/** The model that distills, in a list to choose another from, and what a switch means before it's made. A hosted one is
 * sent only the spaces picked here. */
export function chooser(health, redraw, update, { reasons = true } = {}) {
  const { model: chosen, models, problem, spaces } = health.distilling;
  if (!models.length) return [problem && h("p", { class: "problem" }, sentence(problem))];
  const parts = watchers(health);
  const part = parts.find((item) => item.status === "running");
  const [used, wanted] = [chosen, switching].map((name) => models.find((item) => item.name === name));
  const again = wanted !== undefined && wanted === used;
  const sent = Object.keys(spaces).filter((name) => spaces[name]);
  const pick = (name, ticked = []) => {
    switching = name;
    picking = new Set(ticked);
    redraw();
  };
  const change = async (event) => {
    await press(event.currentTarget, () => api.useModel(wanted.name, wanted.hosted ? [...picking] : undefined),
      again ? `Changed what ${wanted.name} is sent` : part ? `Switching to ${wanted.name}` : `${wanted.name} is chosen`);
    switching = null;
    await update();
    redraw();
  };
  const waiting = part?.state.queue ?? 0;
  const boxes = () => h("span", { class: "given" }, Object.keys(spaces).map((name) => h("label", null, h("input", { type: "checkbox", checked: picking.has(name), onchange: (event) => {
    picking[event.target.checked ? "add" : "delete"](name);
    asked.querySelector(".primary").disabled = !picking.size;
  } }), h("span", null, name))));
  const asked = wanted && question(again ? `Change what ${wanted.name} is sent` : `Switch to ${wanted.name}`, [[
    !again && part?.state.working && `${part.state.name} finishes the change it's on first.`,
    !again && waiting > 0 && `${count(waiting, "change")} ${waiting === 1 ? "is" : "are"} waiting to be distilled.`,
    !again && part?.paused && "Distill stays paused until you resume it.",
    !wanted.hosted && wanted.leaves && "The text it distills may be sent remotely.",
    !again && (wanted.limit ? `It makes at most ${count(wanted.limit, "request")} a day.` : wanted.leaves && "It has no daily limit on requests."),
    wanted.hosted && `It's a hosted model: what it distills is sent to ${wanted.to}. Pick the spaces it's sent. A new space isn't, until you pick it here.`,
  ].filter(Boolean).join(" "), wanted.hosted && boxes()], again ? "change the spaces" : "switch the model", again ? "Save" : "Switch", change, () => pick(null));
  if (wanted?.hosted) asked.querySelector(".primary").disabled = !picking.size;
  return [
    problem && h("p", { class: "problem" }, sentence(problem)),
    modelList("choose a model", models, chosen, wanted, ({ name, model }) => name === model ? name : `${name} (${model})`, (name) => pick(name === chosen ? null : name), chosen === null ? "Choose a model" : null),
    reasons && reasonsNot(models, chosen),
    used?.hosted && !wanted && h("p", { class: "sent" }, sent.length ? `It's sent only ${sent.join(", ")}. ` : "It isn't sent any space yet. ", h("button", { class: "link", "data-act": "pick the spaces", onclick: () => pick(chosen, sent) }, sent.length ? "Change" : "Pick the spaces")),
    asked,
  ];
}

const FAILURES = { length: "too long", missed: "missed", ungrounded: "not in the cited lines", reference: "wrong reference", format: "badly formed", secret: "secret", consistency: "contradictory", lost: "lost words", unlike: "source says something else", added: "added words", misplaced: "misplaced", big: "still too big", duplicate: "duplicate", apply: "couldn't apply" };

/** How many problems of each kind failed tries had, most first. */
const failures = (counts) => Object.entries(counts ?? {}).sort((a, b) => b[1] - a[1]).map(([kind, number]) => `${number.toLocaleString()} ${FAILURES[kind] ?? kind}`).join(", ");

/** How distilling a change went, by its ID: its tries, its time, and why any failed, for the latest ones. */
export const went = (health, change) => {
  const run = watchers(health).flatMap((part) => part.state.runs ?? []).find((item) => item.space === state.space && item.change === change);
  const why = run && failures(run.failed);
  return run ? `${count(run.tries, "try", "tries")}${why ? ` (${why})` : ""}, ${seconds(run.seconds)}` : "";
};

function distilling(health) {
  const { model: chosen, models } = health.distilling;
  const parts = watchers(health);
  if (!parts.length) return none("No model is running. New sources are searchable right away, and an agent that may distill can turn them into claims. To do that automatically, choose a model on the Configuration page, then run ", h("code", null, hostCommand("start")), " in a terminal.");
  return parts.map((part) => {
    const { name, model, working, queue, checked, interval, totals, limit, used, problem, given_up: failed } = part.state;
    const next = replaced(health, part);
    const done = totals.applied + totals.waiting + totals.queued;
    return h("div", { class: "part-now" },
      (parts.length > 1 || !models.length) && h("header", null, h("h3", null, name), model !== name && h("code", null, model), parts.length > 1 && standing(part, working, next)),
      next && part.status === "running" && h("p", { class: "now" }, working ? `${chosen} takes over once this change is done.` : `${chosen} takes over in a few seconds.`),
      problem && h("p", { class: "problem" }, sentence(problem)),
      part.status === "running" ? h("p", { class: "now" }, working
        ? ["Working on: ", changeLink(working), ", for ", since(working.since), working.requests > 1 && `, on request ${working.requests} to the model`]
        : part.paused ? "New sources stay queued until you resume it."
        : queue === 0 && health.defrag?.running && !health.defrag.open ? "Defrag: starting the next stage."
        : checked ? ["Nothing to do. Checked ", since(checked, " ago"), `, and checks every ${seconds(interval)}.`] : "Starting.")
        : h("p", { class: "now" }, "Last reported ", since(part.seen, " ago")),
      facts([
        ["In the queue", queue.toLocaleString()],
        ["Distilled", done ? `${(done - totals.queued).toLocaleString()} of ${done.toLocaleString()}` : "None yet"],
        parts.length > 1 && done > 0 && ["Average time", seconds(totals.seconds / done)],
        totals.tokens > 0 && ["Tokens written", totals.tokens.toLocaleString()],
        parts.length > 1 && totals.tokens > 0 && ["Speed", `${Math.round(totals.tokens / totals.seconds)} tokens/s`],
        failed > 0 && [["Failed every try", info("failed")], failed.toLocaleString()],
        limit && ["Requests today", `${used} of ${limit}`],
        part.status === "running" && ["Running for", since(part.started)],
      ]),
      failures(totals.failed) && facts([[["Why tries failed", info("tries")], failures(totals.failed)]], "wide"));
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
  if (!state.user.admin || ["off", "missing", "connecting"].includes(status)) return {};
  const used = models.find((item) => item.name === model);
  const ask = (open) => {
    resending = open;
    redraw();
  };
  const start = async (event) => {
    await press(event.currentTarget, api.reindex, "Reindexing every claim");
    resending = false;
    await update();
    redraw();
  };
  return {
    button: h("button", { "data-act": "reindex", disabled: status === "reading" || resending, class: "mark-again", onclick: used?.leaves ? () => ask(true) : start }, icon("restart"), "Reindex"),
    question: resending && used?.leaves && question("Reindex every claim", `All ${claims.toLocaleString()} are sent to ${used.host} again, which may cost money. Until it's done, searches match words, and the claims it has read.`,
      "reindex every claim", "Reindex", start, () => ask(false)),
  };
}

export const searchStatus = (health) => sign(STATUS.searching(health));

/** The model that searches, in a list to choose another from, and what a switch means before it's made. */
export function searchChooser(health, redraw, update, { asked } = {}) {
  const { model: chosen, models, enabled } = health.search;
  const wanted = models.find((item) => item.name === finding && item.name !== chosen);
  const pick = (name) => {
    finding = name;
    redraw();
  };
  const change = async (event) => {
    event.currentTarget.textContent = "Trying it...";
    await press(event.currentTarget, () => api.useSearchModel(wanted.name), enabled ? `Switching to ${wanted.name}` : `${wanted.name} is chosen`);
    finding = null;
    await update();
    redraw();
  };
  return [
    modelList("choose a search model", models, chosen, wanted, (item) => `${item.name === "built-in" ? "Built in" : item.name} (${item.model})`, pick, models.some((item) => item.name === chosen) ? null : chosen),
    asked,
    reasonsNot(models, chosen),
    wanted && question(`Switch to ${wanted.name}`, [
      wanted.host && `Every claim, and everything searched for, is sent to ${wanted.host}.`,
      enabled && "It reads every claim first. Until it's done, searches match words, and the claims it has read.",
    ].filter(Boolean).join(" "), "switch the search model", "Switch", change, () => pick(null)),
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

const EVERY_UNITS = { h: "hour", d: "day", w: "week" };

/** How much a defrag would look at. */
const left = ({ gather, strays, similar, organize }) => (gather ? 1 : 0) + strays + similar + organize;

const DOING = { gather: "Gathering", strays: "Gathering", similar: "Merging", organize: "Organizing" };
const waits = (health) => !["Ready", "Working"].includes(STATUS.distilling(health)[2]);
/** What defrag is doing now: its stage, or whether it waits. */
const defragStatus = (health) => {
  const { open, running, stage, enabled } = health.defrag;
  return !running ? (enabled ? ["check", "good", "Ready"] : ["off", "", "Manual"]) : waits(health) ? ["pause", "wait", "Waiting"] : ["health", "good", open ? DOING[stage] : "Working"];
};

/** Starts a defrag, unless one is under way or there's nothing to look at. */
function defragging({ defrag: now }, update) {
  if (!["reviewer", "manager"].includes(state.user.spaces[state.space])) return null;
  const start = async (event) => {
    if (await press(event.currentTarget, () => api.defrag(state.space), ({ started }) => started ? `Defragging: ${count(started, "change")} to distill` : "There's nothing to defrag")) await refresh();
    await update();
  };
  return h("button", { "data-act": "defrag", class: "mark-again", disabled: now.open > 0 || left(now) === 0, onclick: start }, icon("restart"), "Defrag now");
}

function defrag(health) {
  if (!health.defrag) return h("p", { class: "faint" }, "Comparing claims...");
  const { fragmentation, claims, gather, strays, similar, organize, gathered, merged, subpages, open, done, running, last, enabled, every } = health.defrag;
  const reading = fragmentation === null && claims > 1 && !["off", "missing", "problem"].includes(health.search.status);
  const [, number, unit] = every.match(/^(\d+)(\w)$/);
  const stage = (term, wanted, done) => h("tr", null, h("td", null, h("strong", null, TERMS[term][0]), " ", info(term)), h("td", null, wanted.filter(Boolean).join(", ") || "-"), h("td", null, done));
  return h("div", { class: "part-now" },
    h("p", { class: "now" }, open ? [done > 0 && `${done} of ${done + open} done in this stage, `, h("a", { href: link("home", "queue") }, `${open.toLocaleString()} left`), done > 0 ? "." : " in this stage.", waits(health) && ` Distill is ${STATUS.distilling(health)[2].toLowerCase()}, so they wait.`]
      : running ? "Starting the next stage." : reading ? "Reading claims..." : left(health.defrag) ? `${count(left(health.defrag), "thing")} left to look at.` : "Nothing to defrag right now."),
    h("table", { class: "stages" },
      h("thead", null, h("tr", null, ["Stage", "To look at", "So far"].map((name) => h("th", { scope: "col" }, name)))),
      h("tbody", null,
        stage("gather", [gather && `1 gathering of ${count(gather, "page")}`, strays && count(strays, "stray claim")], `${count(gathered, "page")} joined`),
        stage("merge", [similar && count(similar, "group")], `${count(merged, "claim")} merged`),
        stage("organize", [organize && count(organize, "big page")], `${count(subpages, "subpage")} now`))),
    facts([
      [["Fragmentation", info("fragmentation")], fragmentation !== null ? `${Math.round(fragmentation * 100)}%` : claims < 2 ? "-" : health.search.status === "off" ? "Needs a search model" : "Not known yet"],
      ["Last run", last ? since(last, " ago") : "None yet"],
      ["Runs on its own", [enabled ? `Every ${number === "1" ? "" : `${number} `}${EVERY_UNITS[unit]}${number === "1" ? "" : "s"}` : "Off", h("a", { href: link("configuration", "defrag"), class: "change" }, "Change")]],
    ], "single"));
}

function vacuum(health, update) {
  const parts = vacuums(health);
  if (!parts.length) return none("No vacuum is reporting. Start one with ", h("code", null, hostCommand("vacuum claude-code --watch")), " to collect your agents' memory files.");
  return parts.map((part) => {
    const { folders, checked, interval, settle, problem, unread } = part.state;
    const sum = (key) => folders.reduce((all, folder) => all + folder[key], 0);
    const [files, settling, skipped, sent] = ["files", "settling", "skipped", "sent"].map(sum);
    const last = folders.map((folder) => folder.last_sent).filter(Boolean).sort((a, b) => b.when.localeCompare(a.when))[0];
    const several = folders.length > 1;
    const one = { part: "vacuum", ...(parts.length > 1 && part.client ? { client: part.client } : {}) };
    const alone = !several && part.held.includes(folders[0].name);
    return h("div", { class: "part-now" },
      (parts.length > 1 || !several) && h("header", null, h("h3", null, parts.length > 1 ? whose(part) : folders[0].name), parts.length > 1 && [standing(part, false), controls(part, one, `the vacuum ${whose(part)}`, update)]),
      problem && h("p", { class: "problem" }, sentence(problem)),
      folders.flatMap((folder) => folder.asking ?? []).map(({ project }) => h("p", { class: "problem" }, `Is ${project} yours? knowr doesn't read it until you say. `, h("a", { href: link("configuration", "vacuum") }, "Answer"))),
      h("p", { class: "now" }, part.paused ? "New and changed files aren't sent until you resume it." : checked ? ["Checked ", since(part.status === "running" ? checked : part.seen, " ago"), `, and checks every ${seconds(interval)}.`] : "Starting."),
      facts([
        ["Files watched", files.toLocaleString()],
        settling > 0 && ["Changed, not sent yet", `${settling.toLocaleString()} (sent after ${seconds(settle)} without a change)`],
        ["Last sent", last ? [count(last.files, "file"), ", ", since(last.when, " ago")] : "Nothing yet"],
        ["Sent in all", sent.toLocaleString()],
        skipped > 0 && [["Skipped", info("unread")], count(skipped, "file")],
        unread > 0 && [["Unread projects", info("noted")], [unread.toLocaleString(), h("a", { href: link("configuration", "vacuum"), class: "change" }, "Read their files")]],
        part.status === "running" && ["Running for", since(part.started)],
      ]),
      (several || alone) && h("table", { class: "folders" },
        h("thead", null, h("tr", null, ["Folder", "Status", "Files", "Not sent yet", "Last sent", "Sent in all"].map((title) => h("th", { scope: "col" }, title)), h("th", { scope: "col", "aria-label": "Actions" }))),
        h("tbody", null, folders.map((folder) => folderRow(part, folder, one, update)))));
  });
}

/** One vacuum folder, with a pause of its own. */
function folderRow(part, folder, one, update) {
  const own = part.held.includes(folder.name);
  const shown = { ...part, state: folder, paused: own || part.paused, restarting: false };
  return h("tr", null,
    h("td", null, h("strong", null, folder.name)),
    h("td", null, standing(shown, false)),
    h("td", null, folder.files.toLocaleString()),
    h("td", null, folder.settling.toLocaleString()),
    h("td", null, folder.last_sent ? [count(folder.last_sent.files, "file"), ", ", since(folder.last_sent.when, " ago")] : "Nothing yet"),
    h("td", null, folder.sent.toLocaleString()),
    h("td", null, controls({ ...shown, paused: own }, { ...one, folder: folder.name }, `vacuuming ${folder.name}${one.client ? ` for ${whose(part)}` : ""}`, update, false)));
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

/** Who can connect, and what connects now. */
function connections(health, redraw, update) {
  const act = async (event, run, message) => {
    await press(event.currentTarget, run, message);
    doing = null;
    await update();
    redraw();
  };
  const ask = (what) => {
    doing = what;
    redraw();
  };
  const button = (name, look, sign, key, onclick) => h("button", { class: look, "data-act": key, onclick }, icon(sign), name);
  const actions = (client) => {
    const sure = (question, yes, run, message) => [h("span", null, question), h("button", { class: "danger", "data-act": doing, onclick: (event) => act(event, run, message) }, yes), h("button", { onclick: () => ask(null) }, "Cancel")];
    if (doing === `remove ${client.id}`) return sure(client.type === "vacuum" ? "Remove this client? What it sent stays, and a vacuum you add for the same device goes on from there. To only change its token, regenerate it." : "Remove this client?", "Remove", async () => { await api.removeClient(client.id); if (made?.client.id === client.id) made = null; }, `Removed ${client.name}`);
    if (doing === `regenerate ${client.id}`) return sure("The current token will stop working. Regenerate it?", "Regenerate", async () => { made = await api.regenerateToken(client.id); }, `${client.name} has a new token`);
    const edit = () => ask({ edit: client.id, given: new Set(client.permissions) });
    if (doing?.edit !== client.id) return button("Edit", "", "sliders", `edit ${client.id}`, edit);
    const pick = (one) => h("input", { type: "checkbox", value: one, checked: doing.given.has(one), onchange: (event) => doing.given[event.target.checked ? "add" : "delete"](one) });
    const { most } = health.client_types[client.type];
    return [most.length > 1 && most.map((one) => h("label", null, pick(one), h("span", null, one))),
      most.length > 1 && h("button", { class: "primary", onclick: (event) => act(event, () => api.changeClient(client.id, { permissions: [...doing.given] }), `Changed ${client.name}`) }, "Save"),
      h("button", { onclick: () => ask(null) }, "Cancel"),
      button("Regenerate token", "", "key", `regenerate ${client.id}`, () => ask(`regenerate ${client.id}`)), button("Remove", "mark-remove", "close", `remove ${client.id}`, () => ask(`remove ${client.id}`))];
  };
  const leave = (part) => !state.user.admin ? null : part.leaving ? h("span", { class: "faint" }, "Disconnecting")
    : button("Disconnect", "mark-hold", "out", `disconnect ${part.id}`, (event) => act(event, () => api.disconnect(part.id), "It ends within a few seconds. Its agent can connect again."));
  const table = (titles, rows) => h("table", { class: "connections" },
    h("thead", null, h("tr", null, titles.map((title) => h("th", { scope: "col" }, title)), h("th", { scope: "col", "aria-label": "Actions" }))),
    h("tbody", null, rows.map(([cells, doable]) => h("tr", null, cells.map((cell, at) => h("td", { "data-label": titles[at] }, cell)), h("td", null, h("div", { class: "controls" }, doable))))));
  const named = (name, note) => [h("strong", null, name), note && [" ", h("span", { class: "faint" }, note)]];
  const several = new Set(health.clients.map((client) => client.user).filter(Boolean)).size > 1;
  const clients = [...health.clients].sort((a, b) => (b.last_used ?? "").localeCompare(a.last_used ?? ""));
  const open = sessions(health);
  return [
    made && h("div", { class: "made" },
      h("p", null, "Token for ", h("strong", null, made.client.name), ". Copy it now. You won't be able to see it again."), copyable(made.token),
      h("button", { onclick: () => { made = null; redraw(); } }, "Done")),
    clients.length === 0 ? none("No clients yet.") : longList("connections", MANY, clients, (shown) => table(["Client", ...(several ? ["User"] : []), "Device", "Permissions", "Spaces", "Last used", "Calls, last 7 days"], shown.map((client) => [[
      named(client.name, `${client.id}${client.recent?.version ? `, version ${client.recent.version}` : ""}`), ...(several ? [client.user ?? "Everyone"] : []), client.device ?? "None", client.permissions.join(", "), client.every_space ? "Every space" : client.spaces.join(", "),
      client.expired ? h("span", { class: "problem" }, "Expired") : client.last_used ? since(client.last_used, " ago") : "Never", (client.recent?.requests ?? 0).toLocaleString()], actions(client)])), redraw),
    open.length > 0 && [h("h3", null, "Sessions"), longList("sessions", MANY, open, (shown) => table(["Client", "Connected for", "Calls"], shown.map((part) => [[
      named(part.client ?? part.state.client ?? "An MCP client", part.version), since(part.started), part.state.calls.toLocaleString()], leave(part)])), redraw)],
    health.links.length > 0 && [h("h3", null, "Copies ", info("copies")), longList("links", MANY, health.links, (shown) => table(["From", "Spaces", "Last answered"], shown.map((one) => [[
      named(one.url, one.rules && "its rules apply here"),
      one.copies.length ? one.copies.map((copy, at) => [at > 0 && ", ", h("span", { title: copy.checked && `Checked ${full(copy.checked)}` }, copy.name)]) : "None",
      [one.answered ? since(one.answered, " ago") : "Never", one.problem ? h("p", { class: "problem" }, sentence(one.problem)) : one.away && h("p", { class: "faint" }, "Not answering now")]], []])), redraw)],
    facts([
      ...health.services.map((service) => [service.name, service.running ? "Running" : h("span", { class: "problem" }, "Stopped")]),
      health.refused.count > 0 && [["Refused requests", info("refused")], [health.refused.count.toLocaleString(), ", last ", since(health.refused.last, " ago")]],
    ]),
  ];
}

/** A form that adds a client in this space, of any type that works for one user. */
function adding(types, update) {
  const name = h("input", { required: true, maxlength: "64", placeholder: "such as codex-desk", autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
  const kind = h("select", { onchange: () => show() }, Object.keys(types).filter((type) => !types[type].shared).map((type) => h("option", { value: type }, type)));
  const expires = h("input", { type: "date", required: true });
  const more = h("div", { class: "given" });
  let boxes = [];
  const show = () => {
    const { given, most, dated } = types[kind.value];
    boxes = (most.length > 1 ? most : []).map((one) => h("input", { type: "checkbox", value: one, checked: given.includes(one) }));
    fill(more, boxes.map((one) => h("label", null, one, h("span", null, one.value))), dated && h("label", null, h("span", null, "Expires"), expires));
  };
  show();
  const submit = async (event) => {
    event.preventDefault();
    const body = { name: name.value.trim(), type: kind.value, spaces: [state.space] };
    if (boxes.length) body.permissions = boxes.filter((one) => one.checked).map((one) => one.value);
    if (types[kind.value].dated) body.expires = new Date(`${expires.value}T23:59:59`).toISOString();
    if (!(await press(event.submitter, async () => { made = await api.addClient(body); }, `Added ${body.name}`))) return;
    name.value = "";
    await update();
  };
  return h("form", { class: "adding", onsubmit: submit },
    h("div", { class: "chooser" }, h("label", null, h("span", null, "Name"), name), h("label", null, h("span", null, "Type"), kind)), more,
    h("p", { class: "faint" }, `It can use the space ${state.space}. You'll see its token once.`), h("button", { class: "primary" }, "Add client"));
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

const USERS = { knowr: "knowr", vacuum: "Vacuum", distill: "Distill" };
const percent = (value) => `${value < 10 ? value.toFixed(1) : Math.round(value)}%`;

/** A row for each of knowr's containers and one for the model: how hard each works, and its memory and disk. */
function resources(health) {
  const { parts, model } = health.resources;
  const lines = [...parts.map((part) => part.points), model?.busy ?? [], model?.memory ?? []].filter((points) => points.length);
  if (!lines.length) return none("Nothing to show yet. The first numbers take about 20 seconds.");
  const now = Math.floor((Date.now() + offset) / 1000);
  const span = Math.min(HOUR, Math.max(SHORTEST, now - Math.min(...lines.map((points) => points[0][0]))));
  fill(period, span === HOUR ? "last hour" : `last ${Math.round(span / 60)} min`);
  const nothing = () => h("span", { class: "faint" }, "-");
  const bytes = (value) => value ? size(value) : "0 GB";
  const onGpu = model?.memory.some(([, , gpu]) => gpu > 0);
  const onRam = model?.memory.some(([, memory, gpu]) => memory > gpu) || !onGpu;
  const kept = (total, note) => h("div", { class: "plot-text" }, h("strong", null, size(total)), note && h("span", { class: "faint" }, note));
  const several = parts.filter(({ part }) => part === "vacuum").length > 1;
  const row = (name, about, ...cells) => h("tr", null, h("th", { scope: "row" }, name, about && h("small", null, about)), cells.map((cell, index) => h("td", { "data-label": COLUMNS[index] }, cell)));
  return h("table", { class: "resources" },
    h("thead", null, h("tr", null, ["", ...COLUMNS].map((title) => h("th", { scope: "col", "aria-label": title || "Part" }, title)))),
    h("tbody", null,
      parts.map(({ part, client_name: client, points }) => row(USERS[part], part === "vacuum" && several && client,
        plot("CPU", points.map(([moment, cpu]) => [moment, cpu]), percent, 10, span),
        plot("RAM", points.map(([moment, , memory]) => [moment, memory]), size, 1, span),
        part === "knowr" ? kept(health.storage.used, `${size(health.storage.free)} free`) : nothing())),
      model && row(model.name, model.answering !== null && "in Ollama",
        model.busy.length ? plot(onGpu ? "GPU" : "Busy", model.busy, percent, 100, span) : nothing(),
        model.answering === false ? "Ollama isn't answering." : !model.memory.length ? nothing() : [
          onGpu && plot("vRAM", model.memory.map(([moment, , gpu]) => [moment, gpu]), bytes, 1, span),
          onRam && plot("RAM", model.memory.map(([moment, memory, gpu]) => [moment, memory - gpu]), bytes, 1, span)],
        model.disk ? kept(model.disk) : nothing())));
}
const COLUMNS = ["Load", "Memory", "Disk"];

function metrics(health) {
  const { pages, claims, queued, disputes } = state.overview;
  const { searches, storage, vacuumed } = health;
  const waiting = state.open.filter((item) => item.status === "waiting").length;
  const totals = health.parts.filter((part) => part.part === "distill").map((part) => part.state.totals);
  const sum = (...keys) => totals.reduce((all, item) => keys.reduce((part, key) => part + item[key], all), 0);
  const [took, tokens, done] = [sum("seconds"), sum("tokens"), sum("applied", "waiting", "queued")];
  const open = sessions(health).length;
  const recent = health.clients.filter((client) => client.recent && elapsed(client.recent.last) < HOUR).length;
  const cell = (name, about, value, note, ...target) => h("div", null, h("dt", null, target.length ? h("a", { href: link(...target) }, name) : name, about), h("dd", null, h("strong", null, value), h("span", null, note)));
  return [
    h("dl", null,
      cell("Pages", info("page"), pages.length.toLocaleString(), "in this space", "pages"),
      cell("Claims", info("claim"), claims.toLocaleString(), "on those pages"),
      cell("Queued", info("queued"), queued.toLocaleString(), queued === 1 ? "source" : "sources", "home", "queue"),
      cell("Waiting", info("waiting"), waiting.toLocaleString(), "for you", "review"),
      cell("Disputes", info("dispute"), disputes.toLocaleString(), "open", "disputes"),
      cell("Data", info("data"), size(storage.used), storage.low ? h("span", { class: "problem" }, `Only ${size(storage.free)} free`) : `${size(storage.free)} free`)),
    h("dl", null,
      cell("Searches", info("searches"), searches.hour.toLocaleString(), "in the last hour"),
      cell("Search time", info("answering"), searches.average === null ? "-" : `${Math.round(searches.average * 1000)} ms`, "on average"),
      cell("Distill speed", info("speed"), tokens && took ? Math.round(tokens / took).toLocaleString() : "-", "tokens/s"),
      cell("Per change", info("pace"), done ? seconds(took / done) : "-", "on average"),
      cell("Vacuumed", info("vacuumed"), count(vacuumed.hour, "file"), "in the last hour"),
      cell("Connections", info("connections"), (open + recent).toLocaleString(), recent ? `${open} open, ${count(recent, "client")}` : "open now")),
  ];
}

// The page

/** What every part of knowr is doing, and how far this browser's clock is from knowr's, unless they're close. */
export async function read() {
  const health = await api.health();
  const found = new Date(health.now) - Date.now();
  if (Math.abs(found - offset) > CLOSE) offset = found;
  return health;
}

/** Every few seconds for as long as a page is shown, moves its times on and runs update. */
export function follow(page, update, failed) {
  let asking = false;
  const next = () => setTimeout(each, EVERY - ((Date.now() + offset) % EVERY));
  const each = async () => {
    if (!page.isConnected) return;
    next();
    if (document.hidden) return;
    page.querySelectorAll("[data-since], [data-step]").forEach(tick);
    if (asking) return;
    asking = true;
    try {
      await update();
    } catch (error) {
      if (error.status === 401) return location.reload();
      failed?.(error);
    } finally {
      asking = false;
    }
  };
  next();
}

/** The last things done, other than reading, which only an administrator can see. */
const latest = async () => !state.user.admin ? [] : (await api.log([...CHANGES, ["limit", MANY]])).records;

/** The page, scrolled to one of its boxes if the address names it. */
export async function healthView(wanted) {
  let [health, agents, did] = await Promise.all([read(), api.setups(), latest()]);
  health = { ...health, did };
  const live = h("p", { class: "live" });
  const boxes = {
    metrics: [h("div", { class: "metrics" }), metrics, (now) => [now.storage, now.searches, now.vacuumed, now.clients, now.parts.map((part) => [part.part, part.state.totals]), state.overview, state.open]],
    model: [h("div"), (now) => chooser(now, () => draw("model"), update), (now) => [now.distilling, watchers(now).map((part) => [part.id, part.status, part.paused, part.state.name, Boolean(part.state.working), switching && part.state.queue])]],
    distilling: [h("div"), distilling, (now) => [now.distilling, watchers(now), now.defrag?.open, now.defrag?.running]],
    finder: [h("div"), (now) => searchChooser(now, () => draw("finder"), update, { asked: reindexing(now, redrawSearch, update).question }), (now) => [now.search.model, now.search.models, now.search.enabled, now.search.status]],
    searching: [h("div"), searching, (now) => now.search],
    defrag: [h("div"), defrag, (now) => [now.defrag, now.search.status, STATUS.distilling(now)]],
    vacuum: [h("div"), (now) => vacuum(now, update), vacuums],
    connections: [h("div"), (now) => connections(now, () => draw("connections"), update), (now) => [now.parts.filter((part) => part.part === "mcp").map(({ seen, ...part }) => part), now.clients, now.services, now.refused, now.links, made]],
    resources: [h("div"), resources, (now) => now.resources],
    activity: [h("div"), (now) => (now.did.length ? activityList(now.did) : none("Nothing yet.")), (now) => now.did],
  };
  const heads = {
    distilling: [h("div", { class: "status-row" }), (now) => distillStatus(now, update), (now) => [STATUS.distilling(now), pace(now), now.distilling.model, watchers(now).map((part) => [part.id, part.status, part.paused, part.restarting, part.state.name, Boolean(part.state.problem), Boolean(part.state.working)])]],
    searching: [h("div", { class: "status-row" }), (now) => [searchStatus(now), h("div", { class: "controls" }, reindexing(now, redrawSearch, update).button)], (now) => [now.search.model, now.search.models, now.search.status]],
    defrag: [h("div", { class: "status-row" }), (now) => now.defrag && [sign(defragStatus(now)), remaining(now, now.defrag.open && now.defrag.open + now.defrag.ahead), h("div", { class: "controls" }, defragging(now, update))], (now) => [now.defrag, STATUS.distilling(now), pace(now)]],
    vacuum: [h("div", { class: "status-row" }), (now) => vacuumStatus(now, update), (now) => [STATUS.vacuum(now), ...vacuums(now).map((part) => [part.id, part.status, part.paused, part.held, part.restarting, part.away, Boolean(part.state.problem)])]],
    connections: [h("div", { class: "status-row" }), (now) => sign(STATUS.connections(now)), (now) => STATUS.connections(now)],
  };
  for (const [name, head] of Object.entries(heads)) boxes[`${name} status`] = head;
  const redrawSearch = () => {
    draw("finder");
    draw("searching status");
  };
  const drawn = {};
  const reread = async () => {
    const now = await read();
    const same = now.changed === health.changed;
    const [did] = same ? [health.did] : await Promise.all([latest(), refresh()]);
    health = { ...now, defrag: health.defrag, did };
    draw();
  };
  /** Defrag's numbers take longer after a change applies, so the rest of the page doesn't wait for them. */
  const measure = async () => {
    const found = await api.fragmentation(state.space);
    health = { ...health, defrag: found };
    draw();
  };
  const update = () => Promise.all([reread(), measure()]);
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
  const section = (name, words) => box([words, " ", info(name)], { "data-reveal": name === wanted ? "start" : null, beside: [heads[name]?.[0] ?? (name === "resources" && period), name === "activity" && h("a", { href: link("activity", "trigger=any") }, "See all"), GUIDES[name] && guide(...GUIDES[name])] }, state.user.admin && name === "distilling" && boxes.model[0], state.user.admin && name === "searching" && boxes.finder[0], boxes[name][0], name === "connections" && h("details", { class: "connect" }, h("summary", null, icon("chevron"), "Connect an agent"), connecting(agents)), name === "connections" && h("details", { class: "connect" }, h("summary", null, icon("chevron"), "Add a client"), adding(health.client_types, update)));
  draw();
  const page = h("div", { class: "column wide health" },
    h("header", { class: "heading" }, h("div", null, h("h1", null, "Health"), live)),
    box("Metrics", {}, boxes.metrics[0]),
    section("vacuum", "Vacuum"), section("distilling", "Distill"), section("defrag", "Defrag"), section("searching", "Search"), section("connections", "Connections"), section("resources", "Resources"), state.user.admin && section("activity", "Activity"));
  measure().catch(() => {});
  follow(page, update, (error) => {
    fill(live, h("span", { class: "dot" }), "Not updating: ", error.message);
    live.classList.add("stale");
  });
  return page;
}
