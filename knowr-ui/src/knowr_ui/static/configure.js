// The Configuration page: every setting, by what it's about. The settings of a space are kept as they're changed until
// Save sends them together. Models and the vacuum's folders are saved one at a time.

import * as api from "./api.js";
import { confirming, link, may, refresh, renamed, state, toast } from "./app.js";
import { clientsTab } from "./clients.js";
import { copyable, guide } from "./connect.js";
import { box, count, fill, h, hostCommand, icon } from "./dom.js";
import { chooser, follow, GUIDES, distillStatus, read, searchChooser, searchProblem, searchStatus, since, starting } from "./health.js";
import { info, KINDS } from "./help.js";
import { heading, sentence } from "./views.js";

const TABS = { general: "General", clients: "Clients", vacuum: "Vacuum", distilling: "Distill", defrag: "Defrag", search: "Search", approvals: "Approvals", privacy: "Privacy", models: "Models" };

const TRUST = { imported: "Imported (least)", agent: "Agent", user: "User (most)" };
const MODES = { allow: "Keep it", approve: "Ask the sender first", redact: "Remove it" };
const RULE_ACTIONS = { "": "As set above", auto: "Apply", "auto-if-additive": "Apply if it only adds", review: "Wait for me" };
const WAIT_UNITS = { m: "minutes", h: "hours", d: "days" };
const LONG_UNITS = { d: "days", w: "weeks", y: "years" };
const LOG_UNITS = { d: "days", w: "weeks" };
const TIME_UNITS = { s: "seconds", m: "minutes", h: "hours" };
export const SHARING = { automatic: "Automatic", ask_first: "Ask first", off: "Off" };
const RUN_UNITS = { h: "hours", d: "days", w: "weeks" };

/** What a search model does, which one is chosen, and where to change it. */
function searchModel({ search }) {
  const used = search.models.find((item) => item.name === search.model);
  return [
    "Also finds claims that say the same thing in other words. Without a model, searches match words only.",
    h("span", { class: "chosen" }, "The chosen model is ", used?.name === BUILT_IN ? "the built-in one, " : used && used.name !== used.model && `${used.name}, `, h("code", null, used?.model ?? search.model), used ? ". " : ", which isn't set up. ",
      may("configuration", "models") && h("a", { href: link("configuration", "models") }, "Choose or add a model")),
  ];
}

