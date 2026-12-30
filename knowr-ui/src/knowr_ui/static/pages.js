// The Pages view: every page as a list or tiles, sorted, and narrowed by what it's for and by keyword. When each was last
// used comes a moment later, so the list doesn't wait for it.

import * as api from "./api.js";
import { go, link, state } from "./app.js";
import { count, fill, h, icon, stacked } from "./dom.js";
import { grouped, info, KINDS } from "./help.js";
import { sharedSign } from "./shared.js";
import { lately, leastUsed, usage, usesOf } from "./used.js";
import { heading } from "./views.js";

const SAVED = "knowr-pages";
const [FEWEST, MOST] = [5, 10];
const SORTS = {
  changed: ["Recently changed", (a, b) => (b.changed ?? "").localeCompare(a.changed ?? "")],
  title: ["Title", (a, b) => a.title.localeCompare(b.title)],
  claims: ["Most claims", (a, b) => b.claims - a.claims],
  used: ["Least used", (a, b, uses) => leastUsed(usesOf(uses, a.path), usesOf(uses, b.path)) || (a.changed ?? "").localeCompare(b.changed ?? "")],
};

/** Hides the last buttons of a row that don't fit on its first line, but never the first few. */
const fitting = new ResizeObserver((entries) => {
  for (const { target, contentRect } of entries) {
    if (target.dataset.width === String(contentRect.width)) continue;
    target.dataset.width = contentRect.width;
    const chips = [...target.querySelectorAll(".filter-chip")];
    for (const chip of chips) chip.hidden = false;
    const line = target.firstElementChild.getBoundingClientRect().bottom;
    for (const chip of chips.slice(Number(target.dataset.keep)).reverse()) {
      if (chip.getBoundingClientRect().top < line) break;
      chip.hidden = true;
    }
  }
});

/** How this browser shows the pages. */
function choices() {
  const found = JSON.parse(localStorage.getItem(SAVED) ?? "{}");
  return { list: found.list !== false, sort: found.sort in SORTS ? found.sort : "changed", reverse: found.reverse === true };
}

