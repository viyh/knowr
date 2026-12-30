// Building the page from data. Text always goes in as text, never as HTML.

const SVG = "http://www.w3.org/2000/svg";

export function h(tag, props, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "class") element.className = value;
    else if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, "");
    else element.setAttribute(name, value);
  }
  append(element, children);
  return element;
}

export function append(element, children) {
  for (const child of [children].flat(Infinity)) {
    if (child !== null && child !== undefined && child !== false) element.append(child);
  }
}

export function fill(element, ...children) {
  element.replaceChildren();
  append(element, children);
  return element;
}

const ICONS = {
  home: "M4 11.5 12 4.5l8 7M6.5 9.5V19.5h11V9.5M10 19.5v-5h4v5",
  github: "M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12",
  review: "M4 5h16v11H9l-5 4zM8.5 10.5l2.3 2.3 4.7-4.6",
  recent: "M12 7v5l3.2 2M4.6 9A8 8 0 1 1 4 12M4 5v4h4",
  dispute: "M12 4v16M5 20h14M5 8h14M5 8l-2.5 6a2.8 2.8 0 0 0 5 0zM19 8l-2.5 6a2.8 2.8 0 0 0 5 0z",
  pages: "M6 3.5h8l4 4v13H6zM14 3.5v4h4M9 12h6M9 16h6",
  back: "M19 12H5M11 6l-6 6 6 6",
  log: "M4.5 5.5h15v13h-15zM8 9.5h8M8 12.5h8M8 15.5h5",
  vacuum: "M5 6v5a7 7 0 0 0 14 0V6M5 6h4v4M19 6h-4v4M12 18v2.5",
  list: "M9 7h11M9 12h11M9 17h11M4.5 7v.01M4.5 12v.01M4.5 17v.01",
  tiles: "M4.5 4.5h6v6h-6zM13.5 4.5h6v6h-6zM4.5 13.5h6v6h-6zM13.5 13.5h6v6h-6z",
  search: "M10.5 17a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13zM15.5 15.5 20 20",
  close: "M6 6l12 12M18 6 6 18",
  info: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 11.2v4.8M12 8v.01",
  guide: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM9.6 9.7a2.4 2.4 0 1 1 3.5 2.1c-.8.4-1.1.9-1.1 1.6M12 16.3v.01",
  plus: "M12 5v14M5 12h14",
  pencil: "M4.5 19.5l1-4.2L16.2 4.6a1.8 1.8 0 0 1 2.6 0l.6.6a1.8 1.8 0 0 1 0 2.6L8.7 18.5zM14 6.8l3.2 3.2",
  check: "M5 12.5 10 17.5 19.5 7",
  erase: "M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7M10.3 10.5v5.5M13.7 10.5v5.5",
  archive: "M3.5 5h17v4h-17zM5 9v10.5h14V9M10 13h4",
  code: "M8.5 7.5 4 12l4.5 4.5M15.5 7.5 20 12l-4.5 4.5",
  copy: "M9 9h10.5v10.5H9zM15 9V4.5H4.5V15H9",
  chevron: "M9 6l6 6-6 6",
  moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z",
  menu: "M4 7h16M4 12h16M4 17h16",
  laptop: "M5 5.5h14v10H5zM2.5 18.5h19",
  users: "M9 11.5a3.4 3.4 0 1 0 0-6.8 3.4 3.4 0 0 0 0 6.8zM2.8 19.5a6.2 6.2 0 0 1 12.4 0M15.6 5a3.4 3.4 0 0 1 0 6.3M17.4 13.9a6.2 6.2 0 0 1 3.8 5.6",
  user: "M12 11.5a3.75 3.75 0 1 0 0-7.5 3.75 3.75 0 0 0 0 7.5zM5 20a7 7 0 0 1 14 0",
  out: "M14 4h5v16h-5M4 12h10M10.5 8.5 14 12l-3.5 3.5",
  undo: "M4 9h10a5.5 5.5 0 0 1 0 11H8M4 9l4-4M4 9l4 4",
  redo: "M19.5 9A8 8 0 1 0 20 13M20 4v5h-5",
  sliders: "M5.5 4v8.3M5.5 16.7V20M5.5 12.3a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4zM12 4v2.3M12 10.7V20M12 6.3a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4zM18.5 4v6.8M18.5 15.2V20M18.5 10.8a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4z",
  gear: "M10.5 5.9L10.7 3.5L13.3 3.5L13.5 5.9L15.2 6.6L17.1 5L19 6.9L17.4 8.8L18.1 10.5L20.5 10.7L20.5 13.3L18.1 13.5L17.4 15.2L19 17.1L17.1 19L15.2 17.4L13.5 18.1L13.3 20.5L10.7 20.5L10.5 18.1L8.8 17.4L6.9 19L5 17.1L6.6 15.2L5.9 13.5L3.5 13.3L3.5 10.7L5.9 10.5L6.6 8.8L5 6.9L6.9 5L8.8 6.6zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  health: "M3 12.5h4.2l2.6-6.5 4.4 12 2.6-5.5H21",
  pause: "M9 6v12M15 6v12",
  play: "M8 5.5v13l10.5-6.5z",
  off: "M12 5.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13z",
  restart: "M19 12a7 7 0 1 1-2.2-5.1M19 4v4h-4",
  alert: "M12 4.5 21 19.5H3zM12 10v4.5M12 17v.01",
  key: "M14.5 13.5a4.5 4.5 0 1 0-4.2-3L4 16.8V20h3.2v-2.4h2.4v-2.4h1.8l1.1-1.1a4.5 4.5 0 0 0 2-.6zM15.5 8.5v.01",
  link: "M9.5 14.5l5-5M11 7l1.8-1.8a4 4 0 0 1 5.7 5.7L16.7 12.7M13 17l-1.8 1.8a4 4 0 0 1-5.7-5.7l1.8-1.8",
  lock: "M6 10.5h12v9.5H6zM8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3",
  file: "M7 3.5h7l3.5 3.5v13.5H7zM14 3.5V7h3.5",
};

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

