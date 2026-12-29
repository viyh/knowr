// The web UI: signing in, the frame around every view, and moving between views.

import { accountView } from "./account.js";
import { activityView } from "./activity.js";
import * as api from "./api.js";
import { CONTAINER, copier, count, fill, h, icon } from "./dom.js";
import { configurationView } from "./configure.js";
import { devicesView } from "./devices.js";
import { closeDrawer, openAdd } from "./drawer.js";
import { healthView, holding } from "./health.js";
import { grouped, guide } from "./help.js";
import { homeView } from "./home.js";
import { pagesView } from "./pages.js";
import { disputesView, sourceView, pageView, changeView, recentView, reviewView, searchView, sentence } from "./views.js";

const POLL = 20000;
const root = document.getElementById("app");
const VIEWS = {
  home: homeView,
  review: reviewView,
  recent: recentView,
  disputes: disputesView,
  activity: activityView,
  health: healthView,
  configuration: configurationView,
  account: accountView,
  devices: devicesView,
  guide: () => guide(link, may),
  pages: pagesView,
  page: pageView,
  source: sourceView,
  change: changeView,
  search: searchView,
};
const NAV = [
  ["home", "Home", "home"],
  ["review", "Review", "review"],
  ["recent", "Recent", "recent"],
  ["disputes", "Disputes", "dispute"],
  ["pages", "Pages", "pages"],
];
/** The pages for running knowr, under Admin in the sidebar. */
const ADMIN = [["activity", "Activity", "log"], ["health", "Health", "health"], ["configuration", "Configuration", "sliders"]];
/** Who may open a page that isn't for everyone, or one of its tabs. */
const ONLY = {
  activity: () => state.user.admin,
  configuration: (space, tab = "clients") => tab === "clients" || (state.user.spaces[space] === "manager" && (state.user.admin || !["vacuum", "models"].includes(tab))),
};

export const state = { user: null, space: null, spaces: [], defaultSpace: null, overview: null, open: [], sharing: [], problems: 0, paused: false, readOnly: false, view: null, args: [], keys: {} };
let frame = null;
let shown = 0;
let asked = 0;
let answered = 0;

/** Whether who is signed in may open a page, or one of its tabs. */
export const may = (view, tab, space = state.space) => ONLY[view]?.(space, tab) ?? true;
export const link = (view, ...args) => "#/" + [state.space, view, ...args].map(encodeURIComponent).join("/");
export const go = (view, ...args) => {
  location.hash = link(view, ...args);
};
export const titleOf = (path) => [...(state.overview?.pages ?? []), ...(state.overview?.archived ?? [])].find((page) => page.path === path)?.title ?? path;

export function toast(message, { action, run, bad } = {}) {
  const box = h("div", { class: bad ? "toast bad" : "toast" }, h("span", null, message));
  const end = () => box.remove();
  if (action) {
    box.append(
      h("button", { class: "link", onclick: () => { end(); run(); } }, action),
    );
  }
  document.getElementById("toasts").append(box);
  setTimeout(end, bad ? 9000 : 6000);
}

/** Sends a change, and once more if it has to be confirmed and the person does, in a dialog that says what it would do.
 *  Returns the answer, or null if they don't. */
export async function confirming(send, yes) {
  try {
    return await send(false);
  } catch (error) {
    if (!error.data?.confirm) throw error;
    const agreed = await new Promise((done) => {
      const box = h("dialog", { "aria-label": yes, onclose: () => { box.remove(); done(box.returnValue === "yes"); } }, h("form", { method: "dialog" },
        error.data.confirm.map((line) => h("p", { class: line.startsWith("- ") ? "claimed" : null }, line.replace(/^- /, ""))),
        h("div", { class: "controls" }, h("button", { value: "no" }, "Cancel"), h("button", { class: "primary", value: "yes" }, yes))));
      document.body.append(box);
      box.showModal();
    });
    return agreed ? send(true) : null;
  }
}

/** Does what a button asks for, with the button off meanwhile, and says how it went: the message, or one made from the answer. */
export async function press(button, send, message) {
  button.disabled = true;
  try {
    const found = await send();
    toast(typeof message === "function" ? message(found) : message);
    return true;
  } catch (error) {
    toast(error.message, { bad: true });
    return false;
  } finally {
    button.disabled = false;
  }
}

