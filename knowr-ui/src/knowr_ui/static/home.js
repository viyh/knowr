// The first page: what needs a decision, what knowr is doing now, and what changed last.

import * as api from "./api.js";
import { link, may, refresh, state, toShare } from "./app.js";
import { connecting, copyable, docs } from "./connect.js";
import { box, count, fill, h, hostCommand, icon } from "./dom.js";
import { openAdd } from "./drawer.js";
import { follow, read, since, starting, statuses, tiles, troubles, went, whose } from "./health.js";
import { info } from "./help.js";
import { offered } from "./shared.js";
import { applies, arrived, event, heading, sharingId, title } from "./views.js";

const FEW = 5;
let all = false;

/** One thing to open: a sign, what it is, and a note. */
const task = (href, sign, look, title, note) => h("li", null, h("a", { class: "task", href },
  h("span", { class: `sign ${look}` }, icon(sign)), h("div", null, h("strong", null, title), h("p", { class: "faint" }, note)), icon("chevron")));

const running = (health, kind) => health.parts.filter((part) => part.part === kind && part.status === "running");
const waiting = () => state.open.filter((item) => item.status === "waiting");

/** This space's changes that a model gave up on and won't try again by itself. */
function failed(health) {
  const given = new Set(running(health, "distill").flatMap((part) => (part.state.failures ?? [])
    .filter((item) => item.space === state.space && !part.retry.some(([space, change]) => space === item.space && change === item.change)).map((item) => item.change)));
  return state.open.filter((item) => item.status !== "waiting" && given.has(item.change));
}

function needs(health) {
  const [decide, stuck, disputes] = [waiting(), failed(health), state.overview.disputes];
  const broken = health.problems.length - running(health, "distill").filter((part) => part.state.given_up).length;
  const wrong = troubles(health);
  const more = (items, href, words) => items.length > FEW && h("li", null, h("a", { href }, words));
  const tasks = [
    (wrong.length || broken <= 0 ? wrong : [[count(broken, "problem")]]).map(([name, ...box]) => task(link("health", ...box), "alert", "bad", name, "Check the Health dashboard for details.")),
    offered().map((offer) => task(link("shared"), "users", "wait", `${offer.kept_on} offers you ${offer.name}`, "Nothing is copied here until you accept it.")),
    decide.slice(0, FEW).map((item) => task(link("review", item.change), "review", "wait", title(item), applies(item))),
    more(decide, link("review"), `See all ${decide.length} in Review`),
    toShare().slice(0, FEW).map((item) => task(link("review", sharingId(item)), "users", "wait", `${count(item.waiting.length, "claim")} to share in ${item.space}`, `What ${item.device} learned about pages it shares there.`)),
    more(toShare(), link("review"), `See all ${toShare().length} in Review`),
    disputes > 0 && task(link("disputes"), "dispute", "", count(disputes, "open dispute"), "Claims that contradict each other. Choose what to keep, or knowr settles it automatically."),
    stuck.slice(0, FEW).map((item) => task(link("change", item.change), "redo", "wait", title(item), "The model couldn't finish this. Try again, keep it without claims, or reject it.")),
    stuck.length > FEW && h("li", { class: "faint" }, `And ${count(stuck.length - FEW, "more change")} it couldn't finish.`),
  ].flat().filter(Boolean);
  return tasks.length ? h("ul", { class: "tasks" }, tasks) : h("p", { class: "none with-info" }, icon("check"), "You're all caught up. Nothing needs a decision from you.");
}

const line = (name, text) => h("div", { class: "doing" }, h("strong", null, name), h("p", null, text));

function distilling(health) {
  const parts = health.parts.filter((part) => part.part === "distill");
  if (!parts.length) return line("Distill", "No model is running. New sources are searchable right away, and an agent that may distill can turn them into claims.");
  return parts.map((part) => {
    const { name, working } = part.state;
    const text = part.status !== "running" ? ["Last reported ", since(part.seen, " ago"), "."]
      : working ? [`${name}, for `, since(working.since), ": ", working.space === state.space ? h("a", { href: link("change", working.change) }, named(working.change)) : "a change in another space"]
      : health.read_only ? `${name} waits until read-only mode is off.`
      : part.paused ? `${name} is paused. New sources wait until you resume it.` : `${name} has nothing to do.`;
    return line("Distill", text);
  });
}

/** What agents got from this space in the last 7 days. */
function week(health) {
  const used = health.week[state.space];
  const cell = (name, value, note) => h("div", null, h("dt", null, name), h("dd", null, h("strong", null, value.toLocaleString()), h("span", null, note)));
  return [
    used && h("dl", null,
      cell("Sessions", used.sessions, `${used.with_rules.toLocaleString()} got your rules`),
      cell("Prompts", used.prompts, `${used.with_notes.toLocaleString()} got notes`),
      cell("Searches", used.searches, `${used.nothing_close.toLocaleString()} found nothing close`)),
    !(used?.sessions || used?.prompts) && h("p", { class: "none" }, h("span", null, "No session used knowr's hooks. With them, agents get your rules and notes without having to search. ", docs("connecting-agents.md#hooks", "Turn on hooks"))),
  ];
}

const named = (id) => {
  const item = state.open.find((one) => one.change === id);
  return item ? title(item) : id;
};