/** A section with its title in a bar, and what goes beside the title, such as a status and its buttons. */
export const box = (title, { beside, ...props }, ...content) => h("section", { class: "box", ...props }, h("header", { class: "box-head" }, h("h2", null, title), beside), content);

/** Names with their values, in columns. */
export const facts = (rows, look = "") => h("dl", { class: `facts-list ${look}` }, rows.filter(Boolean).map(([name, ...value]) => h("div", null, h("dt", null, name), h("dd", null, value))));

/** A table's row that opens to more under it, by its arrow or anywhere on its line. The rest of props goes on the row. */
export const opening = (open, toggle, { name, ...props }, cells, more) => [
  h("tr", { class: "one", ...props, onclick: (event) => { if (!event.target.closest("button, a, input")) toggle(); } },
    h("th", { scope: "row" }, h("button", { class: "name", "aria-expanded": String(open), onclick: toggle }, icon("chevron"), name)), cells.map((cell) => h("td", null, cell))),
  open && h("tr", { class: "opened" }, h("td", { colspan: String(cells.length + 1) }, more()))];

/** The boxes that were opened or closed, by their keys. */
export const folds = new Map();

/** A box that opens from its line. What's in it is made when it's opened. first says whether it starts open. */
export function fold(key, look, line, inside, first = false) {
  const make = () => {
    const open = folds.get(key) ?? first;
    return h("section", { class: `fold ${look}${open ? " open" : ""}` },
      h("button", { class: "fold-line", "data-key": key, "aria-expanded": String(open), onclick: () => {
        folds.set(key, !open);
        const next = make();
        box.replaceWith(next);
        box = next;
        box.querySelector("button").focus();
      } }, icon("chevron"), line), open && h("div", { class: "fold-body" }, inside()));
  };
  let box = make();
  return box;
}
/** The line of such a box: its title, what it's about, and how many it has. */
export const titled = (title, note, total) => [h("span", { class: "titled" }, h("strong", null, title), " ", h("span", { class: "soft" }, note)), total && h("span", { class: "faint" }, total)];

/** The name of knowr's container, for commands. */
export const CONTAINER = document.querySelector('meta[name="knowr-container"]').content;

/** A command for the knowr command on the host. */
export const hostCommand = (command) => `${CONTAINER === "knowr" ? "" : `KNOWR_CONTAINER=${CONTAINER} `}knowr ${command}`;

/** A button that copies text: an icon, or an icon with words. */
export const copier = (text, words) => {
  const show = (name, label) => {
    fill(button, icon(name), words && label);
    button.title = label;
    button.setAttribute("aria-label", label);
  };
  const button = h("button", { class: words ? "tinted small" : "tinted small only-icon copy", onclick: async () => {
    await navigator.clipboard.writeText(text);
    show("check", "Copied");
    setTimeout(() => show("copy", words ?? "Copy"), 1500);
  } });
  show("copy", words ?? "Copy");
  return button;
};