/** What each tab shows: groups of settings, each with its label, what it does, and how it's edited. */
const SETTINGS = {
  general: [
    ["This space", [
      ["config.description", "Description", "What belongs here. Agents and the model that distills both see it.", { long: true }],
    ]],
    ["knowr", [
      ["instance.timezone", "Time zone", "For the dates and times knowr records and shows. It changes when knowr restarts. If the container sets TZ, that's used instead.", { zones: true }],
      ["instance.web_ui.sign_in_lasts", "Stay signed in for", "How long a browser stays signed in to this web UI. A change applies from its next sign-in.", { units: RUN_UNITS }],
      ["instance.cli.sign_in_lasts", "Stay signed in to the command line for", "How long knowr login lasts. Until then, any program running as you can use that sign-in. A change applies from the next one.", { units: RUN_UNITS }],
    ]],
    ["Logs", [
      ["instance.logs.keep", "Keep the access log for", "It has one line for everything knowr is asked or does: when, by which client, and the claims and pages it touched, but not what was asked or answered.", { units: LOG_UNITS }],
      ["instance.logs.debug", "Debug log", "Also keeps the text of questions, prompts, answers, and errors, except a question that holds a secret. Turn it on to look into a problem."],
      ["instance.logs.keep_debug", "Keep the debug log for", "Its files are deleted after this long, even once it's off.", { units: LOG_UNITS }],
    ]],
  ],
  search: [
    ["Answers", [
      ["instance.search.enabled", "Use a search model", searchModel],
      ["config.ask.default_budget", "Answer size", "The most an agent gets back from one search, when it doesn't ask for a size.", { unit: "tokens" }],
      ["config.ask.include_queued", "Include queued sources", "Searches also show matching lines from sources that aren't claims yet."],
    ]],
    ["Topic map", [
      ["config.map.enabled", "Topic map", "What an agent gets when it asks knowr without a question: your policy pages, and what the other pages cover."],
      ["config.map.keywords", "Automatic keywords", "How many keywords knowr works out for each page and section, besides the page's own. 0 turns them off.", { unit: "for each" }],
      ["config.map.summary", "Tell agents what's here", "Adds a line about this space to what every connected agent sees."],
    ]],
  ],
  distilling: [
    ["When it runs", [
      ["instance.distill.interval", "Check every", "How often it looks for changes to distill. If knowr-distill was started with --interval, that's used instead.", { units: TIME_UNITS }],
    ]],
    ["Limits", [
      ["config.tell.worksheet_budget", "Worksheet size", "How much text a model or an agent gets at once: the source, and the claims it could change. A larger one shows more, but needs a model that can handle it.", { unit: "tokens" }],
      ["config.tell.max_operations", "Most operations", "The most operations one answer can have.", { unit: "operations" }],
      ["config.tell.max_submissions", "Tries", "How often a model or an agent can correct an answer that fails its checks.", { unit: "tries" }],
      ["config.tell.max_claim_length", "Longest claim", "A claim over this is sent back to be shortened, which takes one of its tries.", { unit: "characters" }],
    ]],
  ],
  defrag: [
    ["When it runs", [
      ["config.defrag.enabled", "Run on its own", "Gathers what's about one subject, merges claims that say the same, and organizes big pages, when nothing else waits to be distilled. The model that distills does it, within its daily limit. You can also start it on the Health page."],
      ["config.defrag.interval", "Run every", "The least time between two runs.", { units: RUN_UNITS }],
    ]],
    ["What it looks at", [
      ["config.defrag.limit", "Most changes", "The most changes each stage of a run can start. The rest are left for the next run.", { unit: "changes" }],
      ["config.defrag.similar", "How similar", "How close in meaning two claims must be for the model to compare them, up to 1. Lower finds more, and takes longer.", { step: 0.01 }],
      ["config.defrag.page_size", "Big page", "A page with more claims than this is organized into a main page and subpages. Policy pages stay whole.", { unit: "claims" }],
    ]],
  ],
  approvals: [
    ["What applies on its own", [
      ["approvals.defaults.action", "Changes to pages", "What happens to a change when no rule below says otherwise.", { choices: { auto: "Apply", "auto-if-additive": "Apply if it only adds", review: "Wait for me" } }],
      ["config.tell.vacuum_action", "What the vacuum collects", "Whether it follows the same rules, or always waits.", { choices: { rules: "Same rules", review: "Wait for me" } }],
      ["approvals.apply_after", "Stop waiting after", "A change that has waited this long is settled without you, except rules from a project's own files.", { units: WAIT_UNITS }],
    ]],
    ["When your files change", [
      ["config.tell.deleted", "When you delete a line", "What happens to the claims that came from it, even if an agent noted the same. Undo brings removed ones back.", { choices: { remove: "Remove its claims", keep: "Keep its claims" } }],
      ["config.tell.uncollected", "When you stop collecting a folder", "What happens to claims that came only from it. Undo brings removed ones back.", { choices: { remove: "Remove its claims", keep: "Keep its claims" } }],
      ["config.check.enabled", "Check related claims", "When a claim is new or changed, the model compares it with others that are close in meaning, and takes out what's outdated."],
      ["config.check.similar", "How similar", "How close in meaning two claims must be to compare them, up to 1. Lower finds more, and takes longer.", { step: 0.01 }],
      ["config.check.same_page", "How similar on one page", "The same, for two claims on the same page, which are more often about one thing.", { step: 0.01 }],
      ["config.check.limit", "Most checks", "The most checks to start at a time. The rest follow.", { unit: "checks" }],
      ["approvals.user_files", "Files you write", "Labels of collected files that you write yourself. They win over what agents note. One on each line.", { lines: true }],
    ]],
    ["Always wait for me", [
      ["approvals.wait.conflict", "Claims that contradict another", "Otherwise the two become a dispute."],
      ["approvals.wait.stronger_claim", "Replacing a claim from a stronger source", "Reviewed is strongest, then Agent, then Imported."],
      ["approvals.wait.removal", "Removing a claim", "Unless it comes from you."],
      ["approvals.wait.merge", "Merging claims when words are lost", "Names, numbers, dates, and sources are kept either way."],
      ["approvals.wait.late_fact", "Facts older than the claim they replace", "Otherwise they're kept as an earlier version."],
      ["approvals.wait.instruction", "Lines skipped as instructions", "Text that tells an agent what to do, which isn't a fact."],
      ["approvals.wait.secret", "Lines skipped as secrets", "The secret itself never reaches a page either way."],
      ["approvals.wait.left_out", "Operations left out, or lines missed, after the last try", "Parts of an answer that never passed their checks, and lines it neither used nor skipped."],
      ["approvals.wait.truncated", "Worksheets that were too long", "When some related claims didn't fit, so the model didn't see them."],
      ["approvals.wait.project_rules", "Rules from a project's own files", "Ones that would reach other projects, on a Policy page or another project's page. These wait until you decide, however long that is."],
      ["approvals.wait.share", "Sources shared from another space", "Text sent here with knowr share."],
    ]],
    ["Rules", [
      ["approvals.rules", "Rules for some pages", "The last rule that matches a page decides for it.", { rows: "rule" }],
    ]],
    ["Disputes and dates", [
      ["approvals.disputes.lead", "Lead that settles a dispute", "How much more support one side needs to win on its own. Only matters when several users add to the space.", { unit: "ahead" }],
      ["approvals.disputes.settle_after", "Settle a dispute after", "Then the side with more support wins, or on a tie the one with the newer source. What you wrote wins over an agent's note at once.", { units: WAIT_UNITS }],
      ["approvals.disputes.lower_priority", "When a lower-priority user disagrees", "Only matters when several users add to the space.", { choices: { dispute: "Make it a dispute", replace: "Replace the claim", note: "Leave it out, with a note" } }],
      ["approvals.late_facts", "Older facts that arrive late", "What to do with a fact older than the claim it would replace.", { choices: { history: "Keep as an earlier version", dispute: "Make it a dispute" } }],
      ["approvals.undated_since", "Date of a claim without one", "What an older fact is compared with.", { choices: { source: "Its newest source's date", recorded: "The day it was recorded" } }],
      ["approvals.defaults.stale_after", "Claims go stale after", "How long without a new source before knowr lint lists a claim to check again. Rules can set their own.", { units: LONG_UNITS }],
      ["config.lint.old_after", "An open change is old after", "How long a change can stay queued or waiting before knowr lint lists it.", { units: LONG_UNITS }],
    ]],
    ["How far sources are trusted", [
      ["config.channels.ui", "What you add here", "Text from Add in this web UI.", { choices: TRUST }],
      ["config.channels.mcp", "Agents", "What connected agents tell knowr.", { choices: TRUST }],
      ["config.channels.api", "Requests over the network", "Anything sent to the API with a token.", { choices: TRUST }],
      ["config.channels.cli", "The command line", "Text from knowr tell.", { choices: TRUST }],
      ["config.channels.vacuum", "The vacuum", "Files it collects.", { choices: TRUST }],
      ["config.channels.lint", "Lint", "Fixes from knowr lint.", { choices: TRUST }],
      ["config.channels.share", "Other spaces", "Text sent with knowr share.", { choices: TRUST }],
      ["approvals.instruction_files", "Your own instruction files", "Labels of collected files that you wrote for your agents. One on each line.", { lines: true }],
    ]],
  ],
  privacy: [
    ["Shared spaces", [
      ["instance.sharing.mode", "Sharing", "How what a device knows about a project goes to the shared space with its name. Automatic asks you once for each space. With Ask first, each claim waits on the Review page. The Devices page can set it for a device in one space.", { choices: SHARING }],
    ]],
    ["Personal data", [
      ["approvals.personal_data.mode", "When text looks personal", "Email addresses, phone numbers, IP addresses, home folder paths, and .local names.", { choices: MODES }],
      ["approvals.personal_data.kinds.email", "Email addresses", null, { choices: MODES, unset: "Same as above" }],
      ["approvals.personal_data.kinds.phone", "Phone numbers", null, { choices: MODES, unset: "Same as above" }],
      ["approvals.personal_data.kinds.ip", "IP addresses", null, { choices: MODES, unset: "Same as above" }],
      ["approvals.personal_data.kinds.home_path", "Home folder paths", null, { choices: MODES, unset: "Same as above" }],
      ["approvals.personal_data.kinds.local_name", ".local names", null, { choices: MODES, unset: "Same as above" }],
      ["approvals.personal_data.allow", "Exceptions", "Text that doesn't count as personal, such as .*@example\\.com. One regular expression on each line.", { lines: true }],
    ]],
    ["Secrets", [
      ["secrets.rules", "Extra rules", "knowr already finds common keys, tokens, and passwords. Add your own formats here.", { rows: "secret" }],
      ["secrets.allow", "Exceptions", "Values that look like secrets but aren't. One regular expression on each line.", { lines: true }],
    ]],
  ],
};

/** The vacuum's times. They're in its own file, not with the other settings. */
const VACUUM = "vacuum.";
const TIMING = [
  ["vacuum.interval", "Check every", "How often it looks for new and changed files.", { units: TIME_UNITS }],
  ["vacuum.settle", "Wait until unchanged for", "So a file you're still editing isn't sent halfway.", { units: TIME_UNITS }],
];

let drafts = new Map();
let drafted = null;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const split = (text) => text.split("\n").map((line) => line.trim()).filter(Boolean);
const options = (choices, value) => Object.entries(choices).map(([key, name]) => h("option", { value: key, selected: key === value }, name));

window.addEventListener("beforeunload", (event) => { if (drafts.size) event.preventDefault(); });

// Fields

/** A number and its unit, such as 30 minutes, written as 30m. */
function duration(value, units, change, label) {
  const [, number, unit] = value?.match(/^([\d.]+)([a-z]?)$/) ?? [null, "", ""];
  const amount = h("input", { type: "number", min: "1", value: number, "aria-label": `${label}, how many` });
  const which = h("select", { "aria-label": `${label}, in` }, options(units, unit || Object.keys(units)[0]));
  const tell = () => change(amount.value === "" ? null : `${amount.value}${which.value}`);
  amount.addEventListener("input", tell);
  which.addEventListener("change", tell);
  return h("div", { class: "quantity" }, amount, which);
}

