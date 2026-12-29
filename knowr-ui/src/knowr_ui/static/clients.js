// Clients: what each one may do, and in which spaces, on the Devices page and on Configuration's Clients tab.

import * as api from "./api.js";
import { confirming, press, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { connecting, copyable, guide } from "./connect.js";
import { box, fill, fold, full, h, icon, opening, titled } from "./dom.js";
import { info } from "./help.js";

export const IN_SPACE = ["ask", "tell"];
const PERMISSIONS = ["ask", "tell", "distill", "rules", "vacuum", "copy", "share"];
export const typed = { autocomplete: "off", autocapitalize: "none", spellcheck: "false" };

/** Sends a change, says what changed, and runs update to show how things are now. One that devices would share more by
 *  itself after is sent again once the person confirms it. */
export const changing = (update) => async (send, message) => {
  try {
    if (await confirming(send, "Share")) toast(message);
  } catch (error) {
    toast(error.message, { bad: true });
  }
  await update();
};

export const table = (heads, rows, look = "") => h("table", { class: look }, h("thead", null, h("tr", null, heads.map((head) => h("th", { scope: "col", class: PERMISSIONS.includes(head) ? "permission" : null }, head)))), h("tbody", null, rows));

/** A check box for a permission. key names it among all on the page, for redraw. note says more about it, and idle why
 *  it has no effect: a lock takes its place when it's off. The others with it wait until a change is saved. */
export const permitted = (permission, whose, { key, on, fixed, note, idle, change }) => idle && !on
  ? h("span", { class: "lock", role: "img", title: idle, "aria-label": `${permission} for ${whose}: ${idle}` }, icon("lock"))
  : h("input", {
    type: "checkbox", "data-key": `${key} ${permission}`, checked: on, disabled: fixed, class: idle ? "idle" : null, title: (idle && `No effect: ${idle}`) || note || null, "aria-label": `${permission} for ${whose}`,
    onchange: (event) => {
      event.target.dataset.changed = "";
      for (const box of event.target.closest(".permissions").querySelectorAll("input")) box.disabled = true;
      change(event.target.checked);
    },
  });

/** How many of a list's rows show at first, and the lists that are shown whole. */
const LISTED = 8, whole = new Set();

/** A list's first rows, with a button for the rest of its spaces, or whatever noun says it has. around puts them in their
 *  table. */
export function listing(key, items, row, noun, around = (rows) => rows) {
  const place = h("div", { class: "listing" });
  const show = () => {
    const rows = (whole.has(key) || items.length <= LISTED + 1 ? items : items.slice(0, LISTED)).map(row), more = items.length - rows.length;
    fill(place, around(rows), more > 0 && h("button", { class: "link", onclick: () => { whole.add(key); show()[LISTED].querySelector("input, button")?.focus(); } }, `Show ${more} more ${noun}`));
    return rows;
  };
  show();
  return place;
}

/** Draws a place again, and puts the focus back on what has the same data-key, or on another box in its row if
 *  that's gone. */
export function redraw(place, draw) {
  const at = place.contains(document.activeElement) ? document.activeElement : place.querySelector("[data-changed]");
  const same = [at, ...at?.closest("tr, .fold-row")?.querySelectorAll("input") ?? []].map((one) => one?.dataset.key).filter(Boolean);
  draw();
  same.map((key) => place.querySelector(`[data-key="${CSS.escape(key)}"]`)).find(Boolean)?.focus();
}

/** Spaces' names in order: the user's, and then the others by name. */
const ordered = (names) => {
  const kind = new Map(state.spaces.map((space) => [space.name, space.kind]));
  return names.sort((one, other) => (kind.get(other) === "user") - (kind.get(one) === "user") || one.localeCompare(other));
};

/** What a device can do in each space it has, as far as its user's role lets it, its own first. */
export const applying = (device) => new Map([...(device.space ? [[device.space, IN_SPACE]] : []),
  ...ordered(Object.keys(device.spaces)).map((space) => [space, device.spaces[space].filter((permission) => device.can_have[space]?.includes(permission))])]);
export const having = (device, permission) => [...applying(device)].filter(([, permissions]) => permissions.includes(permission)).map(([space]) => space);

/** What a permission needs that a device doesn't have in a space where it has these. */
export const lacking = (has, permission, needs) => (needs[permission] ?? [permission]).filter((one) => !has.includes(one));

/** What a client was given in a space. */
export const givenIn = (client, space) => client.spaces[space] ?? client.every_space;

/** What a client may do: a row for each space that it could have, and one for new ones, each with a check box for each
 *  permission that its type can have. They change it at once. */
export function permissionTable(client, device, { types, needs }, change) {
  const { most, on_device: placed, shared } = types[client.type], can = device && applying(device);
  const spaces = device ? [...can.keys()] : ordered([...new Set([...(shared ? state.spaces.map((space) => space.name) : []), ...Object.keys(client.spaces)])]);
  const boxes = (key, called, given, idle, send) => most.map((permission) => {
    const on = given.includes(permission), next = most.filter((one) => one === permission ? !on : given.includes(one));
    return h("td", { class: "permission" }, permitted(permission, `${client.name} in ${called}`, { key: `${client.id} ${key}`, on, idle: idle(permission),
      change: () => change(() => api.changeClient(client.id, send(next)), next.length ? `${client.name} can ${next.join(", ")} in ${called}` : `${client.name} can't use ${called} now`) }));
  });
  const row = (space) => {
    const lacks = (permission) => can ? lacking(can.get(space), permission, needs) : [], missing = IN_SPACE.filter((one) => most.some((permission) => lacks(permission).includes(one)));
    return h("tr", null, h("th", { scope: "row" }, space, missing.length > 0 && h("small", null, `${device.name} can't ${missing.join(" or ")} here`)),
      boxes(space, space, givenIn(client, space), (permission) => lacks(permission).length > 0 && `${device.name} can't ${lacks(permission).join(" or ")} in ${space}`, (next) => ({ spaces: { [space]: next } })));
  };
  const fresh = (placed || shared) && h("tr", { class: "every" }, h("th", { scope: "row" }, "New spaces", h("small", null, `what it gets when ${device ? `${device.name} gets another space` : "there's another space"}`)),
    boxes("*", "new spaces", client.every_space, () => null, (next) => ({ every_space: next })));
  return listing(`${client.id} spaces`, spaces, row, "spaces", (rows) => table([`What ${client.name} can do in each space`, ...most], [rows, fresh], "permissions"));
}

/** What to ask before a client is removed. */
const removing = (client) => client.type === "vacuum" ? "Remove this client? What it sent stays, and a vacuum you add for the same device goes on from there. To only change its token, regenerate it." : "Remove this client?";

/** A form that adds a client in this space, of any type that works for one user, except one that copies for another
 *  knowr, which knowr link connects from there. added takes the client and its token. */
function adding(types, added) {
  const name = h("input", { required: true, maxlength: "64", placeholder: "such as codex", ...typed });
  const kind = h("select", { onchange: () => show() }, Object.keys(types).filter((type) => !types[type].shared && type !== "link").map((type) => h("option", { value: type }, type)));
  const expires = h("input", { type: "date", required: true });
  const more = h("div", { class: "given" });
  const note = h("p", { class: "faint" });
  let boxes = [];
  const show = () => {
    const { given, most, dated, on_device: placed } = types[kind.value];
    boxes = (most.length > 1 ? most : []).map((one) => h("input", { type: "checkbox", value: one, checked: given.includes(one) }));
    fill(more, boxes.map((one) => h("label", null, one, h("span", null, one.value))), dated && h("label", null, h("span", null, "Expires"), expires));
    fill(note, placed && "Its device's name goes in front of its own. ", `It can use the space ${state.space}. You'll see its token once.`);
  };
  show();
  const submit = async (event) => {
    event.preventDefault();
    const body = { name: name.value.trim(), type: kind.value, spaces: { [state.space]: boxes.length ? boxes.filter((one) => one.checked).map((one) => one.value) : types[kind.value].given } };
    if (types[kind.value].dated) body.expires = new Date(`${expires.value}T23:59:59`).toISOString();
    let made;
    if (!(await press(event.submitter, async () => (made = await api.addClient(body)), ({ client }) => `Added ${client.name}`))) return;
    name.value = "";
    await added(made);
  };
  return h("form", { class: "adding", onsubmit: submit },
    h("div", { class: "chooser" }, h("label", null, h("span", null, "Name"), name), h("label", null, h("span", null, "Type"), kind)), more,
    note, h("button", { class: "primary" }, "Add client"));
}

/** The Clients tab: each client, a form that adds a client, and the steps that connect an agent, which start closed. The
 *  row of the client with this ID is open at first. */
export async function clientsTab(wanted) {
  const place = h("div");
  let open = wanted, made = null, data;
  const load = async () => {
    const [{ devices, client_types: types, needs }, clients] = await Promise.all([api.devices(), api.clients()]);
    data = { devices, types, needs, clients: clients.sort((one, other) => one.name.localeCompare(other.name)) };
  };
  const update = async () => { await load(); draw(); };
  const change = changing(update);

  /** A new token, which shows only once. */
  const token = () => h("div", { class: "made" }, h("p", null, "Copy its token now. You won't be able to see it again."), copyable(made.token), h("button", { onclick: () => { made = null; draw(); } }, "Done"));
  const show = async (found) => {
    [made, open] = [found, found.client.id];
    await update();
    place.querySelector(".made").scrollIntoView({ block: "center" });
  };

  const settings = (client) => {
    const device = data.devices.find((one) => one.user === client.user && one.name === client.device);
    return [h("div", { class: "client-actions" },
        asking("Regenerate token", "", "The current token will stop working. Regenerate it?", "Regenerate", async () => { await show(await api.regenerateToken(client.id)); toast(`${client.name} has a new token`); }),
        asking("Remove client", "danger", removing(client), "Remove", async () => { await api.removeClient(client.id); toast(`Removed ${client.name}`); await update(); }),
        client.expires && h("span", { class: "faint" }, `Expires ${full(client.expires)}`)),
      made?.client.id === client.id && token(),
      permissionTable(client, device, data, change)];
  };

  const draw = () => {
    const several = new Set(data.clients.map((client) => client.user).filter(Boolean)).size > 1;
    const rows = data.clients.map((client) => opening(open === client.id, () => { open = open === client.id ? null : client.id; draw(); }, { name: client.name, "data-reveal": client.id === wanted ? "center" : null },
      [h("code", null, client.id), ...(several ? [client.user ?? "Everyone"] : []), client.device ?? "None", client.type, [full(client.created), client.expired && h("span", { class: "problem" }, " Expired")]], () => settings(client)));
    redraw(place, () => fill(place, rows.length ? table(["Name", "Client ID", ...(several ? ["User"] : []), "Device", "Type", "Added"], rows, "overview clients") : h("p", { class: "none" }, "No clients yet.")));
  };

  const [agents] = await Promise.all([api.setups(), load()]);
  draw();
  return [
    box(["Clients ", info("clients")], { beside: guide("connecting-agents.md#your-clients", "Clients, and what each may do") }, place),
    box("Add a client", {}, adding(data.types, show)),
    fold("connect an agent", "", titled("Connect an agent", "The steps for each kind of agent"), () => connecting(agents)),
  ];
}
