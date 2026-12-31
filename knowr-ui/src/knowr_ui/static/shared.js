// What the user's devices share: the Shared page, a shared space's page, the pages in it, and the dialog that shares pages.

import * as api from "./api.js";
import { draw, go, link, press, refresh, state, titleOf, toast } from "./app.js";
import { redraw, typed } from "./clients.js";
import { asking, SHARING } from "./configure.js";
import { guide } from "./connect.js";
import { count, fill, fold, full, h, icon, inline, stacked, titled } from "./dom.js";
import { info, KINDS, mainPage } from "./help.js";
import { empty, heading, kind, read } from "./views.js";

const CAN = { read: "Read only", add: "Can add" };
const ANSWERS = {
  offered: (name) => h("span", { class: "chip change", title: `It gets nothing until someone accepts it on ${name}, on the Shared page there` }, "Not accepted yet"),
  accepted: () => h("span", { class: "chip add" }, "Accepted"),
  declined: () => h("span", { class: "chip remove" }, "Declined"),
};
/** How the Shared page lists things, and the words it's narrowed by. */
const view = { by: "space", words: "" };
/** What the dialog says of what a device learns later, by how it shares. */
const LATER = {
  automatic: "What's added to these pages later goes there too, and so do new subpages.",
  ask_first: "What's added to these pages later, or to new subpages, waits on the Review page until you share it.",
  off: "What's added to these pages later stays here.",
};
const joined = (names) => names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;
const folder = (path) => `${path.replace(/\.md$/, "")}/`;
const newest = (pages) => pages.map((page) => page.changed).filter(Boolean).sort((one, other) => new Date(one) - new Date(other)).at(-1);
const moment = (iso) => iso ? stacked(iso) : "-";

/** The device whose own space this is, if it's one of the user's. */
export const deviceOf = (space = state.space) => state.spaces.find((one) => one.name === space)?.device ?? null;
/** What a device shares with each of its shared spaces. */
const sharingOf = (device) => device ? state.shares.sharing.filter((item) => item.device === device) : [];
/** The shared spaces that a page of a space's is in, each with the shared page it's there with: itself, or its main page. */
export const sharedIn = (path, space = state.space) => sharingOf(deviceOf(space)).flatMap((item) => {
  const page = item.not_shared ? null : item.pages.find((one) => one.path === path || path.startsWith(folder(one.path)));
  return page ? [{ item, page }] : [];
});
/** The icon of a page that's shared, which says where. */
export const sharedSign = (path) => {
  const found = sharedIn(path);
  const text = `Shared in ${joined(found.map(({ item }) => item.space))}`;
  return found.length > 0 && h("span", { class: "shared-sign", role: "img", title: text, "aria-label": text }, icon("users"));
};
/** The offers that nobody here answered yet. */
export const offered = () => state.shares.offers.filter((offer) => !offer.declined);

const placed = (space, path) => link("shared", space.id, ...(path ? [path] : []));
const opens = (space) => space.told ? `#/${[space.name, "pages"].map(encodeURIComponent).join("/")}` : placed(space);
const again = async () => { await refresh(); await draw(); soon(); };
/** Whether the page can be drawn again without getting in the way of what the person is doing on it. */
export const idle = () => state.view === "shared" && !document.querySelector("dialog, main :is(input, select):focus, main .controls > span");
/** Draws the page again a little later, since another device can take a few seconds to have a change. */
const soon = () => [2500, 6000].forEach((wait) => setTimeout(async () => {
  if (state.view === "shared" && await refresh().catch(() => false) && idle()) draw();
}, wait));

// The Shared page