const RULES = {
  rule: {
    add: "Add a rule",
    fresh: { kind: "status", action: "review" },
    draw: (rule, change) => {
      const set = (key, value) => change(Object.fromEntries(Object.entries({ ...rule, [key]: value }).filter(([, item]) => item !== "" && item !== null && item.length !== 0)));
      const one = (value) => (Array.isArray(value) && value.length === 1 ? value[0] : value);
      const kinds = [rule.kind ?? []].flat();
      return [
        h("div", { class: "cell" }, h("span", null, "Pages for"), h("div", { class: "filter-chips" }, Object.entries(KINDS).map(([kind, name]) =>
          h("button", { type: "button", class: "filter-chip", "aria-pressed": String(kinds.includes(kind)), onclick: () => set("kind", one(kinds.includes(kind) ? kinds.filter((item) => item !== kind) : [...kinds, kind])) }, name)))),
        h("label", { class: "cell" }, h("span", null, "Paths"), h("input", { value: [rule.path ?? []].flat().join(", "), placeholder: "Any, or pages/status/**", onchange: (event) => set("path", one(event.target.value.split(",").map((item) => item.trim()).filter(Boolean))) })),
        h("label", { class: "cell" }, h("span", null, "Changes"), h("select", { onchange: (event) => set("action", event.target.value) }, options(RULE_ACTIONS, rule.action ?? ""))),
        h("div", { class: "cell" }, h("span", null, "Go stale after"), duration(rule.stale_after, LONG_UNITS, (value) => set("stale_after", value), "Go stale after")),
      ];
    },
  },
  secret: {
    add: "Add a rule",
    fresh: { id: "", name: "", pattern: "" },
    draw: (rule, change) => {
      const set = (key, value) => change(Object.fromEntries(Object.entries({ ...rule, [key]: value }).filter(([item, held]) => ["id", "name", "pattern"].includes(item) || (held !== "" && held !== null && held.length !== 0))));
      const text = (key, name, note, long) => h("label", { class: long ? "cell long" : "cell" }, h("span", null, name), h("input", { value: rule[key] ?? "", placeholder: note, spellcheck: "false", onchange: (event) => set(key, event.target.value.trim()) }));
      const list = (key, name, note) => h("label", { class: "cell" }, h("span", null, name), h("input", { value: (rule[key] ?? []).join(", "), placeholder: note, spellcheck: "false", onchange: (event) => set(key, event.target.value.split(",").map((item) => item.trim()).filter(Boolean)) }));
      return [
        text("id", "ID", "acme.build-token"), text("name", "Name", "Acme build token"), text("pattern", "Pattern", "acme_[a-z0-9]{32}", true),
        list("keywords", "Only near words", "Optional"), list("examples", "Examples", "Optional"),
        h("label", { class: "cell" }, h("span", null, "Confidence"), h("select", { onchange: (event) => set("confidence", event.target.value) }, options({ "": "Default", low: "Low", medium: "Medium", high: "High" }, rule.confidence ?? ""))),
        h("label", { class: "cell" }, h("span", null, "Least randomness"), h("input", { type: "number", min: "0", max: "8", step: "0.1", value: rule.min_entropy ?? "", placeholder: "0 to 8, optional", onchange: (event) => set("min_entropy", event.target.value === "" ? null : Number(event.target.value)) })),
      ];
    },
  },
};

/** A list of rules, each edited in place, moved, or removed. */
function rows(kind, value, change) {
  const { add, fresh, draw } = RULES[kind];
  const box = h("div", { class: "rules" });
  const show = (list) => {
    const update = (next) => {
      change(next);
      show(next);
    };
    fill(box,
      list.map((rule, index) => h("div", { class: "rule" },
        h("div", { class: "parts" }, draw(rule, (next) => update(list.with(index, next)))),
        h("div", { class: "controls" },
          kind === "rule" && index > 0 && h("button", { type: "button", onclick: () => update(list.with(index, list[index - 1]).with(index - 1, rule)) }, "Move up"),
          h("button", { type: "button", class: "danger", onclick: () => update(list.toSpliced(index, 1)) }, "Remove")))),
      h("button", { type: "button", class: "tinted", onclick: () => {
        update([...list, structuredClone(fresh)]);
        [...box.querySelectorAll(".rule")].at(-1).querySelector("input").focus();
      } }, icon("plus"), add));
  };
  show(value);
  return box;
}

/** The field for one setting. */
function field(key, label, setting, extra, value, change) {
  const named = { id: key, "aria-describedby": `${key}-note ${key}-default` };
  if (extra.rows) return rows(extra.rows, value, change);
  if (extra.units) return duration(value, extra.units, change, label);
  if (extra.lines) return h("textarea", { ...named, rows: Math.max(2, value.length + 1), spellcheck: "false", oninput: (event) => change(split(event.target.value)) }, value.join("\n"));
  if (extra.long) return h("textarea", { ...named, rows: 3, oninput: (event) => change(event.target.value.replace(/\s+/g, " ").trim()) }, value);
  if (setting.type === "boolean") return h("input", { ...named, type: "checkbox", role: "switch", checked: value, onchange: (event) => change(event.target.checked) });
  if (setting.type === "choice") {
    return h("select", { ...named, onchange: (event) => change(event.target.value || null) },
      extra.unset && h("option", { value: "", selected: value === null }, extra.unset),
      setting.choices.map((choice) => h("option", { value: choice, selected: choice === value }, extra.choices[choice])));
  }
  if (setting.type === "integer" || setting.type === "number") {
    return h("div", { class: "quantity" }, h("input", { ...named, type: "number", min: setting.minimum, max: setting.maximum, step: extra.step, value, oninput: (event) => change(event.target.value === "" ? null : Number(event.target.value)) }), extra.unit && h("span", null, extra.unit));
  }
  return h("input", { ...named, value: value ?? "", list: extra.zones ? "zones" : null, placeholder: extra.zones ? "UTC" : null, spellcheck: "false", oninput: (event) => change(event.target.value.trim() || null) });
}

/** A setting's default in words. */
function shownDefault({ default: value }, extra) {
  if (value === null) return extra.unset ?? (extra.zones ? "UTC" : "none");
  if (typeof value === "boolean") return value ? "on" : "off";
  if (value.length === 0) return "none";
  if (Array.isArray(value)) return value.join(", ");
  if (extra.choices) return extra.choices[value];
  if (extra.units) return `${parseInt(value, 10)} ${extra.units[value.at(-1)]}`.replace(/^(1 .*)s$/, "$1");
  return value.toLocaleString();
}

const valueOf = (key, setting) => (drafts.has(key) ? drafts.get(key) : setting.value);

/** Keeps a setting's new value until it's saved, or forgets it when it's the saved one. */
function draft(key, setting, value) {
  if (same(value, setting.value)) drafts.delete(key);
  else drafts.set(key, value);
}