export function pagesView(narrowed = "") {
  const { description, archived } = state.overview;
  const wanted = new URLSearchParams(narrowed);
  let aside = wanted.has("archived");
  let pages = aside ? archived : state.overview.pages;
  const kinds = new Set(wanted.getAll("for").filter((kind) => kind in KINDS));
  const keywords = new Set(wanted.getAll("keyword"));
  const chosen = choices();
  const box = h("div");
  let used = null;

  const choose = (values) => {
    Object.assign(chosen, values);
    localStorage.setItem(SAVED, JSON.stringify(chosen));
    redraw();
  };
  const narrow = (set, value) => {
    set[set.has(value) ? "delete" : "add"](value);
    save();
  };
  const clear = () => {
    kinds.clear();
    keywords.clear();
    save();
  };
  const flip = () => {
    aside = !aside;
    pages = aside ? archived : state.overview.pages;
    clear();
  };
  /** Keeps what's chosen in the address, so Back undoes it. */
  const save = () => {
    const text = new URLSearchParams([...[...kinds].map((kind) => ["for", kind]), ...[...keywords].map((word) => ["keyword", word]), ...(aside ? [["archived", "1"]] : [])]).toString();
    history.pushState(null, "", text ? link("pages", text) : link("pages"));
    redraw();
  };

  const hasKeywords = (page) => [...keywords].every((word) => page.keywords.includes(word));
  const isFor = (page) => kinds.size === 0 || kinds.has(page.kind);
  const tally = (items) => items.reduce((counts, item) => counts.set(item, (counts.get(item) ?? 0) + 1), new Map());
  const chip = (set, value, name, number) => h("button", { class: "filter-chip", "data-act": `filter ${value}`, "aria-pressed": String(set.has(value)), onclick: () => narrow(set, value) }, set.has(value) && icon("check"), name, h("span", { class: "number" }, number));

  /** A box to type a keyword in, which suggests the ones not chosen yet. */
  const picker = (known) => {
    const pick = (event) => {
      const typed = event.target.value.trim().toLowerCase();
      const word = known.find(([name]) => name.toLowerCase() === typed)?.[0];
      if (word !== undefined && !keywords.has(word)) return narrow(keywords, word);
      if (typed && word === undefined) {
        event.target.setCustomValidity(kinds.size || keywords.size ? "None of these pages has that keyword." : "No page has that keyword.");
        event.target.reportValidity();
      }
    };
    return [
      h("input", { class: "picker", type: "search", list: "more-keywords", "data-act": "find a keyword", placeholder: `Find one of ${count(known.length, "keyword")}`, "aria-label": "Filter by a keyword", autocomplete: "off", spellcheck: "false", onchange: pick, oninput: (event) => { event.target.setCustomValidity(""); if (!event.inputType || event.inputType === "insertReplacementText") pick(event); } }),
      h("datalist", { id: "more-keywords" }, known.filter(([word]) => !keywords.has(word)).map(([word]) => h("option", { value: word }))),
    ];
  };

  const bar = (found) => {
    const byKind = tally(pages.filter(hasKeywords).map((page) => page.kind));
    const byWord = tally(found.flatMap((page) => page.keywords));
    for (const word of keywords) if (!byWord.has(word)) byWord.set(word, 0);
    const words = [...byWord].sort((a, b) => keywords.has(b[0]) - keywords.has(a[0]) || b[1] - a[1] || a[0].localeCompare(b[0]));
    const row = words.length > 0 && h("div", { class: "filter-chips words", role: "group", "aria-label": "Keywords", "data-keep": Math.max(FEWEST, keywords.size) },
      h("span", { class: "with-info" }, picker(words), info("keywords")), words.slice(0, Math.max(MOST, keywords.size)).map(([word, number]) => chip(keywords, word, word, number)));
    if (row) fitting.observe(row);
    const view = (list, name) => h("button", { "data-act": name, "aria-pressed": String(chosen.list === list), onclick: () => choose({ list }) }, icon(name.toLowerCase()), name);
    return h("div", { class: "sorting" }, row,
      h("div", { class: "sorting-row" },
        h("div", { class: "filter-chips", role: "group", "aria-label": "What pages are for" }, Object.entries(KINDS).map(([kind, name]) => chip(kinds, kind, name, byKind.get(kind) ?? 0)), info("kinds"),
          (archived.length > 0 || aside) && h("button", { class: "filter-chip", "data-act": "archived", "aria-pressed": String(aside), title: "Show the archived pages instead", onclick: flip }, aside && icon("check"), "Archived", h("span", { class: "number" }, archived.length))),
        h("div", { class: "sorting-how" },
          h("label", null, h("span", null, "Sort by"), h("select", { "data-act": "sort", onchange: (event) => choose({ sort: event.target.value, reverse: false }) },
            Object.entries(SORTS).map(([sort, [name]]) => h("option", { value: sort, selected: sort === chosen.sort }, name)))),
          h("div", { class: "segments", role: "group", "aria-label": "Show as" }, view(true, "List"), view(false, "Tiles")))),
      (kinds.size > 0 || keywords.size > 0) && h("p", { class: "narrowed", role: "status" }, `${found.length.toLocaleString()} of ${count(pages.length, "page")}`, h("button", { class: "link", onclick: clear }, "Clear filters")));
  };

  const changed = (page) => (page.changed ? stacked(page.changed) : "-");
  const tile = (page) => h("div", { class: "card" },
    h("span", { class: "named" }, h("a", { href: link("page", page.path) }, page.title), sharedSign(page.path)),
    h("span", { class: "faint" }, count(page.claims, "claim"), page.changed && [", changed ", changed(page)]),
    page.keywords.length > 0 && h("span", { class: "words" }, page.keywords.slice(0, 6).map((word, index) => [index > 0 && ", ", h("button", { class: "word", tabindex: "-1", title: `Show pages with the keyword ${word}`, onclick: () => { if (!keywords.has(word)) narrow(keywords, word); } }, word)]), page.keywords.length > 6 && ` +${page.keywords.length - 6}`));
  const tiles = (items) => h("div", { class: "cards" }, items.map(tile));
  const row = (page) => h("tr", { onclick: (event) => { if (!event.target.closest("a")) go("page", page.path); } },
    h("td", null, h("a", { href: link("page", page.path) }, page.title), sharedSign(page.path)), h("td", { class: "for" }, KINDS[page.kind]), h("td", { class: "amount" }, page.claims.toLocaleString()), h("td", { class: "when" }, changed(page)),
    h("td", { class: "used", title: used && usage(usesOf(used.pages, page.path), used).filter(Boolean).join(": ") }, used && lately(usesOf(used.pages, page.path))));

  const column = (sort, name, look) => {
    const here = chosen.sort === sort;
    const down = !["title", "used"].includes(sort) !== chosen.reverse;
    return h("th", { scope: "col", class: look, "aria-sort": here ? (down ? "descending" : "ascending") : null },
      h("button", { class: "link", "data-act": `sort by ${sort}`, onclick: () => choose({ sort, reverse: here && !chosen.reverse }) }, name, here && h("span", { "aria-hidden": "true" }, down ? "\u2193" : "\u2191")));
  };
  const table = (items) => h("div", { class: "box page-list" }, h("table", null,
    h("thead", null, h("tr", null, column("title", "Title"), h("th", { scope: "col", class: "for" }, "For"), column("claims", "Claims", "amount"), column("changed", "Changed", "when"), column("used", "Last used", "used"))),
    h("tbody", null, items.map(row))));

  const redraw = () => {
    const act = box.contains(document.activeElement) ? document.activeElement.dataset.act : null;
    const found = pages.filter((page) => isFor(page) && hasKeywords(page));
    const order = (items) => {
      const sorted = [...items].sort((a, b) => SORTS[chosen.sort][1](a, b, used?.pages ?? {}) || a.title.localeCompare(b.title));
      return chosen.reverse ? sorted.reverse() : sorted;
    };
    const groups = chosen.sort === "title" ? grouped(found).map((group) => ({ ...group, pages: order(group.pages) })) : [{ pages: order(found) }];
    fill(box, bar(found),
      found.length === 0 ? h("p", { class: "none" }, pages.length ? "No page matches." : aside ? "Nothing is archived." : "No pages yet.")
        : chosen.list ? table(order(found))
        : groups.map(({ kind, name, pages: items }) => h("section", null, name && h("h2", { class: "group" }, name, h("span", { class: "number" }, items.length), info(kind)), tiles(items))));
    if (act) box.querySelector(`[data-act="${CSS.escape(act)}"]`)?.focus();
  };
  redraw();
  api.used(state.space).then((found) => { used = found; redraw(); }, () => {});

  return h("div", { class: "column wide" }, heading(["Pages ", info("page")], description), box);
}
