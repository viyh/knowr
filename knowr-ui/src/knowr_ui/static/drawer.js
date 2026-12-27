// The panel that slides over a view with one claim's history, sources, and disputes.

import * as api from "./api.js";
import { draw, go, link, refresh, state, titleOf, toast } from "./app.js";
import { count, date, fill, full, h, icon, inline } from "./dom.js";
import { info } from "./help.js";

const drawer = document.getElementById("drawer");
const CHANNELS = {
  ui: "added by you here",
  mcp: "told by an agent",
  http: "told over the network",
  cli: "told on the command line",
  vacuum: "collected from a file",
  share: "shared from another space",
  lint: "found by a check",
  defrag: "defrag",
  check: "a check",
};
let opener = null;
let unsent = { text: "", note: "" };
let showsClaim = false;
let pressedInside = false;

export function closeDrawer() {
  drawer.hidden = true;
  drawer.replaceChildren();
  drawer.onkeydown = null;
  document.querySelector(".claim.open")?.classList.remove("open");
  opener?.focus?.({ preventScroll: true });
  opener = null;
}

// A click outside an open claim closes it, and still does what it was for. The add form stays, since it can hold text.
window.addEventListener("pointerdown", (event) => { pressedInside = drawer.contains(event.target); }, true);
window.addEventListener("click", (event) => {
  if (drawer.hidden || !showsClaim || pressedInside || drawer.contains(event.target)) return;
  opener = null;
  closeDrawer();
}, true);

/** How a claim got here: reviewed by whom, added by the owner, or from an agent or a file. */
export const strength = (claim) => h("span", { class: `strength ${claim.strength}` },
  claim.strength !== "reviewed" ? claim.strength : claim.reviewer ? `reviewed by ${claim.reviewer}` : "added by owner");

/** How a source reached knowr, in plain words. */
export const arrival = (channel) => CHANNELS[channel] ?? channel;

/** Lines of a source as quoted evidence, linked to where they stand in it. */
export function quote(source, text) {
  const lines = source.from === source.to ? `line ${source.from}` : `lines ${source.from}-${source.to}`;
  return h("figure", { class: "quote" },
    text && h("blockquote", null, text),
    h("figcaption", null, h("a", { href: link("source", source.path, source.from, source.to), title: source.path }, origin(source)), `, ${lines}`, source.kept && " (kept from the claim it replaced)"));
}

/** Where a source came from, in few words. */
export function origin(source) {
  const path = source.origin?.path ?? source.origin;
  if (path) return path.split("/").slice(-2).join("/");
  return source.channel ? arrival(source.channel) : source.path.split("/").at(-1);
}

/** The form that adds something new to the space. */
export function openAdd() {
  document.querySelector(".claim.open")?.classList.remove("open");
  opener = document.activeElement;
  showsClaim = false;
  document.getElementById("toasts").replaceChildren();
  drawer.hidden = false;
  const text = h("textarea", { rows: "9", placeholder: "A fact, a decision, a preference, or how something is done", "aria-label": "What to add", id: "add-text", oninput: () => (unsent.text = text.value) }, unsent.text);
  const note = h("input", { type: "text", id: "add-context", placeholder: "Where it's from, or what it's about", maxlength: state.overview.limits.note, value: unsent.note, oninput: () => (unsent.note = note.value) });
  const problem = h("p", { class: "problem", hidden: true, role: "alert" });
  const save = h("button", { class: "primary", onclick: () => submit(false) }, icon("check"), "Add");
  const anyway = h("button", { hidden: true, onclick: () => submit(true) }, "Add it anyway");
  const submit = async (confirmed) => {
    if (!text.value.trim()) return text.focus();
    save.disabled = anyway.disabled = true;
    problem.hidden = anyway.hidden = true;
    try {
      const receipt = await api.tell(state.space, { source: text.value.trim() + "\n", ...(note.value.trim() ? { note: note.value.trim() } : {}), confirm_personal_data: confirmed });
      const known = receipt.status !== "queued" || state.open.some((item) => item.change === receipt.change);
      unsent = { text: "", note: "" };
      closeDrawer();
      toast(known ? "knowr had that already." : "Added. You can search for it now, and it becomes claims once it's distilled.", { action: "View", run: () => go("change", receipt.change) });
      await refresh();
      if (state.view === "home") await draw();
    } catch (error) {
      const lines = [...new Set((error.data?.problems ?? []).map((item) => item.line).filter(Boolean))];
      problem.textContent = error.message + (lines.length ? ` (line ${lines.join(", ")})` : "");
      problem.hidden = false;
      anyway.hidden = error.data?.reason !== "personal_data";
    } finally {
      save.disabled = anyway.disabled = false;
    }
  };
  drawer.onkeydown = (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) submit(false);
  };
  fill(drawer, h("header", null, h("strong", null, "Add to knowr"), h("button", { class: "quiet", "aria-label": "Close", onclick: closeDrawer }, icon("close"))),
    h("div", { class: "add-form" },
      h("p", null, "Write it the way you'd tell a colleague. It's then distilled into claims on the right pages."),
      h("label", { for: "add-text" }, "What should knowr remember?"), text,
      h("div", { class: "label" }, h("label", { for: "add-context" }, "Context ", h("span", { class: "faint" }, "(optional)")), info("context")), note, problem, h("div", { class: "buttons" }, save, anyway),
      h("p", { class: "faint" }, "It's recorded as coming from you, not from an agent. Leave out passwords and keys: knowr refuses them.")));
  text.focus();
}