/** One setting: its name, what it does, its field, and its default. */
function row(settings, [key, label, text, extra = {}], changed) {
  const setting = settings[key];
  const group = extra.rows || extra.units;
  const box = h("div", { class: `setting${extra.rows || extra.long || extra.lines ? " tall" : ""}` });
  const mark = () => box.classList.toggle("changed", drafts.has(key));
  const put = (value) => {
    draft(key, setting, value);
    mark();
    changed();
  };
  fill(box,
    h("div", null, h(group ? "strong" : "label", { for: group ? null : key, title: key.replace(/^\w+\./, "") }, label), h("p", { id: `${key}-note` }, text)),
    h("div", { class: "value" }, field(key, label, setting, extra, valueOf(key, setting), put), h("small", { id: `${key}-default` }, `Default: ${shownDefault(setting, extra)}`)));
  mark();
  return box;
}

/** Puts every setting on a page back to its default, as changes to save. */
function resetting(settings, reload) {
  const button = h("button", { onclick: () => {
    for (const [key, setting] of Object.entries(settings())) draft(key, setting, setting.default);
    return reload();
  } }, "Reset to defaults");
  const draw = () => {
    const shown = Object.entries(settings());
    button.hidden = shown.length === 0;
    button.disabled = shown.every(([key, setting]) => same(valueOf(key, setting), setting.default));
  };
  draw();
  return [button, draw];
}

/** Where unsaved changes wait, what a save would loosen, and what went wrong with it. */
function saving(found, reload) {
  const bar = h("div", { class: "saving", role: "region", "aria-label": "Unsaved changes", hidden: true });
  const draw = (confirm, problem) => {
    bar.hidden = drafts.size === 0;
    if (bar.hidden) return;
    const save = async (event) => {
      event.currentTarget.disabled = true;
      try {
        const versions = Object.fromEntries(Object.entries(found.files).map(([name, file]) => [name, file.version]));
        const zone = drafts.has("instance.timezone");
        const times = [...drafts].filter(([key]) => key.startsWith(VACUUM));
        const settings = [...drafts].filter(([key]) => !key.startsWith(VACUUM));
        if (settings.length) await api.saveSettings(state.space, { settings: Object.fromEntries(settings), versions, confirm: Boolean(confirm) });
        for (const [key] of settings) drafts.delete(key);
        if (times.length) {
          const { watch, version } = await api.vacuum();
          await api.saveVacuum({ watch: { ...watch, ...Object.fromEntries(times.map(([key, value]) => [key.slice(VACUUM.length), value])) }, version });
        }
        drafts.clear();
        toast(zone ? "Saved. The time zone changes when knowr restarts." : "Saved");
        await refresh();
        await reload();
      } catch (error) {
        draw(error.data?.confirm, error.data?.confirm ? null : error.message);
      }
    };
    fill(bar, h("div", { class: "saving-box" },
      h("div", null, h("strong", null, confirm ? "This loosens a check" : count(drafts.size, "unsaved change")),
        confirm && h("ul", null, confirm.map((line) => h("li", null, line))), problem && h("p", { class: "problem", role: "alert" }, problem)),
      h("div", { class: "controls" },
        h("button", { onclick: async () => { drafts.clear(); await reload(); } }, "Discard"),
        h("button", { class: "primary", onclick: save }, confirm ? "Save anyway" : "Save"))));
  };
  draw();
  return [bar, () => draw()];
}

// The server

/** A button that asks once more before it does something, and again if the answer says what has to be confirmed. */
export function asking(name, look, question, yes, run) {
  const box = h("div", { class: "controls" });
  const ask = (words, answer, confirm) => { fill(box, h("span", null, words), h("button", { class: look, onclick: (event) => go(event, confirm) }, answer), h("button", { onclick: first }, "Cancel")); box.querySelector("button").focus(); };
  const first = () => fill(box, h("button", { class: look, onclick: () => ask(question, yes, false) }, name));
  const go = async (event, confirm) => {
    event.currentTarget.disabled = true;
    try {
      await run(box, confirm);
    } catch (error) {
      if (error.data?.confirm) return ask(error.data.confirm.join(" "), `${yes} anyway`, true);
      toast(error.message, { bad: true });
    }
    if (box.isConnected) first();
  };
  first();
  return box;
}

/** Restarts knowr, and waits until it answers again. */
async function restart(box) {
  const { started } = await api.health();
  await api.restart();
  fill(box, h("span", { role: "status" }, "Restarting..."));
  for (const until = Date.now() + 60000; Date.now() < until;) {
    await new Promise((done) => setTimeout(done, 500));
    const now = await api.health().catch((error) => { if (error.status === 401) throw error; });
    if (now && now.started !== started) {
      toast("knowr restarted");
      return dispatchEvent(new HashChangeEvent("hashchange"));
    }
  }
  throw new Error("knowr hasn't answered for a minute. Check its container's log.");
}

const server = (health) => box("Server", {},
  h("div", { class: "setting" }, h("div", null, h("strong", null, "Restart knowr"), h("p", null, `Version ${health.version}, running for `, since(health.started), ". A restart takes a few seconds. Agents can't use knowr until it's back.")),
    asking("Restart", "again", "Restart now?", "Restart", restart)),
);

/** The open space's name, and a way to change it. */
function thisSpace() {
  const { id } = state.spaces.find((space) => space.name === state.space);
  const place = h("div");
  const close = () => fill(place);
  const open = () => {
    const name = h("input", { id: "space-name", value: state.space, required: true, maxlength: "32", autocomplete: "off", spellcheck: "false" });
    const problem = h("p", { class: "problem", role: "alert" });
    const submit = async (event) => {
      event.preventDefault();
      if (name.value.trim() === state.space) return close();
      try {
        const now = await confirming((confirm) => api.renameSpace(state.space, name.value.trim(), confirm), "Rename");
        if (!now) return;
        drafted = now.name;
        await renamed(now.name);
        toast(`Renamed ${now.before} to ${now.name}`);
      } catch (error) {
        fill(problem, `${sentence(error.message)}.`);
      }
    };
    fill(place, h("form", { class: "sign-in", onsubmit: submit }, h("label", null, h("span", null, "New name"), name), h("div", { class: "controls" }, h("button", { class: "primary" }, "Rename"), h("button", { type: "button", onclick: close }, "Cancel")), problem));
    name.select();
  };
  return [
    h("div", { class: "setting" }, h("div", null, h("strong", null, "Name"), h("p", null, h("strong", null, state.space), ". Renaming keeps its ID, ", h("code", null, id), ", and who can use it. Links with the old name stop working.")), h("button", { onclick: open }, "Rename")), place,
  ];
}

// Models

const LOCAL_ADDRESS = "http://host.docker.internal:11434/v1";
const BUILT_IN = "built-in";
const TOOLS = { "claude-code": "Claude Code" };
const written = (settings) => Object.entries(settings ?? {}).map(([key, value]) => `${key}: ${value}`).join("\n");
const typed = (text) => ({ true: true, false: false, null: null })[text] ?? (text === "null" ? null : /^-?\d+(\.\d+)?$/.test(text) ? Number(text) : text);