/** The devices and spaces for which claims wait until they're shared. */
export const toShare = () => state.sharing.filter((item) => item.waiting.length > 0);

/** Reloads the counts and the queue, and redraws the sidebar if they changed. */
export async function refresh() {
  const space = state.space;
  const turn = ++asked;
  const [overview, open, health, { sharing }] = await Promise.all([api.overview(state.space), api.changes(state.space), api.health(), api.sharing()]);
  if (space !== state.space || turn < answered) return false;
  answered = turn;
  const problems = health.problems.length;
  const paused = holding(health);
  const changed = JSON.stringify([overview, open, sharing, problems, paused]) !== JSON.stringify([state.overview, state.open, state.sharing, state.problems, state.paused]);
  Object.assign(state, { overview, open, sharing, problems, paused, version: health.version });
  if (changed) drawSidebar();
  noted(health);
  return changed;
}

/** Keeps what the banners say of knowr, and redraws them if that changed. */
export function noted({ debugging, read_only: readOnly }) {
  if (!frame || (state.debugging === debugging && state.readOnly === readOnly)) return;
  Object.assign(state, { debugging, readOnly });
  drawBanners();
}

function failed(error, title = "knowr isn't available") {
  if (error.status === 401) {
    api.forget();
    return frame ? location.reload() : welcome();
  }
  if (!frame) fill(root, h("div", { class: "welcome" }, h("h1", null, title), h("p", null, error.message), h("button", { class: "primary", onclick: start }, "Try again")));
  else fill(frame.main, h("div", { class: "empty" }, h("h2", null, "That didn't load"), h("p", null, error.message)));
}

/** The page for someone who isn't signed in. With the code from knowr setup, it asks for a new username and password. */
function welcome(code) {
  frame = null;
  closeDrawer();
  const command = `docker exec ${CONTAINER} knowr setup`;
  const problem = h("p", { class: "problem", role: "alert" });
  const field = (label, props) => {
    const input = h("input", { required: true, ...props });
    return [input, h("label", null, h("span", null, label), input)];
  };
  const [name, naming] = field("Username", { name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: "false", maxlength: "64" });
  const [password, typing] = field("Password", { type: "password", name: "password", autocomplete: code ? "new-password" : "current-password", ...(code ? { minlength: "15" } : {}) });
  const [again, repeating] = field("Confirm password", { type: "password", name: "again", autocomplete: "new-password" });
  const button = h("button", { class: "primary" }, code ? "Set up knowr" : "Sign in");
  const submit = async (event) => {
    event.preventDefault();
    if (code && password.value !== again.value) return fill(problem, "Passwords don't match.");
    button.disabled = true;
    fill(problem);
    try {
      await (code ? api.setUp(code, name.value.trim(), password.value) : api.signIn(name.value.trim(), password.value));
      await start();
    } catch (error) {
      fill(problem, `${sentence(error.message)}.`);
      button.disabled = false;
      password.select();
    }
  };
  fill(
    root,
    h("div", { class: "welcome" },
      h("img", { src: "/static/icon.svg", alt: "", width: "52", height: "52" }),
      h("h1", null, code ? "Set up knowr" : "Sign in to knowr"),
      code && h("p", null, "Choose a username and password. A username has lowercase letters, digits, and dashes. A password has at least 15 characters."),
      h("form", { class: "sign-in", onsubmit: submit }, naming, typing, code && repeating, button, problem),
      !code && h("details", null, h("summary", null, "First time here, or forgot your password?"),
        h("p", null, "Run this command, then open the link it prints. If you forgot your password, add --reset."),
        h("div", { class: "command" }, h("code", null, command), copier(command))),
    ),
  );
  name.focus();
}