/** The button that archives a page or a claim, or brings it back. */
export function archiver(target, back, name) {
  const again = async () => {
    const main = document.querySelector("main");
    const top = main.scrollTop;
    await refresh();
    await draw();
    main.scrollTo(0, top);
  };
  const does = async () => {
    let done;
    const undo = { action: "Undo", run: async () => {
      try {
        await api.decide(state.space, done.change, "undo", { by: "owner", reason: back ? "archived again" : "brought back" });
        toast("Undone");
      } catch (error) {
        toast(error.message, { bad: true });
      }
      await again();
    } };
    button.disabled = true;
    try {
      done = await api.archive(state.space, target, back);
      toast(`${back ? "Brought back" : "Archived"} ${name}`, undo);
      await again();
    } catch (error) {
      button.disabled = false;
      toast(error.message, { bad: true });
    }
  };
  const button = h("button", { class: "small", onclick: does }, icon(back ? "undo" : "archive"), back ? "Unarchive" : "Archive");
  return button;
}

/** Shows what erasing a source takes out, and erases it once "erase" is typed. */
export async function openErase(path) {
  document.querySelector(".claim.open")?.classList.remove("open");
  opener = document.activeElement;
  showsClaim = false;
  drawer.hidden = false;
  const close = h("button", { class: "quiet", "aria-label": "Close", onclick: closeDrawer }, icon("close"));
  const head = h("header", null, h("strong", { class: "with-info" }, "Erase for good", info("erase")), close);
  fill(drawer, head, h("p", { class: "faint" }, "Looking for everything that came from it..."));
  close.focus({ preventScroll: true });
  let found;
  try {
    found = await api.erasing(state.space, path);
  } catch (error) {
    if (head.isConnected) fill(drawer, head, h("p", { class: "problem", role: "alert" }, error.message));
    return;
  }
  if (!head.isConnected) return;
  const part = (title, items, note) => items.length > 0 && h("section", null, h("h3", null, title), note && h("p", { class: "faint" }, note), h("ul", { class: "notes" }, items.map((item) => h("li", null, item))));
  const source = (name) => h("a", { class: "path", href: link("source", name) }, name.split("/").at(-1));
  const problem = h("p", { class: "problem", hidden: true, role: "alert" });
  const typed = h("input", { type: "text", id: "erase-word", autocomplete: "off", spellcheck: "false", oninput: () => { button.disabled = !ready(); } });
  const ready = () => typed.value.trim().toLowerCase() === "erase";
  const submit = async () => {
    if (!ready() || button.disabled) return;
    button.disabled = typed.disabled = true;
    fill(button, "Erasing...");
    try {
      await api.erase(state.space, path, found.key);
    } catch (error) {
      typed.disabled = false;
      fill(button, icon("erase"), "Erase for good");
      button.disabled = !ready();
      problem.hidden = false;
      fill(problem, error.message);
      return;
    }
    closeDrawer();
    toast(`Erased ${count(found.versions.length, "source")} and ${count(found.claims.length, "claim")}`);
    history.replaceState(null, "", link("recent"));
    await refresh();
    await draw();
  };
  const button = h("button", { class: "danger", disabled: true, onclick: submit }, icon("erase"), "Erase for good");
  drawer.onkeydown = (event) => {
    if (event.key === "Enter" && event.target === typed) submit();
  };
  fill(drawer, head,
    part(count(found.versions.length, "source"), found.versions.map(source), found.versions.length > 1 && "This version of the file and every older one."),
    part(count(found.claims.length, "claim"), found.claims.map((claim) => [inline(claim.text), h("span", { class: "faint" }, ` On ${titleOf(claim.page)}`)])),
    found.earlier > 0 && h("p", { class: "faint" }, `${count(found.earlier, "claim")} that no page has now ${found.earlier === 1 ? "goes" : "go"} too.`),
    found.pointed > 0 && h("p", { class: "faint" }, `${count(found.pointed, "claim")} ${found.pointed === 1 ? "stays" : "stay"}, since the newest version of the file still says the same.`),
    part("Distilled again", found.again.map(source), "Some of these claims came from here too."),
    part("Not erased", [...found.others.map(source), ...found.pages.map((page) => h("a", { href: link("page", page) }, titleOf(page)))], "These have some of the same lines."),
    found.debug_until && h("p", { class: "callout" }, `The debug log can quote it until ${found.debug_until}, when the last of it is deleted. To be rid of it now, delete logs/debug in knowr's data folder.`),
    found.pushed && h("p", { class: "callout" }, "This space was pushed to another git repository, which keeps its copy."),
    h("div", { class: "add-form" },
      h("p", null, "This can't be undone. It doesn't reach backups, copies of this space, other spaces, or what a model's provider was sent."),
      h("label", { for: "erase-word" }, "Type erase to go on"), typed, problem, h("div", { class: "buttons" }, button)));
}