export async function sharedView(id, path) {
  await refresh();
  const space = id && state.shares.spaces.find((one) => one.id === id && !one.told);
  if (space) return space.pages.some((page) => page.path === path) ? pageIn(space, path) : spaceView(space);
  if (id) history.replaceState(null, "", link("shared"));
  const place = h("div");
  const show = () => redraw(place, () => fill(place, listed()));
  const words = h("input", { type: "search", value: view.words, placeholder: "Find a page, space, or device", "aria-label": "Find a page, space, or device", ...typed, oninput: () => { view.words = words.value.trim().toLowerCase(); show(); } });
  const by = ["space", "page"].map((one) => h("button", { "aria-pressed": String(view.by === one), onclick: () => {
    view.by = one;
    by.forEach((button, at) => button.setAttribute("aria-pressed", String(["space", "page"][at] === one)));
    show();
  } }, `By ${one}`));
  show();
  const any = state.shares.spaces.length > 0;
  return h("div", { class: "column wide" },
    heading(["Shared ", info("shared")], "The pages your devices share, in spaces you name, and who gets them.", any && h("button", { class: "primary", onclick: () => openShare({ fresh: true }) }, icon("plus"), "New shared space")),
    state.shares.offers.map(offerBox),
    state.shares.coming.map(comingLine),
    state.shares.sharing.filter((item) => item.lost.length > 0 && !item.not_shared).map((item) => lostLine(item, link("shared", item.space_id))),
    any ? [h("div", { class: "devices-bar" }, h("div", { class: "segments" }, by), words, guide("spaces.md#share-pages", "Sharing pages")), place]
      : offered().length === 0 && empty("Nothing is shared yet", "A shared space is a set of pages you pick, for the devices you pick. The pages stay where they are, and the space keeps up with them.", h("button", { class: "primary", onclick: () => openShare({ fresh: true }) }, icon("plus"), "New shared space")));
}

/** A space that another device offers this one, which gets nothing of it until someone accepts it. */
function offerBox(offer) {
  const adds = offer.permissions.includes("tell"), here = deviceOf(state.defaultSpace) ?? "this device";
  const answer = (accept) => async (event) => {
    if (await press(event.currentTarget, () => api.answerOffer({ space: offer.id, accept }), accept ? `Accepted. ${offer.name} is copied to ${here} now.` : `Declined ${offer.name}`)) await again();
  };
  if (offer.declined) return h("p", { class: "declined" }, `You declined ${offer.name} from ${offer.kept_on}. `, state.user.admin && h("button", { class: "link", onclick: answer(true) }, "Accept it"));
  const row = (name, ...text) => h("div", null, h("dt", null, name), h("dd", null, text));
  return h("section", { class: "box offer" },
    h("h2", null, icon("users"), `${offer.kept_on} offers you ${offer.name}`),
    offer.description && h("p", { class: "faint" }, offer.description),
    h("dl", { class: "facts-list" },
      row("What you get", `${count(offer.pages, "page")} with ${count(offer.claims, "claim")}, and what's added later`),
      row("What you can do", offer.kind === "shared" ? (adds ? "Read it, and add pages of yours. None of yours goes there until you pick it." : "Read it. Nothing of yours goes there.") : "Read it, here too while the other device is off."),
      row("Who can read it", `You and the agents on ${here}`)),
    h("p", { class: "faint" }, `Nothing is copied to ${here} until you accept.`),
    state.user.admin ? h("div", { class: "controls" }, h("button", { class: "primary", onclick: answer(true) }, "Accept"), h("button", { onclick: answer(false) }, "Decline"))
      : h("p", { class: "faint" }, "An administrator of this knowr can accept it."));
}

/** A space that someone here accepted, whose copy hasn't come yet. */
function comingLine(space) {
  const leave = async (event) => {
    if (await press(event.currentTarget, () => api.answerOffer({ space: space.id, accept: false }), `Left ${space.name}`)) await again();
  };
  return h("p", { class: "declined" }, `You accepted ${space.name}, and its copy hasn't come from ${space.url} yet. `, state.user.admin && h("button", { class: "link", onclick: leave }, "Leave it"));
}

/** Says that a device's pages have to be picked again, since it couldn't share in a space for a while. */
const lostLine = (item, href) => h("p", { class: "callout" }, `${joined(item.lost.map((page) => page.title))} ${item.lost.length === 1 ? "isn't" : "aren't"} shared in `, href ? h("a", { href }, item.space) : item.space, ` now, since what ${item.device} may do there changed, or it was restored from a backup. To share ${item.lost.length === 1 ? "it" : "them"} again, add ${item.lost.length === 1 ? "it" : "them"} again. `,
  h("button", { class: "link", onclick: async (event) => {
    if (await press(event.currentTarget, () => api.changeSharing({ device: item.device_id, space: item.space_id, take: item.lost.map((page) => page.path) }), "Dismissed")) await again();
  } }, "Dismiss"));

/** What to say once a device stopped sharing something, which the knowr that keeps the space may not have heard. */
const stopped = (text) => (found) => !found.still_there ? text : `${text}. ${found.space} still has it${found.problem ? `: ${found.problem}` : " until the device that keeps it hears of that"}.`;