function drawFrame() {
  const search = h("input", { type: "search", placeholder: "Search everything knowr holds", "aria-label": "Search", autocomplete: "off", spellcheck: "false" });
  let timer;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const text = search.value.trim();
      if (!text) return;
      const target = link("search", text, ...(state.view === "search" ? state.args.slice(1) : []));
      if (state.view === "search") {
        history.replaceState(null, "", target);
        draw();
      } else location.hash = target;
    }, 220);
  });
  const sidebar = h("nav", { class: "sidebar", id: "sidebar", "aria-label": "Main" });
  const main = h("main", { id: "main", tabindex: "-1" });
  const top = h("header", { class: "topbar" },
    h("button", { class: "quiet menu", "aria-label": "Menu", onclick: () => document.body.classList.toggle("menu-open") }, icon("menu")),
    h("label", { class: "search" }, icon("search"), search, h("kbd", null, "/")),
    h("button", { class: "tinted add-button", title: "Add something (n)", "aria-label": "Add something", onclick: openAdd }, icon("plus"), h("span", null, "Add")),
    h("button", { class: "quiet", "aria-label": "How it works", title: "How it works", onclick: () => go("guide") }, icon("guide")),
    userMenu(),
  );
  const [banner, readOnly] = [1, 2].map(() => h("div", { class: "banner", role: "status", hidden: true }));
  frame = { sidebar, main, search, banner, readOnly };
  fill(root, h("div", { class: "frame" }, sidebar, h("div", { class: "stage" }, top, readOnly, banner, main)));
}

/** The user icon, and the menu it opens: who is signed in, light or dark, their account, and signing out. */
function userMenu() {
  const theme = h("input", { type: "checkbox", role: "switch", onchange: () => {
    const next = theme.checked ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("knowr-theme", next);
  } });
  const menu = h("div", { class: "user-menu", id: "user-menu", popover: "auto", onbeforetoggle: () => { theme.checked = dark(); } },
    h("p", null, "Signed in as ", h("strong", null, state.user.name)),
    h("label", null, icon("moon"), h("span", null, "Dark mode"), theme),
    h("button", { onclick: () => { menu.hidePopover(); go("devices"); } }, icon("laptop"), "Devices"),
    h("button", { onclick: () => { menu.hidePopover(); go("account"); } }, icon("gear"), "Account"),
    h("button", { onclick: async () => { await api.signOut(); location.reload(); } }, icon("out"), "Sign out"));
  const name = `Signed in as ${state.user.name}`;
  return [h("button", { class: "quiet", popovertarget: "user-menu", "aria-label": name, title: name }, icon("user")), menu];
}

/** Says above every view that knowr is in read-only mode, and that the debug log is on until that's dismissed. The
 * second shows again the next time the log is turned on. */
function drawBanners() {
  const turnOff = async (event) => {
    if (await press(event.currentTarget, () => api.readOnly(false), "Read-only mode is off")) await refresh();
  };
  frame.readOnly.hidden = !state.readOnly;
  fill(frame.readOnly,
    h("p", null, h("strong", null, "knowr is in read-only mode."), " Questions work, but nothing can be added or changed."),
    state.user.admin && h("button", { onclick: turnOff }, "Turn off"));
  const on = state.debugging;
  frame.banner.hidden = !on || localStorage.getItem("knowr-debugging") === on;
  if (frame.banner.hidden) return;
  const dismiss = () => {
    localStorage.setItem("knowr-debugging", on);
    drawBanners();
  };
  fill(frame.banner,
    h("p", null, h("strong", null, "The debug log is on."), " knowr is keeping the text of questions and answers. ", state.user.admin && may("configuration", "general") && h("a", { href: link("configuration", "general") }, "Change")),
    h("button", { class: "quiet", "aria-label": "Dismiss", title: "Dismiss", onclick: dismiss }, icon("close")));
}

const dark = () => {
  const chosen = document.documentElement.dataset.theme;
  return chosen ? chosen === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
};

let filter = "";
const folded = new Set(JSON.parse(localStorage.getItem("knowr-folded") ?? "[]"));
const unfolded = new Set(JSON.parse(localStorage.getItem("knowr-unfolded") ?? "[]"));