/** The end of a form: what a save would mean, what went wrong, and its buttons. */
function submitting(close, send) {
  const said = h("div", { role: "alert" });
  const save = h("button", { type: "button", class: "primary" }, "Save");
  let confirm = false;
  save.addEventListener("click", async () => {
    save.disabled = true;
    try {
      await send(confirm);
      close();
    } catch (error) {
      confirm = Boolean(error.data?.confirm);
      fill(said, confirm ? h("ul", { class: "warned" }, error.data.confirm.map((line) => h("li", null, line))) : h("p", { class: "problem" }, error.message));
      save.textContent = confirm ? "Save anyway" : "Save";
    }
    save.disabled = false;
  });
  const reset = () => {
    if (!confirm) return;
    confirm = false;
    fill(said);
    save.textContent = "Save";
  };
  return [h("div", { class: "ending" }, said, h("div", { class: "controls" }, h("button", { type: "button", onclick: close }, "Cancel"), save)), reset];
}

const part = (label, note, input, long) => h("label", { class: long ? "cell long" : "cell" }, h("span", null, label), input, note && h("small", null, note));

function modelForm(found, item, close, done, automatic) {
  const entry = item?.entry ?? { adapter: "openai", url: LOCAL_ADDRESS };
  const program = entry.adapter === "command";
  const field = (props) => h("input", { spellcheck: "false", autocomplete: "off", ...props });
  const name = field({ value: item?.name ?? "", placeholder: "glimmer", disabled: Boolean(item) });
  const adapter = h("select", null, options({ openai: "A server: Ollama, LM Studio, or a hosted API", ...Object.fromEntries(found.tools.map((tool) => [tool, `${TOOLS[tool] ?? tool}, through the runner`])) }, entry.adapter));
  const url = field({ value: entry.url ?? LOCAL_ADDRESS, placeholder: LOCAL_ADDRESS });
  const model = field({ value: entry.model ?? "", placeholder: "muse-glimmer-1.5:30b" });
  const key = h("select", null, h("option", { value: "" }, "None"), [...new Set([...found.keys, entry.api_key_file].filter(Boolean))].map((file) => h("option", { value: file, selected: file === entry.api_key_file }, file)));
  const limit = field({ type: "number", min: "1", value: entry.daily_limit ?? "", placeholder: "No limit" });
  const timeout = field({ type: "number", min: "1", value: entry.timeout ?? "", placeholder: "Default" });
  const tokens = field({ type: "number", min: "256", value: entry.max_tokens ?? "", placeholder: "16384" });
  const description = field({ value: entry.description ?? "", placeholder: "Optional" });
  const settings = h("textarea", { rows: 4, spellcheck: "false", placeholder: "temperature: 0\nkeep_alive: 10m" }, item ? written(entry.settings) : "temperature: 0");
  const number = (input) => (input.value === "" ? null : Number(input.value));
  const builtIn = entry.adapter === BUILT_IN;
  const use = h("select", { disabled: Boolean(item) }, options({ distill: "Distilling sources into claims", search: "Searching by meaning" }, item?.use ?? "distill"));
  const searches = () => use.value === "search";
  const share = (value, usual) => field({ type: "number", min: "0", max: "1", step: "0.01", value: value ?? "", placeholder: usual === undefined ? "Automatic" : `Automatic (${usual.toFixed(2)})` });
  const cutoff = share(entry.cutoff, automatic?.[0]);
  const notes = share(entry.notes_cutoff, automatic?.[1]);
  const [beforeSearch, beforeClaim] = [entry.query_prefix, entry.passage_prefix].map((text) => field({ value: text ?? "", placeholder: "Optional" }));
  const parts = h("div", { class: "parts" });
  const drawSearch = () => fill(parts, !builtIn && [
    part("Name", "Lowercase letters, digits, dots, and dashes.", name), part("Used for", null, use),
    part("Address", "A server with an OpenAI-compatible embeddings API, such as Ollama. host.docker.internal is this computer, seen from the container.", url), part("Model", "An embedding model, not a chat model.", model),
    part("Key", "A file in the data folder whose name ends in .key.", key), part("Seconds to wait for an answer", null, timeout),
    part("Text before each search", "Some models need it, such as \"query: \", with the space. The model's page says so.", beforeSearch), part("Text before each claim", "Such as \"passage: \", with the space.", beforeClaim)],
    part("Description", null, description), !builtIn && part("Request settings", "Sent with every request, such as dimensions: 512. One on each line.", settings, true),
    part("Search cutoff", "0 to 1, for searches.", cutoff), part("Notes cutoff", "0 to 1, for the notes hooks add to prompts.", notes),
    h("p", { class: "cell long" }, "Careful with the cutoffs: too low shows claims that have nothing to do with the search, and too high hides ones that do. Each model has its own scale, so knowr works out both for you when they're empty."));
  const draw = () => {
    settings.placeholder = searches() ? "dimensions: 512" : "temperature: 0\nkeep_alive: 10m";
    model.placeholder = searches() ? "embedding-model" : "muse-glimmer-1.5:30b";
    timeout.placeholder = searches() ? "30" : "Default";
    if (searches()) return drawSearch();
    const api = !program && adapter.value === "openai";
    fill(parts, part("Name", "Lowercase letters, digits, dots, and dashes.", name), part("Used for", null, use), !program && part("Runs on", null, adapter),
      api && part("Address", "host.docker.internal is this computer, seen from the container.", url), !program && part("Model", null, model),
      api && part("Key", "A file in the data folder whose name ends in .key.", key),
      part("Most requests a day", null, limit), part("Seconds to wait for an answer", null, timeout), (api || program) && part("Longest answer, in tokens", null, tokens),
      part("Description", null, description), api && part("Request settings", "Sent with every request. One on each line.", settings, true));
  };
  adapter.addEventListener("change", draw);
  use.addEventListener("change", () => {
    if (!item) settings.value = searches() ? "" : "temperature: 0";
    draw();
  });
  draw();
  const [ending, reset] = submitting(close, async (confirm) => {
    const common = { timeout: number(timeout), daily_limit: number(limit), description: description.value.trim() || null };
    const lines = split(settings.value).map((line) => line.split(/:\s*(.*)/s));
    if (lines.some(([, value]) => value === undefined)) throw new Error("Write each request setting as name: value.");
    const server = { url: url.value.trim(), api_key_file: key.value || null, max_tokens: number(tokens), settings: lines.length ? Object.fromEntries(lines.map(([setting, value]) => [setting.trim(), typed(value.trim())])) : null };
    const cleared = item ? { url: null, api_key_file: null, max_tokens: null, settings: null } : {};
    const search = { description: common.description, cutoff: number(cutoff), notes_cutoff: number(notes) };
    const { max_tokens: unused, ...asked } = server;
    const values = builtIn ? { adapter: BUILT_IN, ...search } : searches() ? { adapter: "embeddings", model: model.value.trim(), timeout: number(timeout), ...search, ...asked, query_prefix: beforeSearch.value || null, passage_prefix: beforeClaim.value || null } : program ? { ...common, max_tokens: number(tokens) } : { adapter: adapter.value, model: model.value.trim(), ...common, ...(adapter.value === "openai" ? server : cleared) };
    if (!name.value.trim()) throw new Error("Give the model a name.");
    await done(await api.saveModel(name.value.trim(), { entry: values, version: found.version, confirm }), `Saved ${builtIn ? "the built-in model" : name.value.trim()}`);
  });
  const form = h("form", { class: "editor", onsubmit: (event) => event.preventDefault(), oninput: reset }, h("h3", null, item ? `Change ${builtIn ? "the built-in model" : item.name}` : "Add a model"),
    program && h("p", { class: "none" }, "This model runs a program, which can only be changed in models.yaml."), parts, ending);
  return form;
}

