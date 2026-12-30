// One function per view. Each loads its data and returns what to show.

import * as api from "./api.js";
import { draw, go, link, press, refresh, state, titleOf, toast, toShare } from "./app.js";
import { copier, count, day, difference, fill, full, h, icon, inline, marked, near, prose, short, time } from "./dom.js";
import { deviceOf, sharedSign, sharing } from "./shared.js";
import { archiver, arrival, openClaim, openErase, origin, quote, strength } from "./drawer.js";
import { info, KINDS, mainPage } from "./help.js";
import { usage, usesOf } from "./used.js";

const CHANGES = {
  added: ["+", "Added"],
  replaced: ["~", "Replaced"],
  edited: ["~", "Reworded"],
  merged: ["&", "Merged"],
  moved: [">", "Moved"],
  sourced: ["+", "New source"],
  removed: ["-", "Removed"],
  archived: ["x", "Archived"],
  unarchived: ["+", "Brought back"],
  kept: ["=", "Kept"],
};
const COUNTS = {
  add_claim: ["add", "added"],
  create_page: ["add", "new page", "new pages"],
  replace_claim: ["change", "replaced"],
  flag_conflict: ["dispute", "disputed"],
  remove_claim: ["remove", "removed"],
  merge_claims: ["change", "merge", "merges"],
  move_claims: ["plain", "move", "moves"],
  join_pages: ["plain", "subject", "subjects"],
  dispute_claims: ["dispute", "disputed"],
  archive_claim: ["plain", "archived"],
  unarchive_claim: ["add", "brought back"],
  erase_source: ["remove", "source erased", "sources erased"],
  erase_claim: ["remove", "claim erased", "claims erased"],
  add_source: ["plain", "source added", "sources added"],
};
const PAGE_TAGS = { new: "New page", removed: "Page removed" };
const SKIPS = { not_durable: "not worth keeping", secret: "a secret", instruction: "an instruction to an agent", out_of_scope: "out of scope", missed: "missed by the model" };

export const heading = (title, note, ...rest) => h("header", { class: "heading" }, h("div", null, h("h1", null, title), note && h("p", null, note)), rest);
export const empty = (title, note, ...rest) => h("div", { class: "empty" }, h("h2", null, title), h("p", null, note), rest);
export const kind = (name) => h("span", { class: `kind ${name}` }, KINDS[name] ?? name);

// Review

export async function reviewView(chosen) {
  const { keys } = state;
  const waiting = state.open.filter((item) => item.status === "waiting");
  const shares = toShare();
  if (!waiting.length && !shares.length) {
    return h("div", { class: "column" }, heading("Review"), empty("You're all caught up", "Nothing is waiting for you. Changes that need your decision show up here.", h("a", { class: "button", href: link("recent") }, "See recent changes")));
  }
  const items = [...waiting, ...shares], id = (item) => item.change ?? sharingId(item);
  const current = items.find((item) => id(item) === chosen) ?? items[0];
  const step = (by) => {
    const next = items[items.indexOf(current) + by];
    if (next) go("review", id(next));
  };
  Object.assign(keys, { j: () => step(1), k: () => step(-1) });
  const row = (item) => h("a", { href: link("review", id(item)), class: item === current ? "row here" : "row", "aria-current": item === current ? "true" : null },
    h("strong", null, item.change ? title(item) : item.space),
    h("span", { class: "faint" }, item.change ? applies(item) : `${count(item.waiting.length, "claim")} from ${item.device}`));
  const list = h("div", { class: "queue" },
    waiting.length > 0 && [h("h2", null, "Waiting for you ", h("span", { class: "number" }, waiting.length), info("waiting")), waiting.map(row)],
    shares.length > 0 && [h("h2", null, "To share ", h("span", { class: "number" }, shares.length)), shares.map(row)]);
  const after = async () => {
    const next = items[items.indexOf(current) + 1] ?? items[items.indexOf(current) - 1];
    await refresh();
    if (next) history.replaceState(null, "", link("review", id(next)));
    else history.replaceState(null, "", link("review"));
    await draw();
  };
  return h("div", { class: "split" }, list, current.change ? await change(current.change, after) : toDecide(current));
}

/** What the Review page calls a device's claims that wait for a space. */
export const sharingId = (item) => `${item.device_id}-${item.space_id}`;

/** The page and headings that a claim is under in a shared space. */
const placed = (at) => [at.title, ...at.section].join(" > ");
/** Where a claim is now, if sharing it moves it or gives its page another name. */
const moved = (claim) => {
  const [{ at }] = claim.before;
  if (claim.before.length > 1 || JSON.stringify(at) === JSON.stringify(claim.at)) return "";
  return placed(at) === placed(claim.at) ? `, which is on ${at.page}` : `, which is under ${placed(at)}`;
};