/** A page in the sidebar, with its subpages under it. They show when they're unfolded, searched for, or one of them or their main page is open. */
function branch(page, subpages, searching) {
  const entry = (item, look = "") => h("a", { href: link("page", item.path), class: `${look} ${here("page", item.path) ?? ""}`, title: item.path }, item.title);
  if (subpages.length === 0) return entry(page);
  const inside = [page, ...subpages].some((item) => here("page", item.path));
  const box = h("details", { class: "subject", open: searching || inside || unfolded.has(page.path) },
    h("summary", { title: count(subpages.length, "subpage") }, icon("chevron"), entry(page)), subpages.map((item) => entry(item, "subpage")));
  box.addEventListener("toggle", () => {
    if (searching || inside) return;
    unfolded[box.open ? "add" : "delete"](page.path);
    localStorage.setItem("knowr-unfolded", JSON.stringify([...unfolded]));
  });
  return box;
}

function drawSidebar() {
  if (!frame || !state.overview) return;
  const waiting = state.open.filter((item) => item.status === "waiting").length + toShare().length;
  const badges = { review: waiting, disputes: state.overview.disputes, health: state.problems };
  const entry = ([view, name, sign]) => h("a", { href: link(view), class: here(view), "aria-current": state.view === view ? "page" : null }, icon(sign), h("span", null, name),
    view === "health" && state.paused && h("span", { class: "paused", role: "img", "aria-label": "Something is paused", title: "Something is paused" }, icon("pause")),
    badges[view] > 0 && h("span", { class: `badge ${view}`, "aria-label": count(badges[view], "item") }, badges[view]));
  const admin = ADMIN.filter(([view]) => may(view));
  const tree = h("div", { class: "tree" });
  const drawTree = () => {
    const wanted = filter.toLowerCase();
    const groups = grouped(state.overview.pages.filter((page) => !wanted || `${page.title} ${page.path} ${page.keywords.join(" ")}`.toLowerCase().includes(wanted)));
    fill(tree, groups.map(({ kind, name, pages }) => {
      const box = h("details", { open: wanted !== "" || !folded.has(kind) },
        h("summary", null, icon("chevron"), h("span", null, name), h("span", { class: "number" }, pages.length)),
        pages.filter((page) => !page.main).map((page) => branch(page, pages.filter((other) => other.main?.path === page.path), wanted !== "")));
      box.addEventListener("toggle", () => {
        if (filter) return;
        folded[box.open ? "delete" : "add"](kind);
        localStorage.setItem("knowr-folded", JSON.stringify([...folded]));
      });
      return box;
    }), groups.length === 0 && h("p", { class: "faint" }, wanted ? "No page matches." : "No pages yet."));
  };
  const field = h("input", { type: "search", placeholder: "Find a page", "aria-label": "Find a page", autocomplete: "off", spellcheck: "false", oninput: () => { filter = field.value.trim(); drawTree(); } });
  field.value = filter;
  drawTree();
  const scrolled = frame.sidebar.querySelector(".tree")?.scrollTop ?? 0;
  const typing = document.activeElement?.closest?.(".filter") !== null && document.activeElement?.closest?.(".filter") !== undefined;
  fill(frame.sidebar,
    h("a", { class: "brand", href: link("home") }, h("img", { src: "/static/icon.svg", alt: "", width: "30", height: "30" }), "knowr"),
    state.spaces.length > 1 && h("select", { "aria-label": "Space", onchange: (event) => { location.hash = `#/${encodeURIComponent(event.target.value)}/home`; } },
      state.spaces.map((space) => h("option", { value: space.name, selected: space.name === state.space }, space.name))),
    h("div", { class: "nav" }, NAV.map(entry)),
    admin.length > 0 && h("div", { class: "nav apart", role: "group", "aria-labelledby": "admin" }, h("h2", { id: "admin" }, "Admin"), admin.map(entry)),
    h("div", { class: "filter" }, field),
    tree,
    about());
  tree.scrollTop = scrolled;
  if (typing) field.focus();
  document.title = waiting ? `(${waiting}) knowr` : "knowr";
}

export const REPOSITORY = "https://github.com/viyh/knowr";

/** The version, and where the code is. */
function about() {
  return h("footer", { class: "about" }, h("span", null, `knowr ${state.version}`),
    h("a", { href: REPOSITORY, target: "_blank", rel: "noopener noreferrer", "aria-label": "knowr on GitHub" }, icon("github")));
}