export async function openClaim(id, from) {
  document.querySelector(".claim.open")?.classList.remove("open");
  from?.classList.add("open");
  opener = from ?? null;
  showsClaim = true;
  drawer.hidden = false;
  const close = h("button", { class: "quiet", "aria-label": "Close", onclick: closeDrawer }, icon("close"));
  const head = h("header", null, h("code", null, id), close);
  fill(drawer, head, h("p", { class: "faint" }, "Loading..."));
  close.focus({ preventScroll: true });
  let claim;
  try {
    claim = await api.claim(state.space, id);
  } catch (error) {
    if (head.isConnected) fill(drawer, head, h("p", { class: "problem" }, error.message));
    return;
  }
  if (!head.isConnected) return;
  const [now, ...earlier] = claim.versions;
  fill(drawer, head,
    h("p", { class: "lead" }, inline(now.text)),
    h("p", { class: "facts" },
      h("span", { class: "with-info" }, strength(now), info("strength")),
      now.valid_from && h("span", null, `True from ${date(now.valid_from)}`),
      now.valid_until && h("span", null, `until ${date(now.valid_until)}`),
      h("span", { title: full(now.recorded) }, `Added ${date(now.recorded)}`)),
    now.status === "archived" && h("p", { class: "callout with-info" }, `Archived ${date(now.archived)}. Searches and agents leave it out.`, info("archive")),
    !["current", "archived"].includes(now.status) && h("p", { class: "callout" }, `This claim was ${now.status === "replaced" ? "replaced" : "removed"}.`, now.reason && ` ${now.reason}`),
    h("p", null, "On ", h("a", { href: link("page", claim.page) }, titleOf(claim.page)), claim.section.length > 0 && `, under ${claim.section.join(" > ")}`),
    ["current", "archived"].includes(now.status) && h("p", { class: "aside" }, archiver(id, now.status === "archived", "one claim")),
    claim.disputes.length > 0 && h("section", null, h("h3", null, "Disputed with ", info("dispute")),
      claim.disputes.map((rival) => h("button", { class: "claim", onclick: () => openClaim(rival.id) }, h("span", { class: "words" }, inline(rival.text))))),
    claim.sources.length > 0 && h("section", null, h("h3", null, claim.sources.length === 1 ? "Source" : "Sources"), claim.sources.map((source) => quote(source, source.quote))),
    earlier.length > 0 && h("section", null, h("h3", null, "Earlier versions ", info("history")),
      h("ol", { class: "history" }, earlier.map((version) => h("li", null,
        h("p", null, inline(version.text)),
        h("p", { class: "faint" }, date(version.recorded), version.ended && ` to ${date(version.ended)}`, version.reason && `. ${version.reason}`))))));
}