/** The claims on a device that wait until they're shared with a space, all of them ticked. */
function toDecide(item) {
  const boxes = item.waiting.map((claim) => h("input", { type: "checkbox", value: claim.claim, checked: true, onchange: () => show() }));
  const ticked = () => item.waiting.filter((_, place) => boxes[place].checked);
  const decide = (body, message) => async (event) => {
    await press(event.currentTarget, () => api.changeSharing({ device: item.device_id, space: item.space_id, ...body(ticked()) }), message);
    await refresh();
    await draw();
  };
  const share = h("button", { class: "primary", onclick: decide((claims) => ({ share: Object.fromEntries(claims.map((claim) => [claim.claim, claim.sha256])) }), `Shared in ${item.space}`) });
  const keep = h("button", { onclick: decide((claims) => ({ keep: claims.map((claim) => claim.claim) }), "Kept back") }, "Don't share");
  const show = () => {
    const number = ticked().length;
    fill(share, number === 1 ? "Share" : number === item.waiting.length ? "Share all" : `Share ${number}`);
    share.disabled = keep.disabled = number === 0;
  };
  show();
  return h("article", { class: "change" },
    heading(`Share in ${item.space}?`, ["What ", item.device, " learned about pages it shares there. Every device that gets ", h("a", { href: link("shared", item.space_id) }, item.space), " would have it."]),
    h("ul", { class: "to-share" }, item.waiting.map((claim, place) => h("li", null, h("label", null, boxes[place], h("span", null,
      h("span", { class: "words" }, claim.before.length === 1 && claim.before[0].text !== claim.text ? difference(claim.before[0].text, claim.text) : inline(claim.text)),
      h("small", { class: "faint" }, placed(claim.at), claim.before.length > 0 && `, changes what's shared now${moved(claim)}`)))))),
    h("footer", { class: "actions" }, h("div", { class: "buttons" }, share, keep), h("p", { class: "faint" }, `What you don't share stays on ${item.device}, and so does whatever replaces it. You can still share it from the shared space's page.`)));
}

/** What a change is called: its summary once it's distilled, or else how its first source starts. */
export const title = (item) => item.summary ?? (item.starts || origins(item.origins));

/** Where sources came from, in a few words. */
const origins = (items) => {
  const names = [...new Set(items)].map((item) => (item.startsWith("told via ") ? arrival(item.slice(9)) : item.split("/").slice(-2).join("/")));
  return names.slice(0, 2).join(", ") + (names.length > 2 ? ` and ${names.length - 2} more` : "");
};

/** When a waiting change is applied if nobody decides. */
export function applies(item) {
  if (item.held) return "Waits until you decide";
  const moment = new Date(item.updated).getTime() + state.overview.apply_after * 1000;
  return h("span", { title: full(moment) }, `Applies automatically ${moment > Date.now() ? near(moment) : "soon"}`);
}

export async function changeView(id) {
  return h("div", { class: "column" }, await change(id, async (gone) => {
    await refresh();
    if (gone) go("home");
    else await draw();
  }));
}

/** What the models that distill are doing about a queued change: who gave up on it, and who will try it again. */
async function standing(id) {
  const { parts, read_only: readOnly } = await api.health();
  const models = parts.filter((part) => part.part === "distill" && part.status === "running");
  const failed = models.flatMap((part) => (part.state.failures ?? []).filter((item) => item.space === state.space && item.change === id).map((item) => ({ ...item, name: part.state.name, retry: part.retry.some(([space, change]) => space === state.space && change === id) })));
  return { failed, readOnly, running: models.length > 0, paused: models.length > 0 && models.every((part) => part.paused), working: models.some((part) => part.state.working?.space === state.space && part.state.working.change === id) };
}

function unfinished({ failed, readOnly, running, paused, working }) {
  const waits = readOnly ? "knowr is in read-only mode, so that happens once it's off." : "It's paused now, so that happens once you resume distilling on the Health page.";
  const stuck = failed.filter((item) => !item.retry);
  if (stuck.length) {
    return h("div", { class: "callout bad" }, stuck.map((item) => [
      h("strong", null, `${item.name} couldn't finish this`),
      h("p", null, `It ${item.tries ? `tried ${count(item.tries, "time")}` : "gave no answer knowr could use"}, finishing ${day(item.when).replace(/^(Today|Yesterday)$/, (word) => word.toLowerCase())} at ${time(item.when)}. ${troubles(item)}`),
      h("p", null, "Your sources are safe and you can search them, but they aren't claims yet. It won't try again on its own unless they change or it restarts.")]));
  }
  const [title, text] = failed.length ? ["Trying again soon", `${failed.map((item) => item.name).join(" and ")} will try this next. ${paused ? waits : ""}`]
    : working ? ["Being distilled now", "A model is turning this into claims."]
    : ["Queued", `You can search for it now, and it becomes claims once a model or an agent distills it. ${paused ? waits : running ? "There's nothing you need to do." : "No model is running right now."}`];
  return h("div", { class: working && !failed.length ? "callout" : "callout calm" }, h("strong", { class: "with-info" }, title, info("distill")), h("p", null, text));
}

/** What was wrong with a model's last answer, by how many of its parts had problems. */
function troubles({ operations, skipped, other }) {
  const parts = [operations && count(operations, "edit"), skipped && count(skipped, "note about lines it skipped", "notes about lines it skipped"), other && count(other, "other part")].filter(Boolean);
  if (!parts.length) return "";
  const list = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0];
  return `In its last answer, ${list} failed knowr's checks, so nothing was applied.`;
}