/** What a model is chosen for. */
const chosen = (use) => h("span", { class: "pill on" }, icon("check"), use);

async function modelsTab() {
  let [found, health] = await Promise.all([api.models(), read()]);
  let editing = null;
  const choosing = h("div");
  const list = h("div");
  const distills = h("div", { class: "status-row" });
  const searches = h("div", { class: "status-row" });
  let drawn = null;
  const drawChoice = (force) => {
    const key = JSON.stringify([health.distilling, health.parts.filter((item) => item.part === "distill").map((item) => [item.status, item.paused, item.restarting, Boolean(item.state.working)])]);
    if (!force && key === drawn) return;
    fill(distills, distillStatus(health, update));
    fill(choosing, health.distilling.models.length ? chooser(health, () => drawChoice(true), update, { reasons: false }) : h("p", { class: "none" }, "No model distills yet, so agents do. To have a model do it without them, add one below."), starting(health));
    drawn = key;
  };
  const finding = h("div");
  let shown = null;
  const drawFinder = (force) => {
    const key = JSON.stringify([health.search.model, health.search.models, health.search.enabled, health.search.status, health.search.problem]);
    if (!force && key === shown) return;
    const { status } = health.search;
    fill(searches, searchStatus(health));
    fill(finding, searchChooser(health, () => drawFinder(true), update),
      status === "off" && h("p", { class: "now" }, "Search doesn't use a model now, so this choice waits until you turn on ", h("a", { href: link("configuration", "search") }, "Use a search model"), "."),
      searchProblem(health.search));
    shown = key;
  };
  const update = async () => {
    const used = ({ distilling, search }) => [distilling.model, search.model].join();
    const before = used(health);
    health = await read();
    if (used(health) !== before) {
      found = await api.models();
      if (editing === null) draw();
    }
    drawChoice();
    drawFinder();
  };
  const done = async (next, message) => {
    found = next;
    editing = null;
    toast(message);
    draw();
    await update();
  };
  const close = () => {
    editing = null;
    draw();
  };
  const add = h("div", { class: "controls" }, h("button", { class: "tinted", onclick: () => { editing = ""; draw(); } }, icon("plus"), "Add a model"));
  const draw = () => {
    add.hidden = editing === "";
    fill(list, editing === "" && modelForm(found, null, close, done), found.models.map((item) => editing === item.name ? modelForm(found, item, close, done, item.name === health.search.model ? health.search.automatic : null) : h("div", { class: "entry" },
      h("div", null, h("div", { class: "named" }, h("strong", null, item.name === BUILT_IN ? "Built in" : item.name), item.name === found.chosen && chosen("Distills"), item.name === found.searches && chosen(health.search.enabled ? "Searches" : "Searches, when on"), item.leaves && h("span", { class: "pill" }, "May send data remotely")),
        h("p", null, item.name === BUILT_IN ? [h("code", null, health.search.models.find((one) => one.name === BUILT_IN)?.model), ", for search"] : item.entry.adapter === "command" ? `Runs ${item.entry.command[0]}` : [h("code", null, item.entry.model), item.entry.url ? `, for ${item.use === "search" ? "search" : "distilling"}` : `, through ${TOOLS[item.entry.adapter] ?? item.entry.adapter}`],
          item.entry.daily_limit && `, at most ${count(item.entry.daily_limit, "request")} a day`),
        item.entry.description && h("p", null, item.entry.description), item.problem && h("p", { class: "problem" }, `Can't ${item.use} yet: ${item.problem}.`)),
      h("div", { class: "controls" },
        item.name !== found.chosen && item.name !== found.searches && item.name !== BUILT_IN && asking("Remove", "danger", `Remove ${item.name}?`, "Remove", async () => done(await api.removeModel(item.name, found.version), `Removed ${item.name}`)),
        h("button", { "aria-label": `Edit ${item.name}`, onclick: () => { editing = item.name; draw(); } }, "Edit")))));
  };
  draw();
  drawChoice();
  drawFinder();
  return [[
    box(["Distill ", info("distilling")], { beside: [distills, guide(...GUIDES.distilling)] }, choosing),
    box(["Search ", info("searching")], { beside: [searches, guide(...GUIDES.searching)] }, finding),
    box("Models", { beside: [add, guide("distill.md", "How models distill, and setting one up")] }, list),
  ], update];
}

// The vacuum

const PRESETS = { "claude-code": "Claude Code", codex: "Codex", agy: "agy", projects: "Project files" };
const ORDER = Object.keys(PRESETS);
const OPTIONS = { rollout_summaries: "Session summaries", new_projects: "New projects on their own" };
const ABOUT_OPTIONS = { new_projects: "Finds a new project's memory without starting the vacuum again. The vacuum can then see all of ~/.claude/projects, transcripts too, but has no network and still reads only the files below." };

/** What a type of folder reads, straight from its preset. */
const reads = (preset) => h("div", { class: "cell long" }, h("span", null, "What it reads"),
  h("table", { class: "reads" }, h("tbody", null, preset.reads.map((item) => h("tr", null, h("td", null, h("code", null, item.path)), h("td", null, item.about, item.option && `, if ${OPTIONS[item.option] ?? item.option} is on`))))),
  h("small", null, preset.projects ? "In each project. Nothing else there is read." : "Nothing else there is read."));