/** The names of who gets a space, each with what it said if that isn't yes. */
const getters = (space) => space.kept_on ? h("span", { class: "faint" }, `Set on ${space.kept_on}`) : space.devices.length === 0 ? h("span", { class: "faint" }, "No device")
  : space.devices.map((device, at) => [at > 0 && ", ", device.name, ["offered", "declined"].includes(device.answer) && [" ", ANSWERS[device.answer](device.name)]]);
const waitingIn = (space) => state.shares.sharing.filter((item) => item.space_id === space.id).reduce((sum, item) => sum + item.waiting.length, 0);
const nameCell = (space) => h("td", null, h("a", { href: opens(space) }, space.name), h("small", { class: "faint" }, space.kept_on ? `Kept on ${space.kept_on}` : space.told ? "Devices tell it directly" : space.description));

function listed() {
  const matching = (...texts) => !view.words || texts.join("\n").toLowerCase().includes(view.words);
  const { spaces } = state.shares;
  const table = (heads, rows) => rows.length === 0 ? h("p", { class: "faint" }, view.words ? "Nothing matches." : "No pages are shared yet.") : h("div", { class: "box page-list shared-list" }, h("table", null, h("thead", null, h("tr", null, heads.map(([name, look]) => h("th", { scope: "col", class: look }, name)))), h("tbody", null, rows)));
  const lead = (href, ...cells) => h("tr", { onclick: (event) => { if (!event.target.closest("a, button")) location.hash = href; } }, cells);
  if (view.by === "space") {
    return table([["Space"], ["Pages", "amount"], ["Who gets it"], ["Changed", "when"]], spaces.filter((space) => matching(space.name, space.description, space.kept_on ?? "", ...space.devices.map((device) => device.name), ...space.pages.map((page) => page.title))).map((space) => {
      const waiting = waitingIn(space);
      return lead(opens(space), nameCell(space), h("td", { class: "amount" }, space.pages.length.toLocaleString(), waiting > 0 && h("small", null, h("a", { href: link("review") }, `${count(waiting, "claim")} to review`))), h("td", null, getters(space)), h("td", { class: "when" }, moment(newest(space.pages))));
    }));
  }
  const rows = spaces.filter((space) => !space.told).flatMap((space) => space.pages.map((page) => ({ space, page }))).filter(({ space, page }) => matching(page.title, page.path, space.name, ...page.devices))
    .sort((one, other) => one.page.title.localeCompare(other.page.title) || one.space.name.localeCompare(other.space.name));
  return table([["Page"], ["Shared in"], ["From"], ["Changed", "when"]], rows.map(({ space, page }) => lead(placed(space, page.path),
    h("td", null, h("a", { href: placed(space, page.path) }, page.title)), h("td", null, h("a", { href: placed(space) }, space.name)), h("td", null, joined(page.devices)), h("td", { class: "when" }, moment(page.changed)))));
}

// A shared space

function spaceView(space) {
  // A device with a knowr of its own shares from there, unless it has pages shared from here too.
  const apart = new Set(space.devices.filter((device) => device.answer).map((device) => device.id));
  const mine = state.shares.sharing.filter((item) => item.space_id === space.id && (item.pages.length > 0 || !apart.has(item.device_id)));
  const adds = mine.filter((item) => !item.not_shared);
  const back = h("p", { class: "path" }, h("a", { href: link("shared") }, "Shared"));
  return h("div", { class: "column wide" },
    h("header", { class: "heading page" }, h("div", null, back, h("h1", null, space.name),
      space.description && h("p", null, space.description),
      h("p", { class: "facts" }, h("span", null, space.kept_on ? `Kept on ${space.kept_on}` : "Kept on this device"), space.checked && h("span", null, `Checked ${full(space.checked)}`))),
      h("div", { class: "controls" }, adds.length > 0 && h("button", { class: "primary", onclick: () => openShare({ space: space.id, device: adds.find((item) => item.device === deviceOf())?.device ?? adds[0].device }) }, icon("plus"), "Add pages"))),
    mine.filter((item) => item.problem).map((item) => h("p", { class: "callout" }, `What ${item.device} shares there may be out of date: ${item.problem}.`)),
    mine.filter((item) => !item.current && !item.problem).map((item) => h("p", { class: "callout" }, `${space.kept_on} hasn't taken in the latest of what ${item.device} shares.`)),
    pagesIn(space, mine),
    !space.kept_on && [h("h2", { class: "group" }, "Who gets it"), devicesIn(space)],
    mine.map((item) => ownPart(space, item)),
    ending(space));
}