const here = (view, path) => (state.view === view && (path === undefined || state.args[0] === path) ? "here" : null);

/** Draws the view the address names. */
export async function draw() {
  const [named, view, ...args] = location.hash.replace(/^#\//, "").split("/").map(decodeURIComponent);
  const space = state.spaces.find((item) => [item.name, item.id].includes(named))?.name;
  if (!space || !(view in VIEWS) || !may(view, args[0], space)) {
    history.replaceState(null, "", `#/${encodeURIComponent(space ?? state.space ?? state.defaultSpace ?? state.spaces[0].name)}/home`);
    return draw();
  }
  const turn = ++shown;
  const moved = space !== state.space;
  const stayed = !moved && view === state.view && String(args) === String(state.args);
  Object.assign(state, { space, view, args, keys: {} });
  document.body.classList.remove("menu-open");
  closeDrawer();
  if (view === "search") {
    if (document.activeElement !== frame.search) frame.search.value = args[0] ?? "";
  } else frame.search.value = "";
  try {
    if (moved || !state.overview) await refresh();
    if (turn !== shown) return;
    drawSidebar();
    const content = await VIEWS[view](...args);
    if (turn !== shown || !frame) return;
    fill(frame.main, content);
    if (view !== "search" && !(stayed && view === "configuration")) frame.main.scrollTo(0, 0);
    const target = content.querySelector?.("[data-reveal]");
    target?.scrollIntoView({ block: target.dataset.reveal || "center" });
  } catch (error) {
    if (turn === shown) failed(error);
  }
}

/** Reads who is signed in, which spaces they have, and which is their default. */
export async function readSpaces() {
  [{ user: state.user }, { spaces: state.spaces, default_space: state.defaultSpace }] = await Promise.all([api.me(), api.spaces()]);
}

/** Goes on in the space that's open by its new name. */
export async function renamed(name) {
  await readSpaces();
  state.space = name;
  history.replaceState(null, "", link(state.view, ...state.args));
  await draw();
}

async function start() {
  const code = location.hash.match(/^#setup=(.+)$/)?.[1];
  if (code) {
    history.replaceState(null, "", location.pathname);
    return welcome(code);
  }
  if (!api.signedIn()) return welcome();
  try {
    await readSpaces();
  } catch (error) {
    return failed(error);
  }
  if (!state.spaces.length) return failed({ message: "An administrator can give you a role in one." }, "You have no spaces yet");
  drawFrame();
  await draw();
}

window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#setup=")) location.reload();
  else if (frame) draw();
});

/** Loads the page again if whoever it was for is no longer signed in here. */
async function recheck() {
  if (!frame) return;
  try {
    if ((await api.me()).user.id !== state.user.id) location.reload();
  } catch (error) {
    if (error.status === 401) failed(error);
  }
}

// Signing out, or in as someone else, in another tab changes this one too.
window.addEventListener("storage", (event) => {
  if (event.key === api.KEY || event.key === null) recheck();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) recheck();
});
// The browser can show a page it kept from before, as it was.
window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});

window.addEventListener("keydown", (event) => {
  if (!frame || event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "Escape") {
    closeDrawer();
    if (document.activeElement === frame.search) frame.search.blur();
    return;
  }
  if (event.target.closest("input, textarea, select")) return;
  if (event.key === "/") {
    event.preventDefault();
    frame.search.focus();
    frame.search.select();
  } else if (event.key === "n") {
    event.preventDefault();
    openAdd();
  } else if (state.keys[event.key]) {
    event.preventDefault();
    state.keys[event.key]();
  }
});

setInterval(async () => {
  if (!frame || document.hidden || !state.overview) return;
  const queue = () => [...state.open.map((item) => item.change + item.head), ...toShare().flatMap((item) => item.waiting.map((claim) => claim.sha256))].join();
  const before = queue();
  try {
    await refresh();
  } catch (error) {
    if (error.status === 401) failed(error);
    return;
  }
  const writing = document.querySelector("textarea");
  if (state.view === "review" && !writing && before !== queue()) draw();
}, POLL);

start();