function folderForm(found, item, index, close, save) {
  const known = [...found.presets].sort((a, b) => ORDER.indexOf(a.name) - ORDER.indexOf(b.name));
  const entry = item ?? { preset: known[0].name };
  const field = (props) => h("input", { spellcheck: "false", autocomplete: "off", ...props });
  const name = field({ value: entry.name ?? "", placeholder: "notes" });
  const preset = h("select", null, options({ ...Object.fromEntries(known.map((one) => [one.name, one.projects ? PRESETS[one.name] : `${PRESETS[one.name] ?? one.name}'s memory`])), "": "Other files" }, entry.preset ?? ""));
  const path = field({ value: entry.path ?? "" });
  const include = field({ value: (entry.include ?? []).join(", "), placeholder: "**/*.md" });
  const exclude = field({ value: (entry.exclude ?? []).join(", "), placeholder: "Optional" });
  const kind = field({ value: entry.kind ?? "", placeholder: "Optional, such as reference" });
  const spaces = h("textarea", { rows: 2, spellcheck: "false", placeholder: "user: CLAUDE.md, rules/**" }, Object.entries(entry.spaces ?? {}).map(([space, globs]) => `${space}: ${globs.join(", ")}`).join("\n"));
  const lines = (key, placeholder) => h("textarea", { rows: 2, spellcheck: "false", placeholder }, (entry[key] ?? []).join("\n"));
  const [find, projects, owners, mine, notMine] = [lines("find", "~/Code"), lines("projects", "~/Work/orchard"), lines("owners", "github.com/rowan"), lines("mine", "Optional"), lines("not_mine", "Optional")];
  const enabled = new Set(entry.enable ?? []);
  const parts = h("div", { class: "parts" });
  const draw = () => {
    const chosen = found.presets.find((one) => one.name === preset.value);
    path.placeholder = chosen?.path ?? "~/notes";
    name.placeholder = chosen?.name ?? "notes";
    fill(parts, part("Collects", null, preset), part("Name", "Lowercase letters, digits, and dashes.", name),
      chosen?.projects ? [
        part("Folders that hold your projects", "Each folder in one of these is a project, and new ones are found on their own. The vacuum can see everything in them, but has no network and reads only the files below. One on each line.", find, true),
        part("Your repositories", "Whose repositories are yours. knowr asks about a project from anyone else's before it reads it. One on each line.", owners, true),
        part("Single projects", "Project folders somewhere else. The vacuum sees only the files below in these. List only ones whose files you trust. One on each line.", projects, true),
        part("Also yours", "Projects from someone else's repository that count as yours.", mine, true), part("Leave out", "Projects to never read.", notMine, true),
      ] : part("Folder", chosen ? "Leave it empty for the usual place." : "A folder on this computer, in full or starting with ~/.", path),
      !chosen && part("Files", "Patterns, separated by commas.", include), part(chosen?.projects ? "Leave out files" : "Leave out", "Patterns, separated by commas.", exclude), !chosen && part("What they're for", "A hint for the model.", kind),
      (state.spaces.length > 1 || entry.spaces) && part("Files for other spaces", "A space's name, or user for your own, then a colon and patterns, separated by commas. One space on each line. A file goes to the first that matches, and the rest go to the vacuum's space.", spaces, true),
      chosen?.options.map((option) => h("label", { class: ABOUT_OPTIONS[option] ? "cell check long" : "cell check" }, h("input", { type: "checkbox", role: "switch", checked: enabled.has(option), onchange: (event) => enabled[event.target.checked ? "add" : "delete"](option) }), h("div", null, h("span", null, OPTIONS[option] ?? option), ABOUT_OPTIONS[option] && h("small", null, ABOUT_OPTIONS[option])))),
      chosen && reads(chosen));
  };
  preset.addEventListener("change", draw);
  draw();
  const parted = (text) => text.split(",").map((one) => one.trim()).filter(Boolean);
  const list = (input) => parted(input.value);
  const given = () => split(spaces.value).map((line) => {
    const [space, globs = ""] = line.split(/:(.*)/s);
    if (!space.trim() || !parted(globs).length) throw new Error(`Write a space, a colon, and patterns, such as user: CLAUDE.md. This line isn't like that: ${line}`);
    return [space.trim(), parted(globs)];
  });
  const [ending, reset] = submitting(close, async (confirm) => {
    const chosen = found.presets.find((one) => one.name === preset.value);
    const wanted = {
      name: name.value.trim() || chosen?.name, preset: chosen?.name, path: chosen?.projects ? "" : path.value.trim().replace(/(.)\/+$/, "$1"), enable: chosen ? [...enabled].filter((option) => chosen.options.includes(option)) : [],
      ...Object.fromEntries(Object.entries({ find, projects, owners, mine, not_mine: notMine }).map(([key, field]) => [key, chosen?.projects ? split(field.value).map((line) => line.replace(/(.)\/+$/, "$1")) : []])), include: chosen ? [] : list(include).length ? list(include) : ["**/*.md"], exclude: list(exclude), kind: chosen ? "" : kind.value.trim(),
    };
    if (!wanted.name) throw new Error("Give the folder a name.");
    if (chosen?.projects && !wanted.find.length && !wanted.projects.length) throw new Error("Name a folder that holds your projects, or a single project.");
    if (!wanted.find.length) wanted.owners = wanted.mine = wanted.not_mine = [];
    const others = given();
    if (new Set(others.map(([space]) => space)).size < others.length) throw new Error("Name each space once.");
    const folder = { ...Object.fromEntries(Object.entries(wanted).filter(([, value]) => value?.length)), ...(others.length ? { spaces: Object.fromEntries(others) } : {}) };
    await save({ folders: item ? found.folders.with(index, folder) : [...found.folders, folder] }, `Saved ${folder.name}`, confirm);
  });
  return h("form", { class: "editor", oninput: reset, onsubmit: (event) => event.preventDefault() }, h("h3", null, item ? `Change ${item.name}` : "Add a folder"), parts, ending);
}