function pagesIn(space, mine) {
  const stops = (page) => mine.filter((item) => item.pages.some((one) => one.there === page.path));
  const stop = (item, page) => h("button", { class: "link", onclick: async (event) => {
    if (await press(event.currentTarget, () => api.changeSharing({ device: item.device_id, space: item.space_id, take: item.pages.filter((one) => one.there === page.path).map((one) => one.path) }), stopped(`${item.device} stopped sharing ${page.title} in ${space.name}`))) await again();
  } }, mine.length > 1 ? `Stop sharing from ${item.device}` : "Stop sharing");
  if (space.pages.length === 0) return h("div", { class: "box" }, h("p", { class: "none" }, "No pages yet."));
  const row = (page) => h("tr", { onclick: (event) => { if (!event.target.closest("a, button")) go("shared", space.id, page.path); } },
    h("td", null, h("a", { href: placed(space, page.path) }, page.title), mainPage(page.path, space.pages) && h("small", { class: "faint" }, `Part of ${mainPage(page.path, space.pages).title}`)),
    h("td", null, joined(page.devices)), h("td", { class: "amount" }, page.claims.toLocaleString()), h("td", { class: "when" }, moment(page.changed)), h("td", { class: "act" }, stops(page).map((item) => stop(item, page))));
  return h("div", { class: "box page-list shared-list" }, h("table", null, h("thead", null, h("tr", null, h("th", { scope: "col" }, "Page"), h("th", { scope: "col" }, "From"), h("th", { scope: "col", class: "amount" }, "Claims"), h("th", { scope: "col", class: "when" }, "Changed"), h("th", { scope: "col" }))), h("tbody", null, space.pages.map(row))));
}