function vacuum(health) {
  const parts = health.parts.filter((part) => part.part === "vacuum");
  if (!parts.length) return line("Vacuum", "Not running, so your agents' memory files aren't collected.");
  return parts.map((part) => {
    const sum = (key) => part.state.folders.reduce((total, folder) => total + folder[key], 0);
    const last = part.state.folders.map((folder) => folder.last_sent).filter(Boolean).sort((a, b) => b.when.localeCompare(a.when))[0];
    return line(parts.length > 1 ? `Vacuum ${whose(part)}` : "Vacuum", part.status !== "running" ? ["Last reported ", since(part.seen, " ago"), "."]
      : health.read_only ? "New and changed files wait until read-only mode is off."
      : part.paused ? "Paused. New and changed files wait until you resume it."
      : [`Watching ${count(sum("files"), "file")}. `, last ? [`Last sent ${count(last.files, "file")} `, since(last.when, " ago"), "."] : "Nothing sent yet."]);
  });
}

/** Changes nothing has distilled yet, without the one a model is on and those it gave up on. */
function queue(health) {
  const aside = new Set(failed(health).map((item) => item.change));
  for (const part of running(health, "distill")) if (part.state.working?.space === state.space) aside.add(part.state.working.change);
  return state.open.filter((item) => item.status !== "waiting" && !aside.has(item.change));
}

function queued(health, redraw) {
  const items = queue(health);
  return items.length > 0 && box(["Queued ", running(health, "distill").length > 0 && h("span", { class: "number" }, items.length), info("distill")], {},
    (all ? items : items.slice(0, FEW)).map(arrived),
    items.length > FEW && h("button", { class: "link", onclick: () => { all = !all; redraw(); } }, all ? "Show fewer" : `Show all ${items.length}`));
}

const step = (done, number, name, text, ...rest) => h("li", { class: done ? "done" : null }, h("span", { class: "sign" }, done ? icon("check") : number), h("div", null, h("strong", null, name), h("p", null, text), rest));

/** What to do first in a space that holds nothing yet. */
const welcome = (health, agents) => h("ol", { class: "steps" },
  step(health.parts.some((part) => part.part === "mcp") || health.clients.length > 0, 1, "Connect an agent", "It then starts each session with what knowr holds, and adds what it learns.", connecting(agents)),
  step(running(health, "vacuum").length > 0, 2, "Start the vacuum", "It collects what your agents already saved in their memory files, and keeps watching them. Connecting an agent asks about it. To start it later, run this, with codex or agy in place of claude-code for their files.", copyable(hostCommand("vacuum claude-code --watch")), docs("vacuum.md", "More about the vacuum")),
  step(running(health, "distill").length > 0, 3, "Choose a model that distills", "It puts what knowr is told on pages, as claims. It can run on your computer. Without one, you can still search everything.", starting(health) || (may("configuration", "models") && h("a", { href: link("configuration", "models") }, "Choose a model"))),
  step(false, 4, "Add something yourself", "A fact, a decision, a preference, or how something is done.", h("button", { class: "primary", onclick: openAdd }, icon("plus"), "Add")));

const isNew = () => state.overview.pages.length === 0 && state.open.length === 0;

/** Home, or with `queue`, Home at what isn't distilled yet. */
export async function homeView(at) {
  let [health, changes, agents] = await Promise.all([read(), api.recent(state.space, "7d", FEW), api.setups()]);
  all = false;
  const parts = [
    [h("div"), needs, () => [waiting(), failed(health), state.overview.disputes, health.problems, troubles(health), Math.floor(Date.now() / 60000)]],
    [h("div", { class: "happening" }), () => [vacuum(health), distilling(health)], () => [state.open, health.read_only, health.distilling.model, health.parts.filter((part) => part.part !== "mcp").map((part) => [part.id, part.status, part.paused, part.restarting, part.retry, part.state.working, part.state.problem, part.state.folders?.map((folder) => [folder.files, folder.last_sent])])]],
    [h("div"), () => (changes.length ? changes.map((item) => event(item, true, went(health, item.change))) : h("p", { class: "none" }, "No changes in the last week.")), () => changes.map((item) => [item, went(health, item.change)])],
    [h("div"), (now) => welcome(now, agents), () => [health.distilling.model, health.parts.map((part) => [part.part, part.status])]],
    [h("div", at === "queue" ? { "data-reveal": "start" } : null), () => queued(health, () => draw(true)), () => [queue(health), all, running(health, "distill").length]],
    [h("div", { class: "tiles", role: "group", "aria-label": "Status" }), tiles, () => statuses(health)],
    [h("div", { class: "metrics week" }), week, () => health.week[state.space]],
  ];
  const drawn = [];
  const draw = (force) => parts.forEach(([place, build, uses], index) => {
    const key = JSON.stringify(uses());
    if (!force && (drawn[index] === key || place.querySelector(":focus-visible, a:active, button:active, button.info[aria-describedby]"))) return;
    fill(place, build(health));
    drawn[index] = key;
  });
  draw();
  const [need, doing, last, first, rest, status, used] = parts.map(([part]) => part);
  const { pages, claims, description } = state.overview;
  const page = h("div", { class: "column home" },
    isNew() ? [heading("Welcome to knowr", "It remembers what you and your agents learn. This space is empty, so start with these."), first, status, box("Happening now", {}, doing)]
      : [heading("Home", [description && [description, h("br")], h("span", { class: "faint" }, `${count(pages.length, "page")} and ${count(claims, "claim")}`)]),
        status, box("Needs you", {}, need), box("Happening now", {}, doing), box(["Last 7 days ", info("week")], {}, used), rest, box("Latest changes", { beside: h("a", { href: link("recent") }, "See all") }, last)]);
  let latest = health.changed;
  const fresh = isNew();
  follow(page, async () => {
    health = await read();
    if (health.changed !== latest) {
      latest = health.changed;
      [, changes] = await Promise.all([refresh(), api.recent(state.space, "7d", FEW)]);
    }
    if (fresh !== isNew() && !document.querySelector("textarea")) return dispatchEvent(new HashChangeEvent("hashchange"));
    draw();
  });
  return page;
}