async function vacuumTab(changed) {
  let [found, health] = await Promise.all([api.vacuum(), read()]);
  let editing = null;
  const list = h("div");
  const asked = h("div");
  const times = h("div");
  const command = h("div");
  const running = () => health.parts.find((item) => item.part === "vacuum" && item.status === "running" && item.state.file);
  let told = null;
  const drawCommand = () => {
    const now = running();
    const missing = now?.state.folders.filter((folder) => folder.problem?.endsWith("isn't mounted yet")).map((folder) => folder.name) ?? [];
    const settling = now && now.state.file !== found.version;
    // One that was started for other files starts with those again, unless it's told to use the list.
    const other = !now && health.parts.some((item) => item.part === "vacuum" && item.status === "running");
    const key = JSON.stringify([Boolean(now), other, missing, settling, found.folders.length]);
    if (key === told) return;
    told = key;
    fill(command, found.folders.length === 0 ? null : !now ? [h("p", null, "The vacuum isn't running from this list. Start it in a terminal:"), copyable(hostCommand(other ? "vacuum --watch" : "start"))]
      : settling ? h("p", { role: "status" }, "The vacuum is restarting with these changes.")
      : missing.length ? [h("p", null, `The vacuum can't see ${missing.join(" and ")} yet. Docker lets it read a new folder only when it starts, so run this in a terminal:`), copyable(hostCommand("start"))]
      : h("p", { class: "good" }, icon("check"), "The vacuum is running with these settings."));
  };
  let questions = null;
  const drawAsked = () => {
    const waiting = found.folders.flatMap((folder) => (running()?.state.folders.find((one) => one.name === folder.name)?.asking ?? []).map((one) => ({ folder, ...one })))
      .filter(({ folder, project, owner }) => ![...(folder.mine ?? []), ...(folder.not_mine ?? [])].includes(project) && !(folder.owners ?? []).includes(owner));
    const key = JSON.stringify(waiting);
    if (key === questions) return;
    questions = key;
    const settle = (folder, change, message) => save({ folders: found.folders.map((one) => one.name === folder.name ? { ...one, ...change } : one) }, message).catch((error) => toast(error.message, { bad: true }));
    const add = (folder, key, value) => ({ [key]: [...(folder[key] ?? []), value] });
    fill(asked, waiting.length > 0 && box(["Are these yours? ", info("projects")], {}, h("div", null, waiting.map(({ folder, project, owner }) => h("div", { class: "entry" },
      h("div", null, h("div", { class: "named" }, h("strong", null, project)), h("p", null, "Its repository belongs to ", h("code", null, owner), ".")),
      h("div", { class: "controls" }, h("button", { onclick: () => settle(folder, add(folder, "mine", project), `knowr will read ${project}`) }, "Mine"),
        owner.includes("/") && h("button", { onclick: () => settle(folder, add(folder, "owners", owner), `knowr will read every project from ${owner}`) }, `All from ${owner.split("/").at(-1)}`),
        h("button", { onclick: () => settle(folder, add(folder, "not_mine", project), `knowr won't read ${project}`) }, "Not mine")))))));
  };
  const save = async (values, message, confirm = false) => {
    found = await api.saveVacuum({ ...values, version: found.version, confirm });
    editing = null;
    toast(found.removed ? `${message}, and removed ${count(found.removed, "claim")} that came only from there. You can undo that in Recent.` : message);
    draw();
    drawCommand();
    drawAsked();
  };
  const close = () => {
    editing = null;
    draw();
  };
  const inMinutes = (time) => time.replace(/^(\d+)s$/, (all, number) => (number % 60 ? all : `${number / 60}m`));
  const timing = () => Object.fromEntries(found.folders.length ? Object.entries(found.defaults).map(([name, time]) => [`${VACUUM}${name}`, { value: inMinutes(found.watch[name] ?? time), default: inMinutes(time) }]) : []);
  const add = h("div", { class: "controls" }, h("button", { class: "tinted", onclick: () => { editing = ""; draw(); } }, icon("plus"), "Add a folder"));
  const moving = h("div", { role: "alert" });
  const move = async (space, confirm) => {
    try {
      await save({ space }, "Saved", confirm);
    } catch (error) {
      if (!error.data?.confirm) {
        draw();
        return toast(error.message, { bad: true });
      }
      fill(moving, h("ul", { class: "warned" }, error.data.confirm.map((line) => h("li", null, line))),
        h("div", { class: "controls" }, h("button", { type: "button", onclick: () => draw() }, "Cancel"), h("button", { type: "button", class: "primary", onclick: () => move(space, true) }, "Save anyway")));
    }
  };
  const draw = () => {
    fill(moving);
    add.hidden = editing === "";
    fill(list, editing === "" && folderForm(found, null, null, close, save),
      found.folders.map((item, index) => editing === index ? folderForm(found, item, index, close, save) : h("div", { class: "entry" },
        h("div", null, h("div", { class: "named" }, h("strong", null, item.name), item.preset && h("span", { class: "pill" }, PRESETS[item.preset] ?? item.preset)),
          h("p", null, h("code", null, [...(item.find ?? []).map((folder) => `${folder}/*`), ...(item.projects ?? [])].join(", ") || item.path || found.presets.find((one) => one.name === item.preset)?.path), item.include && `, ${item.include.join(", ")}`, item.exclude && `, except ${item.exclude.join(", ")}`,
            item.enable && `, with ${item.enable.map((option) => (OPTIONS[option] ?? option).toLowerCase()).join(", ")}`),
          item.spaces && Object.entries(item.spaces).map(([space, globs]) => h("p", null, h("code", null, globs.join(", ")), ` to ${space === "user" ? "your user space" : space === "device" ? "this device's space" : space}`))),
        h("div", { class: "controls" },
          asking("Remove", "danger", `Stop collecting ${item.name}?`, "Remove", (_, confirm) => save({ folders: found.folders.toSpliced(index, 1) }, `Removed ${item.name}`, confirm)),
          h("button", { "aria-label": `Edit ${item.name}`, onclick: () => { editing = index; draw(); } }, "Edit")))),
      found.folders.length === 0 && editing !== "" && h("p", { class: "none" }, "No folders yet. Add the agents whose memory knowr should collect."),
      found.folders.length > 0 && editing !== "" && !found.folders.some((folder) => folder.preset === "projects") && h("p", { class: "none" }, "knowr doesn't read your projects' own files, such as AGENTS.md. Add Project files to collect them."));
    fill(times, found.folders.length > 0 && box("Timing", {},
      TIMING.map((item) => row(timing(), item, changed)),
      (found.sends_to.length > 1 || !found.sends_to.includes(found.space)) && h("div", { class: "setting" }, h("div", null, h("label", { for: "vacuum-space" }, "Space"), h("p", null, "Where it sends what it collects. When you choose another, what it collected before moves there.")),
        h("select", { id: "vacuum-space", onchange: (event) => move(event.target.value, false) },
          !found.sends_to.includes(found.space) && h("option", { value: "", selected: true, disabled: true }, state.spaces.some((space) => space.name === found.space) ? `${found.space} (it can't send there)` : "Choose a space"), found.sends_to.map((name) => h("option", { value: name, selected: name === found.space }, name)))),
      moving));
    if (!found.folders.length) for (const [key] of TIMING) drafts.delete(key);
    changed();
  };
  draw();
  drawCommand();
  drawAsked();
  return [[
    asked,
    box(["Folders ", info("vacuum")], { beside: [add, guide(...GUIDES.vacuum)] }, list, h("div", { class: "vacuum-now" }, command)),
    times,
  ], async () => {
    health = await read();
    drawCommand();
    drawAsked();
  }, timing];
}

// The page

/** A tab's groups of settings that who is signed in may change. Those for the whole knowr are only for an administrator. */
const groups = (tab) => SETTINGS[tab].map(([title, list]) => [title, list.filter(([key]) => state.user.admin || !key.startsWith("instance."))]).filter(([, list]) => list.length > 0);

const zones = () => h("datalist", { id: "zones" }, Intl.supportedValuesOf("timeZone").map((zone) => h("option", { value: zone })));

/** The page, at a tab, or else the first that who is signed in may open. item is what the tab shows first, such as a client's ID. */
export async function configurationView(tab, item) {
  if (!(tab in TABS)) tab = Object.keys(TABS).find((name) => may("configuration", name));
  if (drafted !== state.space) {
    drafts = new Map();
    drafted = state.space;
  }
  const { admin } = state.user;
  const shown = tab in SETTINGS && groups(tab);
  const reload = () => dispatchEvent(new HashChangeEvent("hashchange"));
  let changed = () => {};
  const [found, health, [content, update, timing]] = await Promise.all([
    may("configuration", "general") ? api.settings(state.space) : null, admin && (tab === "general" || tab === "search") ? read() : null, tab === "clients" ? clientsTab(item).then((boxes) => [boxes, null]) : tab === "models" ? modelsTab() : tab === "vacuum" ? vacuumTab(() => changed()) : [[], null],
  ]);
  const [bar, tally] = found ? saving(found, reload) : [];
  const settings = shown ? Object.fromEntries(shown.flatMap(([, list]) => list.map(([key]) => [key, found.settings[key]]))) : null;
  const [reset, check] = shown || timing ? resetting(timing ?? (() => settings), reload) : [];
  if (reset) changed = () => { tally(); check(); };
  const guides = { distilling: GUIDES.distilling, defrag: GUIDES.defrag, search: GUIDES.searching };
  const page = h("div", { class: "column wide configuration" },
    heading("Configuration", tab !== "clients" && state.spaces.length > 1 ? `Settings for the ${state.space} space${admin ? ", and for knowr itself" : ""}.` : null),
    h("div", { class: "tabs-row" }, h("nav", { class: "tabs", "aria-label": "Settings" }, Object.entries(TABS).filter(([name]) => may("configuration", name)).map(([name, title]) => h("a", { href: link("configuration", name), class: name === tab ? "here" : null, "aria-current": name === tab ? "page" : null }, title))), reset),
    shown && shown.map(([title, list], index) => box(title, { beside: index === 0 && guides[tab] && guide(...guides[tab]) }, title === "This space" && thisSpace(), list.map((one) => row(settings, typeof one[2] === "function" ? one.with(2, one[2](health)) : one, changed)))),
    admin && tab === "general" && [server(health), zones()], content, bar);
  follow(page, update ?? (() => {}));
  return page;
}