/** One change: why it waits or how it applied, what it changes with the evidence for each change, and what can be done. */
async function change(id, after) {
  const { keys } = state;
  const shown = await api.change(state.space, id);
  const sources = new Map(shown.sources.map((entry) => [entry.path, entry]));
  const listed = state.open.find((item) => item.change === id);
  const models = shown.status === "queued" ? await standing(id) : null;
  const done = shown.status === "applied" || shown.status === "undone";
  const body = h("article", { class: "detail" },
    h("header", null,
      h("p", { class: "facts" }, h("span", { class: `status ${shown.status}` }, STATUS[shown.status] ?? shown.status), h("code", null, shown.change),
        shown.applied_at && h("span", { title: full(shown.applied_at) }, `${day(shown.applied_at)} at ${time(shown.applied_at)}`),
        shown.status === "waiting" && listed && h("span", { class: "with-info" }, applies(listed), info(listed.held ? "held" : "automatic"))),
      h("h1", null, shown.summary ?? (listed ? title(listed) : "Queued"))),
    shown.status === "waiting" && shown.reasons.length > 0 && h("div", { class: "callout" }, h("strong", null, "Why it's waiting"), h("ul", null, shown.reasons.map((reason) => h("li", null, plain(reason))))),
    models && unfinished(models),
    shown.status === "undone" && h("div", { class: "callout" }, h("strong", null, `Undone ${day(shown.undone.when).replace(/^(Today|Yesterday)$/, (word) => word.toLowerCase())}`)),
    shown.pages.length > 0 && h("section", null, shown.pages.map((page) => changed(page, sources))),
    shown.notes.length > 0 && h("section", null, h("h2", null, "Left out ", info("skipped")), h("ul", { class: "notes" }, shown.notes.map((note) => h("li", null, skipped(note, sources))))),
    shown.sources.length > 0 && h("section", null, h("h2", null, shown.sources.length === 1 ? "Source " : "Sources ", info("source")), shown.sources.map((entry) => source(entry, !shown.pages.length && shown.sources.length === 1))),
    actions(shown, done, after, models, keys));
  return body;
}

const STATUS = { waiting: "Waiting for you", queued: "Queued", applied: "Applied", undone: "Undone" };
export const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1);

function plain(reason) {
  const page = reason.match(/^the rules review (\S+) \((\w+)\)$/);
  if (page) return [`Changes to ${KINDS[page[2]]?.toLowerCase() ?? page[2]} wait for you: `, h("a", { href: link("page", page[1]) }, titleOf(page[1]))];
  const replaces = reason.match(/^replaces (k\w{6}) \((\w+)\) with (\w+) text$/);
  if (replaces) return [`Replaces a claim that's ${BACKING[replaces[2]] ?? replaces[2]} with one that's ${BACKING[replaces[3]] ?? replaces[3]}: `, claimLink(replaces[1])];
  const rival = reason.match(/^a new claim disputes (k\w{6})/);
  if (rival) return ["Contradicts another claim, so knowr keeps both for now: ", claimLink(rival[1])];
  return sentence(reason).split(/(\bk[0-9a-hjkmnp-tv-z]{6}\b)/).map((part, index) => (index % 2 ? claimLink(part) : part));
}

const BACKING = { user: "added by a user", agent: "from an agent" };
const claimLink = (id) => h("button", { class: "link", onclick: (event) => { event.preventDefault(); openClaim(id, event.currentTarget); } }, h("code", null, id));