const INLINE = /(`+)(.+?)\1|\*\*(.+?)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;

/** A line of Markdown as nodes: code, bold, and links; anything else stays as written. */
export function inline(text) {
  const nodes = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    nodes.push(text.slice(last, match.index));
    if (match[2] !== undefined) nodes.push(h("code", null, match[2]));
    else if (match[3] !== undefined) nodes.push(h("strong", null, inline(match[3])));
    else nodes.push(h("a", { href: match[5] ?? match[6], target: "_blank", rel: "noopener noreferrer" }, match[4] ?? match[6]));
    last = match.index + match[0].length;
  }
  nodes.push(text.slice(last));
  return nodes.filter((node) => node !== "");
}

/** A page's other text: fenced code and tables keep their layout, list items get a bullet, and the rest is paragraphs. */
export function prose(text) {
  const blocks = [];
  let lines = [];
  let fence = null;
  const flush = (kind) => {
    if (lines.length) blocks.push(kind === "pre" ? h("pre", null, lines.join("\n")) : h("p", null, inline(lines.join(" "))));
    lines = [];
  };
  for (const line of text.split("\n")) {
    const mark = line.match(/^ {0,3}(`{3,}|~{3,})/);
    if (fence) {
      if (mark && mark[1].startsWith(fence)) {
        flush("pre");
        fence = null;
      } else lines.push(line);
    } else if (mark) {
      flush();
      fence = mark[1];
    } else if (!line.trim()) flush();
    else if (/^\s*\|/.test(line)) {
      flush();
      const before = blocks.at(-1);
      if (before?.dataset.table) before.textContent += "\n" + line;
      else {
        const table = h("pre", { "data-table": "1" }, line);
        blocks.push(table);
      }
    } else if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      flush();
      blocks.push(h("p", { class: "bullet" }, inline(line.replace(/^\s*([-*+]|\d+[.)])\s+/, ""))));
    } else lines.push(line.trim());
  }
  flush(fence ? "pre" : undefined);
  return h("div", { class: "prose" }, blocks);
}

/** Text with each of the words marked, or a phrase if there is one. The words are in lowercase and without accents. */
export function marked(text, words, phrase) {
  const pattern = phrase ? new RegExp(phrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+"), "giu") : /[\p{L}\p{N}\p{M}]+/gu;
  const nodes = [];
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (!phrase && !words.includes(match[0].normalize("NFD").replace(/\p{M}/gu, "").toLowerCase())) continue;
    nodes.push(text.slice(last, match.index), h("mark", null, match[0]));
    last = match.index + match[0].length;
  }
  nodes.push(text.slice(last));
  return nodes;
}

/** The change from one text to another, word by word: removed words, then added ones, in place. */
export function difference(before, after) {
  const words = /(\s+|[^\p{L}\p{N}\s]+)/u;
  const a = before.split(words).filter(Boolean);
  const b = after.split(words).filter(Boolean);
  const common = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) common[i][j] = a[i] === b[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
  }
  const parts = [];
  const add = (kind, text) => {
    if (parts.at(-1)?.kind === kind) parts.at(-1).text += text;
    else parts.push({ kind, text });
  };
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      add("same", a[i]);
      i++;
      j++;
    } else if (i < a.length && (j >= b.length || common[i + 1][j] >= common[i][j + 1])) add("del", a[i++]);
    else add("ins", b[j++]);
  }
  const kept = parts.filter((part) => part.kind === "same").reduce((sum, part) => sum + part.text.trim().length, 0);
  if (kept < Math.min(before.length, after.length) * 0.4) return [h("del", null, before), " ", h("ins", null, after)];
  return parts.map((part) => (part.kind === "same" ? part.text : h(part.kind, null, part.text)));
}

const DAY = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" });
const DAY_AND_YEAR = new Intl.DateTimeFormat(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
const DATE = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric" });
const TIME = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const FULL = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const AGO = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

export const time = (iso) => TIME.format(new Date(iso));
/** A date and its time, or only the date of what has no time. */
export const full = (iso) => /^\d{4}-\d{2}-\d{2}$/.test(iso) ? DATE.format(new Date(`${iso}T12:00:00`)) : FULL.format(new Date(iso));
/** The same for a narrow column, where the time can go on a line of its own. */
export const stacked = (iso) => {
  const [date, at] = [DATE, TIME].map((format) => format.format(new Date(iso)));
  return h("span", { class: "moment" }, h("span", null, `${date},`), " ", h("span", null, at));
};

/** A day by its name, with the year if it isn't this one. */
export function day(iso) {
  const start = (moment) => new Date(moment.getFullYear(), moment.getMonth(), moment.getDate());
  const [now, then] = [new Date(), new Date(iso)];
  const days = Math.round((start(now) - start(then)) / 86400000);
  return days === 0 ? "Today" : days === 1 ? "Yesterday" : (then.getFullYear() === now.getFullYear() ? DAY : DAY_AND_YEAR).format(then);
}

/** A short date, such as "Dec 19". */
const SHORT = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
export const short = (iso) => SHORT.format(new Date(iso));

/** A time next to now, such as "3 hours ago" or "in 20 minutes". */
export function near(moment) {
  const seconds = (new Date(moment) - Date.now()) / 1000;
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]]) {
    if (Math.abs(seconds) >= size) return AGO.format(Math.trunc(seconds / size), unit);
  }
  return seconds > 0 ? "in under a minute" : "just now";
}

/** A length of time, such as "4.5 s" or "2 h 5 min". */
export function seconds(value) {
  if (value < 60) return `${value < 10 ? Math.round(value * 10) / 10 : Math.round(value)} s`;
  const minutes = Math.floor(value / 60);
  if (minutes < 60) return `${minutes} min ${Math.floor(value % 60)} s`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ${minutes % 60} min` : count(Math.floor(hours / 24), "day");
}

export const count = (number, one, many = one + "s") => `${number.toLocaleString()} ${number === 1 ? one : many}`;