/** The devices that get a space, what each can do there, and what it said, for who manages the space to change. */
function devicesIn(space) {
  const place = h("div");
  const set = async (device, permissions, message) => {
    try {
      await api.changeDevice(device.id, { spaces: { [space.name]: permissions } });
      toast(message);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    await again();
  };
  const can = (device) => {
    const now = device.permissions.includes("tell") ? "add" : "read";
    if (device.here || !space.manages) return CAN[now];
    return h("select", { "aria-label": `What ${device.name} can do in ${space.name}`, onchange: (event) => { event.target.disabled = true; set(device, event.target.value === "add" ? ["ask", "tell"] : ["ask"], `${device.name}: ${CAN[event.target.value]}`); } },
      Object.entries(CAN).map(([value, name]) => h("option", { value, selected: value === now }, name)));
  };
  const status = (device) => device.here ? h("span", { class: "faint" }, "Keeps it") : device.answer ? ANSWERS[device.answer](device.name) : h("span", { class: "faint", title: "Its agents use this knowr, so there's nothing to copy or accept" }, "Uses it from here");
  const several = new Set(space.devices.map((device) => device.user)).size > 1;
  const show = (others) => fill(place, h("table", null, h("thead", null, h("tr", null, ["Device", "Can", "Status", ""].map((head) => h("th", { scope: "col" }, head)))), h("tbody", null, space.devices.map((device) => h("tr", null, h("td", null, h("strong", null, device.name), several && ` (${device.user})`), h("td", null, can(device)), h("td", null, status(device)),
    h("td", { class: "act" }, !device.here && space.manages && h("button", { class: "link", onclick: (event) => { event.target.disabled = true; set(device, [], `${device.name} doesn't get ${space.name} now`); } }, "Take away")))))),
    others.length > 0 && h("select", { class: "adding", "aria-label": `Add a device to ${space.name}`, onchange: (event) => { event.target.disabled = true; const device = others.find((one) => one.id === event.target.value); set(device, null, `${device.name} gets ${space.name} now`); } }, h("option", { value: "" }, "Add device"), others.map((device) => h("option", { value: device.id }, device.name))));
  show([]);
  if (space.manages) api.devices().then(({ devices }) => show(devices.filter((device) => space.name in device.can_have && !space.devices.some((one) => one.id === device.id))), () => {});
  return h("div", { class: "box who-gets" }, place);
}

/** What one of the user's devices shares there: what happens to what it learns, and what's kept back. */
function ownPart(space, item) {
  const title = h("h2", { class: "group" }, `What ${item.device} shares`);
  if (item.not_shared) return [title, h("p", { class: "faint" }, `Nothing goes from ${item.device}: ${item.not_shared}.`)];
  const change = async (body, message) => {
    try {
      const found = await api.changeSharing({ device: item.device_id, space: item.space_id, ...body });
      toast(body.take ? stopped(message)(found) : message);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    await again();
  };
  /** Changes what happens to what the device learns, once the person saw what was held back and would go now. */
  const setMode = async (value) => {
    const body = { mode: value || null }, message = `Sharing from ${item.device}: ${SHARING[value] ?? `${normal}, the default`}`;
    try {
      await api.changeSharing({ device: item.device_id, space: item.space_id, ...body });
      toast(message);
    } catch (error) {
      const going = error.data?.confirm;
      if (going && !await agreed(`Share this in ${space.name} now?`, going.slice(1), `Share ${count(going.length - 1, "claim")}`)) return draw();
      if (going) return change({ ...body, confirm: true }, message);
      toast(error.message, { bad: true });
    }
    await again();
  };
  if (item.pages.length === 0) return [title, item.lost.length > 0 ? lostLine(item) : h("p", { class: "faint" }, "Nothing yet. Add pages picks what goes there.")];
  const normal = SHARING[state.shares.default], gone = item.pages.filter((page) => page.gone);
  const mode = h("select", { "aria-label": `When ${item.device} learns more about these pages`, onchange: (event) => { event.target.disabled = true; setMode(event.target.value); } },
    h("option", { value: "", selected: !item.set }, `Default (${normal})`), Object.entries(SHARING).map(([value, name]) => h("option", { value, selected: item.set && value === item.mode }, name)));
  return [title, item.lost.length > 0 && lostLine(item), h("div", { class: "box own-part" },
    h("label", null, h("span", null, `When ${item.device} learns more about these pages`), mode),
    h("p", { class: "faint" }, { automatic: "It goes there by itself.", ask_first: "Each claim waits on the Review page until you share it.", off: "Nothing more goes there. What's there stays as it is, until it goes from your page." }[item.mode]),
    item.waiting.length > 0 && h("p", null, h("a", { href: link("review", `${item.device_id}-${item.space_id}`) }, `${count(item.waiting.length, "claim")} to review`)),
    item.secret > 0 && h("p", { class: "faint" }, `${count(item.secret, "claim")} ${item.secret === 1 ? "stays" : "stay"} out, since something in ${item.secret === 1 ? "it" : "them"} looks like a secret.`),
    gone.map((page) => h("p", { class: "callout" }, `${page.title} isn't on ${item.device} any more`, page.went.length > 0 && [", and its claims are now on ", joined(page.went.map((one) => one.title))], ". ", h("button", { class: "link", onclick: () => change({ take: [page.path] }, `Stopped sharing ${page.title}`) }, "Stop sharing it"))),
    item.kept_back.length > 0 && fold(`${item.device_id} ${item.space_id} kept`, "", titled("Kept back", "Claims on these pages that you don't share", count(item.kept_back.length, "claim")), () => item.kept_back.map((claim) =>
      h("div", { class: "fold-row" }, h("span", { class: "who" }, inline(claim.text)), h("button", { class: "link", onclick: () => change({ share: { [claim.claim]: claim.sha256 } }, `Shared in ${space.name}`) }, "Share")))))];
}

/** Asks about a list of claims, and says whether the answer is yes. */
const agreed = (question, lines, yes) => new Promise((resolve) => {
  const box = h("dialog", { class: "share", "aria-label": question, onclose: () => { box.remove(); resolve(box.returnValue === "yes"); } }, h("form", { method: "dialog" },
    h("h2", null, question), h("div", null, h("p", { class: "faint" }, "It was held back until now. What's learned later goes there by itself."), h("ul", { class: "to-share would-go" }, lines.map((line) => h("li", null, inline(line))))),
    h("div", { class: "controls" }, h("button", { value: "no" }, "Cancel"), h("button", { class: "primary", value: "yes" }, yes))));
  document.body.append(box);
  box.showModal();
});

/** Changing a space's name or deleting it, for who manages it, or leaving one that another device keeps. */
function ending(space) {
  if (space.kept_on) return state.user.admin && h("div", { class: "ending-space" }, asking(`Leave ${space.name}`, "danger", `Leave it? Its copy here goes, and so does what this device shared there.`, "Leave", async () => {
    await api.answerOffer({ space: space.id, accept: false });
    toast(`Left ${space.name}. You can accept it again on this page.`);
    await refresh();
    go("shared");
  }));
  if (!space.manages) return null;
  const name = h("input", { value: space.name, required: true, maxlength: "48", ...typed, autocapitalize: "words" }), about = h("input", { value: space.description, required: true, maxlength: "500", autocomplete: "off" });
  const save = async (event) => {
    event.preventDefault();
    if (await press(event.submitter, () => api.changeSharedSpace(space.id, { name: name.value.trim(), description: about.value.trim() }), "Saved")) await again();
  };
  return h("div", { class: "ending-space" }, fold(`${space.id} settings`, "", titled("Settings", "Its name, what it's for, and deleting it"), () => [
    h("form", { class: "space-names", onsubmit: save }, h("label", null, h("span", null, "Name"), name), h("label", null, h("span", null, "What it's for"), about), h("button", null, "Save")),
    asking("Delete shared space", "danger", `Delete ${space.name}? Every device loses it. The pages stay where they came from.`, "Delete", async () => { await api.removeSharedSpace(space.id); toast(`${space.name} is deleted`); await refresh(); go("shared"); })]));
}

/** A page as a shared space has it. */
async function pageIn(space, path) {
  const page = await api.page(space.id, path);
  const from = space.pages.find((one) => one.path === path)?.devices ?? [], own = deviceOf();
  return h("div", { class: "column" },
    h("header", { class: "heading page" }, h("div", null,
      h("p", { class: "path" }, h("a", { href: link("shared") }, "Shared"), " / ", h("a", { href: placed(space) }, space.name)), h("h1", null, page.title),
      h("p", { class: "facts" }, h("span", { class: "with-info" }, kind(page.kind), info(page.kind)), page.changed && h("span", null, `Changed ${full(page.changed)}`), from.length > 0 && h("span", null, `From ${joined(from)}`))),
      from.includes(own) && state.overview.pages.some((one) => one.path === path) && h("div", { class: "controls" }, h("a", { class: "button", href: link("page", path) }, icon("pages"), `Yours on ${own}`))),
    read(page, space.id));
}

// Sharing pages

/** The dialog that shares pages of a device's own space. It has all that would go there, for the person to untick what
 *  shouldn't. pages are picked already, space is a shared space's ID, and fresh makes a new one. */
export async function openShare({ pages = [], space = null, fresh = false, device = deviceOf() }) {
  let devices = [];
  try {
    if (!space) ({ devices } = await api.devices());
  } catch (error) {
    return toast(error.message, { bad: true });
  }
  const from = device ?? devices.find((one) => one.here && one.user === state.user.name)?.name;
  if (!from) return toast("This space is no device's own, so its pages can't be shared", { bad: true });
  const could = sharingOf(from).filter((item) => !item.not_shared);
  const inside = (item, path) => item.pages.some((one) => one.path === path || path.startsWith(folder(one.path)));
  const open = could.filter((item) => !pages.every((path) => inside(item, path)));
  // With several spaces to choose from, none is chosen until the person does.
  const chosen = { pages: new Set(pages), space: space ?? (fresh || open.length !== 1 ? null : open[0].space_id), asks: !space && !fresh && open.length > 1, kept: new Set(), found: null };
  const fixed = pages.length > 0, whose = state.spaces.find((one) => one.device === from)?.name;
  const own = fixed ? [] : (whose === state.space ? state.overview : await api.overview(whose)).pages.filter((page) => page.kind !== "policy");
  const item = () => could.find((one) => one.space_id === chosen.space);
  const problem = h("p", { class: "problem", role: "alert" }), going = h("div", { class: "going" }), where = h("div"), list = h("div", { class: "pick-pages" });
  const name = h("input", { required: true, maxlength: "48", placeholder: "Such as Workshop", ...typed, autocapitalize: "words" }), about = h("input", { maxlength: "500", placeholder: "What it's for (optional)", autocomplete: "off" });
  const others = devices.filter((one) => one.user === state.user.name && one.name !== from && !one.here), boxes = others.map((one) => h("input", { type: "checkbox", value: one.id, checked: others.length === 1 }));
  const can = h("select", { "aria-label": "What they can do" }, h("option", { value: "add" }, "Read it, and add pages of theirs"), h("option", { value: "read" }, "Only read it"));
  const button = h("button", { class: "primary", type: "submit" });

  const label = () => {
    const claims = chosen.found?.pages.flatMap((page) => page.claims).filter((claim) => !chosen.kept.has(claim.claim)).length ?? 0;
    fill(button, chosen.space || chosen.asks ? (claims ? `Share ${count(claims, "claim")}` : "Share") : claims ? `Make it, and share ${count(claims, "claim")}` : "Make it");
    button.disabled = chosen.asks || (chosen.pages.size > 0 ? claims === 0 : Boolean(chosen.space));
  };
  let turn = 0, called = null;
  /** Reads what would go there, and shows it. */
  const look = async () => {
    const now = ++turn;
    if (chosen.pages.size === 0) {
      chosen.found = null;
      fill(going);
      return label();
    }
    button.disabled = true;
    try {
      const found = await api.previewSharing([...chosen.pages], from, chosen.space);
      if (now !== turn) return;
      chosen.found = found;
      for (const claim of found.pages.flatMap((page) => page.claims)) if (claim.kept_back) chosen.kept.add(claim.claim);
      fill(problem);
    } catch (error) {
      if (now !== turn) return;
      chosen.found = null;
      fill(problem, error.message);
    }
    showGoing();
    label();
  };
  const showGoing = () => {
    const found = chosen.found;
    if (!found) return fill(going);
    const total = found.pages.reduce((sum, page) => sum + page.claims.length, 0);
    const claimBox = (claim) => h("li", null, h("label", null, h("input", { type: "checkbox", checked: !chosen.kept.has(claim.claim), onchange: (event) => { chosen.kept[event.target.checked ? "delete" : "add"](claim.claim); label(); } }), h("span", { class: "words" }, inline(claim.text))));
    fill(going, h("h3", null, "What goes there"), h("p", { class: "faint" }, total ? "Untick what you don't want to share. It stays kept back, and so does whatever replaces it. " + LATER[sharingOf(from).find((item) => item.space_id === chosen.space)?.mode ?? state.shares.default] : "There's nothing to share on it."),
      found.pages.map((page) => h("details", { open: total <= 40 }, h("summary", null, icon("chevron"), h("strong", null, page.title), h("span", { class: "number" }, count(page.claims.length, "claim"))), h("ul", { class: "to-share" }, page.claims.map(claimBox)))),
      found.rules > 0 && h("p", { class: "faint" }, `${count(found.rules, "rule")} ${found.rules === 1 ? "stays" : "stay"} here. Rules aren't shared.`),
      found.secret > 0 && h("p", { class: "faint" }, `${count(found.secret, "claim")} ${found.secret === 1 ? "stays" : "stay"} here, since something in ${found.secret === 1 ? "it" : "them"} looks like a secret.`));
  };
  const showWhere = () => {
    const pick = !space && !fresh && could.length > 0 && h("label", null, h("span", null, "Shared space"), h("select", { onchange: (event) => { chosen.space = event.target.value || null; chosen.asks = false; chosen.kept.clear(); showWhere(); showPages(); look(); } },
      chosen.asks && h("option", { value: "", selected: true, disabled: true }, "Choose a space"), could.map((one) => { const there = fixed && pages.every((path) => inside(one, path)); return h("option", { value: one.space_id, selected: one.space_id === chosen.space, disabled: there }, there ? `${one.space} (it's there already)` : one.space); }), h("option", { value: "", selected: !chosen.space && !chosen.asks }, "New shared space")));
    const { devices: gets = [], kept_on: kept } = state.shares.spaces.find((one) => one.id === chosen.space) ?? {};
    const names = gets.filter((one) => one.name !== from).map((one) => one.name);
    fill(where, pick, chosen.asks ? null : chosen.space ? h("p", { class: "faint" }, kept ? `It goes to ${kept}, which keeps the space, and to the devices that get it there.` : names.length ? `${joined(names)} ${names.length === 1 ? "gets" : "get"} it.` : "No other device gets it yet.")
      : [h("label", null, h("span", null, "Name"), name), h("label", null, h("span", null, "Description"), about),
        h("fieldset", null, h("legend", null, "Who gets it"), others.length ? [others.map((one, at) => h("label", null, boxes[at], one.name)), h("label", { class: "can-do" }, h("span", null, "They can"), can), h("p", { class: "faint" }, "A device with a knowr of its own gets nothing until you accept it there.")] : h("p", { class: "faint" }, "You have no other device here yet. You can add them later."))]);
  };
  const showPages = () => {
    if (fixed) return;
    const words = h("input", { type: "search", placeholder: "Find a page", "aria-label": "Find a page", ...typed, oninput: () => rows() }), found = h("div", { class: "page-boxes" });
    const rows = () => {
      const wanted = words.value.trim().toLowerCase();
      const shown = own.filter((page) => !mainPage(page.path, own) && `${page.title} ${page.path} ${page.keywords.join(" ")}`.toLowerCase().includes(wanted)).sort((one, other) => chosen.pages.has(other.path) - chosen.pages.has(one.path) || one.title.localeCompare(other.title));
      fill(found, shown.map((page) => {
        const there = item() && inside(item(), page.path), under = own.filter((one) => one.path.startsWith(folder(page.path))).length;
        return h("label", null, h("input", { type: "checkbox", checked: there || chosen.pages.has(page.path), disabled: there, onchange: (event) => { chosen.pages[event.target.checked ? "add" : "delete"](page.path); look(); } }), h("span", null, page.title, h("small", { class: "faint" }, there ? "Shared already" : [KINDS[page.kind], count(page.claims, "claim"), under > 0 && `with ${count(under, "subpage")}`].filter(Boolean).join(", "))));
      }), shown.length === 0 && h("p", { class: "faint" }, wanted ? "No page matches." : "No pages yet."));
    };
    rows();
    fill(list, h("h3", null, `Pages on ${from}`), words, found);
  };
  const submit = async (event) => {
    event.preventDefault();
    button.disabled = true;
    fill(problem);
    let made = chosen.space;
    called ??= item()?.space;
    try {
      if (!made) {
        called = name.value.trim();
        const given = Object.fromEntries(others.filter((_, at) => boxes[at].checked).map((one) => [one.id, can.value === "add" ? ["ask", "tell"] : ["ask"]]));
        const owner = devices.find((one) => one.name === from && one.user === state.user.name);
        if (owner && !owner.here) given[owner.id] = ["ask", "tell"];
        made = chosen.space = (await api.newSharedSpace({ name: called, devices: given, ...(about.value.trim() && { description: about.value.trim() }) })).id;
      }
      if (chosen.pages.size) {
        const claims = chosen.found.pages.flatMap((page) => page.claims);
        await api.changeSharing({ device: chosen.found.device_id, space: made, add: [...chosen.pages], share: Object.fromEntries(claims.filter((claim) => !chosen.kept.has(claim.claim)).map((claim) => [claim.claim, claim.sha256])), keep: claims.filter((claim) => chosen.kept.has(claim.claim)).map((claim) => claim.claim) });
      }
    } catch (error) {
      await look();
      return fill(problem, error.message);
    }
    box.close();
    toast(chosen.pages.size ? `Shared in ${called}` : `Made ${called}`);
    await refresh();
    if (fixed || location.hash === link("shared", made)) await draw();
    else go("shared", made);
    soon();
  };
  const title = fixed ? `Share ${joined(pages.map(titleOf))}` : space ? `Add pages to ${item()?.space}` : "New shared space";
  const box = h("dialog", { class: "share", "aria-label": title, onclose: () => box.remove() }, h("form", { onsubmit: submit },
    h("h2", null, title), where, list, going, problem, h("div", { class: "controls" }, h("button", { type: "button", onclick: () => box.close() }, "Cancel"), button)));
  showWhere();
  showPages();
  document.body.append(box);
  box.showModal();
  await look();
}

/** Where a page is shared, with the button that shares it, for the top of the page. */
export function sharing(page) {
  if (!deviceOf() || page.kind === "policy" || page.is_archived) return {};
  const found = sharedIn(page.path);
  const stop = ({ item, page: main }) => h("button", { class: "link", onclick: async (event) => {
    if (await press(event.currentTarget, () => api.changeSharing({ device: item.device_id, space: item.space_id, take: [main.path] }), stopped(`Stopped sharing it in ${item.space}`))) await again();
  } }, "Stop sharing");
  return {
    button: h("button", { onclick: () => openShare({ pages: [page.path] }) }, icon("users"), "Share"),
    note: found.length > 0 && h("div", { class: "shared-note" }, found.map((one) => h("p", null, icon("users"), h("span", null, "Shared in ", h("a", { href: link("shared", one.item.space_id, page.path) }, one.item.space), one.page.path !== page.path && `, with ${one.page.title}`), one.page.path === page.path && stop(one)))),
  };
}