function skipped(note, sources) {
  const missed = note.match(/^Missed (\S+?)#L(\d+)-(\d+): /);
  const found = missed ?? note.match(/^Skipped (\S+?)(?:#L(\d+)-(\d+))? as (\w+)(?:: (.*))?$/);
  if (!found) return note;
  const [, path, from, to, why = "missed", more] = found;
  const text = from && sources.get(path)?.text.split("\n").slice(from - 1, to).join(" ").trim();
  return [text && h("q", null, text), text ? " " : "", h("span", { class: "faint" }, sentence(SKIPS[why] ?? why), more && `. ${more}`)];
}

function changed(page, sources) {
  const known = [...state.overview.pages, ...state.overview.archived].some((item) => item.path === page.page);
  return h("div", { class: "change-page" },
    h("header", null, known ? h("a", { href: link("page", page.page) }, page.title ?? page.page) : h("strong", null, page.title ?? page.page), page.kind && kind(page.kind), PAGE_TAGS[page.status] && h("span", { class: "tag" }, PAGE_TAGS[page.status]), h("span", { class: "path" }, page.page)),
    page.claims.map((claim) => {
      const [sign, name] = CHANGES[claim.change];
      const [was] = claim.was;
      return h("div", { class: `edit ${claim.change}` },
        h("span", { class: "sign", title: name, "aria-label": name }, sign),
        h("div", null,
          claim.section && h("p", { class: "faint" }, claim.section),
          claim.from && h("p", { class: "faint" }, "Moved from ", claim.from.endsWith(".md") ? titleOf(claim.from) : claim.from),
          h("p", { class: "words" }, claim.was.length === 1 ? difference(was, claim.text) : inline(claim.text)),
          claim.change === "merged" && h("p", { class: "faint" }, "Merged from"),
          claim.was.length > 1 && claim.was.map((text) => h("p", { class: "words" }, h("del", null, text))),
          claim.valid_from && h("p", { class: "faint" }, `True from ${full(claim.valid_from)}`, claim.valid_until && ` until ${full(claim.valid_until)}`),
          claim.reason && h("p", { class: "faint" }, plain(claim.reason)),
          claim.sources.map((item) => {
            const entry = sources.get(item.path);
            const text = entry?.text.split("\n").slice(item.from - 1, item.to).join("\n").trim();
            return quote({ ...item, channel: entry?.channel, origin: entry?.origin }, text);
          })));
    }),
    page.notes.length > 0 && h("ul", { class: "notes" }, page.notes.map((note) => h("li", null, sentence(note)))));
}

function source(entry, open) {
  return h("details", { class: "source", open },
    h("summary", null, icon("chevron"), h("span", null, origin(entry)), h("span", { class: "faint" }, [entry.origin?.path && arrival(entry.channel), entry.origin?.preset].filter(Boolean).join(", ")), entry.redacted && h("span", { class: "tag" }, "Secret hidden")),
    entry.note && h("p", null, entry.note),
    numbered(entry.text),
    h("p", { class: "faint path" }, h("a", { href: link("source", entry.path) }, entry.path)));
}

function numbered(text, from = 0, to = from, claims = []) {
  const lines = text.replace(/\n$/, "").split("\n");
  return h("div", { class: "lines" }, lines.map((line, index) => {
    const number = index + 1;
    const cited = claims.filter((claim) => claim.from <= number && number <= claim.to);
    const lit = from && from <= number && number <= to;
    return h("div", { class: lit ? "line lit" : cited.length ? "line cited" : "line", "data-reveal": lit && number === from ? "center" : null },
      h("span", { class: "at" }, number), h("span", { class: "said" }, line || " "),
      cited.filter((claim) => claim.from === number).map((claim) => h("button", { class: "link", title: claim.text, onclick: (event) => openClaim(claim.id, event.currentTarget) }, claim.id)));
  }));
}

function actions(shown, done, after, models, keys) {
  const bar = h("footer", { class: "actions" });
  const note = h("p", { class: "problem", hidden: true, role: "alert" });
  const run = (action, body, message, options) => act(() => api.decide(state.space, shown.change, action, body), message, options, action === "reject");
  const act = async (send, message, options, gone = false) => {
    bar.querySelectorAll("button").forEach((button) => (button.disabled = true));
    note.hidden = true;
    try {
      await send();
      toast(message, options);
      await after(gone);
    } catch (error) {
      bar.querySelectorAll("button").forEach((button) => (button.disabled = false));
      note.textContent = error.status === 409 ? `${error.message}. Reload the page to see it as it is now.` : error.message;
      note.hidden = false;
    }
  };
  const ask = (label, placeholder, send, danger) => {
    const field = h("textarea", { rows: "2", placeholder, "aria-label": placeholder, maxlength: state.overview.limits.reason });
    const submit = () => {
      if (field.value.trim()) send(field.value.trim());
      else field.focus();
    };
    field.addEventListener("keydown", (event) => {
      if (event.key === "Escape") plainBar();
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        submit();
      }
    });
    bar.replaceChildren(note, field, h("div", { class: "buttons" }, h("button", { class: danger ? "danger" : "primary", onclick: submit }, label), h("button", { onclick: () => plainBar() }, "Cancel")));
    field.focus();
  };
  const approve = () => run("approve", { head: shown.head }, shown.status === "waiting" ? "Approved." : "Kept without claims.", { action: "View", run: () => go("change", shown.change) });
  const reject = () => ask("Reject", "Why reject it?", (reason) => run("reject", { reason, head: shown.head }, "Rejected."), true);
  const undo = () => ask("Undo", "Why undo it?", (reason) => run("undo", { reason }, !shown.settled ? "Undone. What it replaced is back." : ["kept", "removed"].every((change) => shown.pages.some((page) => page.claims.some((claim) => claim.change === change))) ? "Undone. What it removed is back." : "Undone. The dispute is open again."), true);
  const redo = () => run("redo", { head: shown.head }, "Sent back to be distilled again.");
  const retry = () => act(() => api.retry(state.space, shown.change), "It'll be tried again.");
  const button = (name, sign, act, look, key) => h("button", { class: look, onclick: act }, icon(sign), name, key && h("kbd", null, key));
  const choice = (control, text) => h("div", null, control, h("p", { class: "faint" }, text));
  const choices = () => h("div", { class: "choices" },
    models.failed.some((item) => !item.retry) && choice(button("Try again", "redo", retry, "primary"), "Has the model start over on these sources."),
    choice(button("Keep without claims", "check", approve, "tinted"), "Files the sources as finished. You can search them, but no page changes."),
    choice(button("Reject", "close", reject, "danger", "r"), `The sources won't reach a page or a search, but git history keeps them. ${shown.sources.some((entry) => entry.channel === "vacuum") ? "Your own files aren't touched, and the vacuum can send them again." : "Nothing else changes."}`));
  const plainBar = () => {
    const buttons = shown.status === "waiting"
      ? [button("Approve", "check", approve, "primary", "a"), button("Reject", "close", reject, "danger", "r"), button("Distill again", "redo", redo, "again")]
      : shown.status === "applied" && shown.pages.length > 0 ? [button("Undo", "undo", undo, "danger")] : [];
    if (models) return bar.replaceChildren(note, choices());
    bar.replaceChildren(note, h("div", { class: "buttons" }, ...buttons,
      shown.status === "waiting" && shown.behind > 0 && h("span", { class: "faint" }, `${count(shown.behind, "other change")} made since. Approving this won't undo ${shown.behind === 1 ? "it" : "them"}.`)));
    bar.hidden = buttons.length === 0;
  };
  plainBar();
  if (!done) Object.assign(keys, { r: reject, ...(shown.status === "waiting" ? { a: approve } : {}) });
  return bar;
}

// Recent

const SPANS = [["1d", "Day"], ["7d", "Week"], ["30d", "Month"]];

export async function recentView(since = "7d") {
  const items = await api.recent(state.space, since);
  const spans = h("div", { class: "switch", role: "group", "aria-label": "How far back" }, SPANS.map(([value, name]) => h("a", { href: link("recent", value), class: value === since ? "here" : null, "aria-current": value === since ? "true" : null }, name)));
  const days = Map.groupBy(items, (item) => day(item.when));
  return h("div", { class: "column" }, heading(["Recent ", info("recent")], items.length ? count(items.length, "change") : null, spans),
    items.length === 0 && empty("No changes", "Try looking further back."),
    [...days].map(([name, group]) => h("section", { class: "day" }, h("h2", null, name), group.map((item) =>
      event(item)))));
}

/** A change that applied, with what it changed. */
/** An applied change: a defrag's by what it looked at, any other by its summary. how says how its distill run went. */
export function event(item, dated = false, how = "") {
  const idle = Boolean(item.name) && Object.keys(item.counts).length === 0;
  return h("a", { class: item.undone ? "event undone" : "event", href: link("change", item.change) },
    moment(item.when, dated),
    h("div", null,
      h("strong", null, item.name ?? item.summary ?? "Kept a source without changing any page"),
      item.name && item.summary && !/^no changes\.?$/i.test(item.summary) && h("p", null, item.summary),
      (item.sources.length > 0 || how) && h("p", { class: "faint" }, [item.sources.length > 0 && origins(item.sources), how].filter(Boolean).join(", ")),
      item.kept.map((text) => h("p", { class: "faint kept" }, "Kept: ", inline(text))),
      item.notes.map((note) => h("p", { class: "faint" }, plain(note)))),
    h("div", { class: "chips" }, idle && h("span", { class: "chip plain" }, "no changes"), item.undone && h("span", { class: "chip remove" }, "undone"), !item.undone && item.decision !== "auto" && h("span", { class: "chip plain" }, item.decision.match(/^(?:settled|archived|unarchived|erased) (by [^:]+)/)?.[1] ?? "approved"), Object.entries(item.counts).filter(([op]) => op !== "settle_dispute").map(([op, number]) => {
      const [look, one, many] = COUNTS[op] ?? ["plain", op];
      return h("span", { class: `chip ${look}` }, `${number} ${number === 1 ? one : (many ?? one)}`);
    })));
}

/** A queued change: how its source starts, where that came from, and when it arrived. */
export const arrived = (item) => h("a", { class: "event", href: link("change", item.change) },
  moment(new Date(item.arrived * 1000).toISOString(), true),
  h("div", null, h("strong", null, title(item)), h("p", { class: "faint" }, origins(item.origins))));

/** A time, under its day when asked for one other than today. */
const moment = (iso, dated) => h("time", { datetime: iso, title: full(iso) }, dated && day(iso) !== "Today" && h("span", null, short(iso)), time(iso));

// Disputes

export async function disputesView() {
  const items = await api.disputes(state.space);
  return h("div", { class: "column wide" }, heading(["Disputes ", info("dispute")], "Claims that contradict each other. Choose what to keep, or knowr settles it automatically."),
    items.length === 0 && empty("No open disputes", "Nothing knowr holds contradicts anything else right now."),
    items.map((item) => conflict(item, items)));
}

function conflict(item, items) {
  const removed = new Set();
  const total = h("span", { class: "faint", "aria-live": "polite" });
  const tally = (keep, remove) => {
    const kept = item.claims.length - removed.size;
    return kept === 0 ? `${remove} ${removed.size}` : `${keep} ${kept}` + (removed.size ? `, ${remove.toLowerCase()} ${removed.size}` : "");
  };
  const note = h("p", { class: "problem", hidden: true, role: "alert" });
  const field = h("input", { type: "text", placeholder: "Why? (optional)", "aria-label": "Why?", maxlength: state.overview.limits.reason });
  const submit = async () => {
    const controls = card.querySelectorAll("button, input");
    controls.forEach((control) => (control.disabled = true));
    note.hidden = true;
    try {
      const [keep, remove] = [false, true].map((gone) => item.claims.map((claim) => claim.id).filter((id) => removed.has(id) === gone));
      await api.settle(state.space, item.claims[0].id, { keep, remove, reason: field.value.trim() });
      toast(`Settled. ${tally("Kept", "Removed")}.`);
    } catch (error) {
      if (error.status !== 409) {
        controls.forEach((control) => (control.disabled = false));
        note.textContent = error.message;
        note.hidden = false;
        return;
      }
      toast("Nothing was settled: this dispute changed after it was shown.", { bad: true });
      await refresh();
      return draw();
    }
    await refresh();
    const shared = items.some((other) => other !== item && other.claims.some((claim) => removed.has(claim.id)));
    if (shared || document.querySelectorAll(".conflict").length < 2) await draw();
    else card.remove();
  };
  field.addEventListener("keydown", (event) => event.key === "Enter" && submit());
  const show = () => (total.textContent = tally("Keeps", "Removes"));
  const side = (claim) => {
    const pick = (gone) => {
      if (gone) removed.add(claim.id);
      else removed.delete(claim.id);
      box.classList.toggle("gone", gone);
      keep.setAttribute("aria-pressed", String(!gone));
      remove.setAttribute("aria-pressed", String(gone));
      show();
    };
    const keep = h("button", { "aria-pressed": "true", onclick: () => pick(false) }, icon("check"), "Keep");
    const remove = h("button", { class: "remove", "aria-pressed": "false", onclick: () => pick(true) }, icon("close"), "Remove");
    const box = h("div", { class: "side" },
      h("div", { class: "evidence" },
        h("button", { class: "claim", onclick: (event) => openClaim(claim.id, event.currentTarget) }, h("span", { class: "words" }, inline(claim.text))),
        h("p", { class: "facts" }, strength(claim), h("span", null, `Added ${full(claim.recorded)}`)),
        h("p", { class: "faint" }, h("a", { href: link("page", claim.page) }, titleOf(claim.page))),
        claim.sources.map((source) => quote(source, source.quote))),
      h("div", { class: "segments", role: "group", "aria-label": "Keep or remove this claim" }, keep, remove));
    return box;
  };
  const card = h("section", { class: "conflict" },
    h("p", { class: "facts" }, h("span", null, `Open since ${full(item.since)}`), h("span", { title: full(item.settles) }, `Settles automatically ${new Date(item.settles) > Date.now() ? near(item.settles) : "soon"}`)),
    h("div", { class: "sides" }, item.claims.map(side)),
    h("footer", { class: "decide" }, note, field, h("div", { class: "buttons" }, h("button", { class: "primary", onclick: submit }, icon("dispute"), "Settle"), total)));
  show();
  return card;
}

// Pages

/** Links to the rest of a page's subject: its subpages, or for a subpage, its main page. */
function around(path) {
  const { pages } = state.overview;
  const main = mainPage(path, pages);
  const beside = main ? [main] : pages.filter((page) => mainPage(page.path, pages)?.path === path);
  return beside.length > 0 && h("p", { class: "facts" }, main ? "Part of" : "Subpages", beside.map((page) => h("a", { href: link("page", page.path) }, page.title)));
}

/** A page as people read it, or with view as raw, its Markdown file. */
export async function pageView(path, view) {
  const page = await api.page(state.space, path);
  const raw = view === "raw", shares = sharing(page);
  const [last, often] = usage(usesOf(page.used.pages, page.path), page.used);
  const other = h("a", { class: "button", href: raw ? link("page", path) : link("page", path, "raw"), title: raw ? "Show the page as it reads" : "Show the page's Markdown file" }, icon(raw ? "pages" : "code"), raw ? "Page" : "Raw");
  return h("div", { class: "column" },
    h("header", { class: "heading page" }, h("div", null,
      h("p", { class: "path" }, page.path), h("h1", null, page.title),
      h("p", { class: "facts" }, h("span", { class: "with-info" }, kind(page.kind), info(page.kind)), page.is_archived && h("span", { class: "with-info" }, h("span", { class: "tag" }, "Archived"), info("archive")), page.changed && h("span", null, `Changed ${full(page.changed)}`), h("span", { class: "with-info", title: often || null }, last, info("used"))),
      around(page.path),
      page.kind === "policy" && !page.is_archived && h("p", { class: "faint" }, "Agents get these rules at the start of every session."),
      !page.is_archived && keywordRow(page)),
      h("div", { class: "controls" }, shares.button, other,
        (page.is_archived || page.sections.some((section) => section.items.some((item) => item.type === "claim"))) && archiver(page.path, page.is_archived, page.title))),
    shares.note,
    raw ? h("div", { class: "raw" }, numbered(page.raw), copier(page.raw)) : read(page));
}

/** What a page says: its sections, then its archived claims. shared is the shared space it's in, if it isn't this space's. */
export function read(page, shared) {
  return [
    page.sections.map((section) => h("section", { class: "part" },
      section.path.length > 0 && h("h2", null, section.path.slice(0, -1).map((name) => h("span", { class: "faint" }, `${name} / `)), section.path.at(-1)),
      section.items.map((item) => (item.type === "claim" ? claimRow(item, inline(item.text), shared) : prose(item.text))))),
    page.is_archived && page.archived.map((item) => claimRow(item)),
    !page.is_archived && page.archived.length > 0 && h("details", { class: "part archived" }, h("summary", null, icon("chevron"), h("h2", null, "Archived"), h("span", { class: "number" }, page.archived.length), info("archive")), page.archived.map((item) => claimRow(item)))];
}

/** A page's keywords, and the button that lets a person change them. */
function keywordRow(page) {
  const { keywords: most, keyword: longest } = state.overview.limits;
  const row = h("div", { class: "keywords", role: "group", "aria-label": "Keywords" });
  const label = () => h("span", { class: "with-info" }, "Keywords", info("keywords"));
  const show = () => fill(row, label(), page.keywords.map((word) => h("a", { class: "filter-chip", href: link("pages", new URLSearchParams({ keyword: word }).toString()), title: `Show pages with the keyword ${word}` }, word)),
    h("button", { class: "primary small only-icon", "aria-label": "Edit keywords", title: "Edit keywords", onclick: () => edit([...page.keywords]) }, icon("pencil")));
  const edit = (words) => {
    const others = [...new Set(state.overview.pages.flatMap((other) => other.keywords))].filter((word) => !words.includes(word)).sort((a, b) => a.localeCompare(b));
    const input = h("input", { class: "picker", list: "known-keywords", maxlength: longest, placeholder: "Type one, then Enter", "aria-label": "Add a keyword", autocomplete: "off", spellcheck: "false" });
    const take = () => {
      const typed = input.value.split(",").map((word) => word.trim()).filter(Boolean);
      return [...words, ...typed.filter((word) => !words.some((kept) => kept.toLowerCase() === word.toLowerCase()))];
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape") show();
      if (event.key !== "Enter" && event.key !== ",") return;
      event.preventDefault();
      if (input.value.trim()) edit(take());
      else if (event.key === "Enter") save.click();
    });
    const save = h("button", { class: "primary small", onclick: async () => {
      save.disabled = true;
      try {
        save.textContent = "Saving...";
        const saved = await api.saveKeywords(state.space, { path: page.path, keywords: take(), shown: page.keywords });
        page.keywords = saved.keywords;
        toast("Keywords saved");
        show();
        await refresh();
      } catch (error) {
        save.disabled = false;
        save.textContent = "Save";
        toast(error.message, { bad: true });
      }
    } }, "Save");
    fill(row, label(), words.map((word) => h("button", { class: "filter-chip", "aria-label": `Remove ${word}`, title: "Remove", onclick: () => edit(words.filter((kept) => kept !== word)) }, word, icon("close"))),
      words.length < most ? input : h("span", { class: "faint" }, `${most} is the most`),
      h("datalist", { id: "known-keywords" }, others.map((word) => h("option", { value: word }))), save, h("button", { class: "small", onclick: show }, "Cancel"));
    if (input.isConnected) input.focus();
  };
  show();
  return row;
}

/** A claim that opens when it's clicked. In search results, it has its text marked and its time. shared is the shared
 *  space it's in, if it isn't this space's. */
function claimRow(item, text = inline(item.text), shared) {
  return h("button", { class: ["claim", item.disputes?.length && "disputed", item.archived && "set-aside"].filter(Boolean).join(" "), onclick: (event) => openClaim(item.id, event.currentTarget, false, shared) },
    h("span", { class: "words" }, text),
    h("span", { class: "side-facts" }, item.disputes?.length > 0 && h("span", { class: "chip dispute" }, "disputed"), item.archived && item.when && h("span", { class: "chip plain" }, "archived"), item.by_meaning && h("span", { class: "chip plain", title: "Says the same thing in other words" }, "by meaning"), item.strength && strength(item), item.valid_from && h("span", null, `from ${full(item.valid_from)}`), item.when ? h("span", null, full(item.when)) : !item.valid_from && item.recorded && h("span", null, full(item.recorded))));
}

export async function sourceView(path, from, to) {
  const source = await api.source(state.space, path);
  const facts = [arrival(source.channel), source.preset].filter(Boolean).join(", ");
  return h("div", { class: "column" },
    h("header", { class: "heading page" }, h("div", null,
      h("p", { class: "path" }, source.path), h("h1", null, origin(source)),
      h("p", { class: "facts" }, h("span", null, facts), source.received && h("span", null, `Added ${full(source.received)}`), h("span", null, source.claims.length ? `Cited by ${count(source.claims.length, "claim")}` : "No claim cites it"),
        source.change && source.status === "waiting" && h("a", { href: link("review", source.change) }, "In Review"), source.change && source.status === "queued" && h("a", { href: link("change", source.change) }, "Queued")),
      source.origin && h("p", { class: "path" }, source.origin)),
      !["lint", "defrag", "check"].includes(source.channel) && h("button", { class: "small", onclick: () => openErase(source.path) }, icon("erase"), "Erase")),
    numbered(source.text, Number(from) || 0, Number(to) || Number(from) || 0, source.claims));
}

// Search

const SHOW = { claims: "Claims", queued: "Queued" };
const SINCE = { "1d": "1 day", "7d": "1 week", "30d": "1 month", "91d": "3 months", "365d": "1 year" };
let touched = null;

/** What the search is narrowed to, kept in the page's address. A search in quotes is exact too. Exact and Related are never on together. */
function searchFilters(typed, filters, { query, exact, related }) {
  const open = (name, next, text = typed) => {
    touched = name;
    go("search", text, ...(next.size ? [next.toString()] : []));
  };
  const set = (name, value, text, other) => {
    const next = new URLSearchParams(filters);
    next.delete(name);
    if (other) next.delete(other);
    if (value) next.set(name, value);
    open(name, next, text);
  };
  const choose = (name, label, any, names) => h("select", { "aria-label": label, "data-filter": name, class: filters.has(name) ? "on" : null, onchange: (event) => set(name, event.target.value) },
    h("option", { value: "" }, any), Object.entries(names).map(([value, text]) => h("option", { value, selected: filters.get(name) === value }, text)));
  const toggle = (name, text, title, on, value) => h("button", { class: "filter-chip", "data-filter": name, title, "aria-pressed": String(on), onclick: value }, text);
  const others = state.shares.spaces.filter((space) => !space.told);
  return h("div", { class: "filter-chips search-filters", role: "group", "aria-label": "Filters" },
    others.length > 0 && choose("in", "Where to look", "Everywhere", { [state.space]: `Only ${state.space}`, ...Object.fromEntries(others.map((space) => [space.id, space.name])) }),
    choose("show", "What to show", "All", SHOW), choose("kind", "Page type", "Any type", KINDS), choose("since", "Time", "Any time", SINCE),
    toggle("exact", "Exact", "Only text with exactly what you typed, in any case. Quotes do the same.", exact, () => set("exact", exact ? null : "1", exact ? query : typed, "related")),
    related && toggle("related", "Related", "Also claims that say the same thing in other words", !exact && !filters.has("related"), () => set("related", exact || filters.has("related") ? null : "0", exact ? query : typed, "exact")),
    toggle("archived", "Archived", "Also what's archived", filters.has("archived"), () => set("archived", filters.has("archived") ? null : "1")),
    filters.size > 0 && h("button", { class: "link", "data-filter": "clear", onclick: () => open("show", new URLSearchParams()) }, "Clear"));
}

export async function searchView(query = "", narrowed = "") {
  if (!query.trim()) return h("div", { class: "column" }, empty("Search", "Type a few words above."));
  const filters = new URLSearchParams(narrowed);
  const { in: where, ...wanted } = Object.fromEntries(filters);
  const others = state.shares.spaces.filter((space) => !space.told && [undefined, space.id].includes(where));
  const own = [undefined, state.space].includes(where) || others.length === 0;
  const answers = await Promise.all([own && api.search(state.space, query, wanted), ...others.map((space) => api.search(space.id, query, wanted).catch((error) => { if (where || error.status === 401) throw error; return null; }))]);
  const answer = answers.find(Boolean), mine = new Set(own ? state.shares.sharing.filter((item) => item.device === deviceOf()).flatMap((item) => item.shared.map((claim) => claim.claim)) : []);
  const results = answers.flatMap((one, place) => one ? one.results.filter((item) => place === 0 || !mine.has(item.id)).map((item) => ({ ...item, shared: place === 0 ? null : others[place - 1] })) : []);
  const found = Math.max(results.length, own && answers[0] ? answers[0].found + results.filter((item) => item.shared).length : answer.found);
  const { words, exact } = answer;
  const mark = (text) => marked(text, words, exact && answer.query);
  if (touched) {
    const name = touched;
    touched = null;
    setTimeout(() => document.querySelector(`[data-filter="${name}"]`)?.focus());
  }
  const groups = Map.groupBy(results, (item) => `${item.shared?.id ?? ""}/${item.page ?? item.source}`);
  return h("div", { class: "column" }, heading(`"${answer.query}"`, found ? (found > results.length ? `The best ${results.length} of ${count(found, "match", "matches")}` : count(found, "match", "matches")) : null),
    searchFilters(query, filters, answer),
    results.length === 0 && empty("No matches", filters.size || exact ? "Try fewer filters, or other words." : "Try other words for the same thing."),
    [...groups.values()].map((items) => [items, items[0].page ?? items[0].source, items[0].shared]).map(([items, path, shared]) => h("section", { class: "part" },
      h("h2", null, h("a", { href: shared ? link("shared", shared.id, path) : items[0].page ? link("page", path) : link("source", path, items[0].line) }, items[0].title ?? path.split("/").at(-1)), shared ? h("span", { class: "tag shared-tag" }, icon("users"), shared.name) : sharedSign(path), !items[0].page && [h("span", { class: "tag" }, "Queued"), info("distill")], !shared && state.overview.archived.some((page) => page.path === path) && h("span", { class: "tag" }, "Archived")),
      items.map((item) => (item.type === "claim" ? claimRow(item, mark(item.text), shared?.id) : h("div", { class: "found dated" }, h("span", { class: "words" }, mark(item.text.length > 400 ? item.text.slice(0, 400) + "..." : item.text)), item.when && h("span", { class: "side-facts" }, full(item.when))))))));
}
