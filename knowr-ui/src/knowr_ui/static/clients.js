// Clients: what each one may do, and in which spaces, on the Devices page and on Configuration's Clients tab.

import * as api from "./api.js";
import { press, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { connecting, copyable, guide } from "./connect.js";
import { box, date, fill, h, opening } from "./dom.js";
import { info } from "./help.js";

export const IN_SPACE = ["ask", "tell"];
const PERMISSIONS = ["ask", "tell", "distill", "rules", "vacuum", "copy"];
export const typed = { autocomplete: "off", autocapitalize: "none", spellcheck: "false" };

/** Sends a change, says what changed, and runs update to show how things are now. */
export const changing = (update) => async (send, message) => {
  try {
    await send();
    toast(message);
  } catch (error) {
    toast(error.message, { bad: true });
  }
  await update();
};

export const table = (heads, rows, look = "") => h("table", { class: look }, h("thead", null, h("tr", null, heads.map((head) => h("th", { scope: "col", class: PERMISSIONS.includes(head) ? "permission" : null }, head)))), h("tbody", null, rows));

/** A check box for a permission. note says more about it, and idle why it has no effect. The others in its table wait
 *  until a change is saved. */
export const permitted = (permission, whose, { on, fixed, note, idle, change }) => h("input", {
  type: "checkbox", checked: on, disabled: fixed, class: on && idle ? "idle" : null, title: (on && idle && `No effect: ${idle}`) || idle || note || null, "aria-label": `${permission} for ${whose}`,
  onchange: (event) => {
    for (const box of event.target.closest("table").querySelectorAll("input")) box.disabled = true;
    change(event.target.checked);
  },
});

/** What a device can do in each space it has, as far as its user's role lets it, its own first. */
export const applying = (device) => new Map([...(device.space ? [[device.space, IN_SPACE]] : []),
  ...Object.entries(device.spaces).map(([space, permissions]) => [space, permissions.filter((permission) => device.can_have[space]?.includes(permission))])]);
export const having = (device, permission) => [...applying(device)].filter(([, permissions]) => permissions.includes(permission)).map(([space]) => space);

/** What a client was given in a space. */
const givenIn = (client, space) => client.spaces[space] ?? client.every_space;

/** A row for each space that a client could have, and one for new ones, each with a check box for each permission that its
 *  type can have. They change it at once. */
export function permissionTable(client, device, { types, needs }, change) {
  const { most, on_device: placed, shared } = types[client.type], can = device && applying(device);
  const spaces = device ? [...can.keys()] : [...new Set([...(shared ? state.spaces.map((space) => space.name) : []), ...Object.keys(client.spaces)])];
  const every = "New spaces";
  const boxes = (called, given, idle, send) => most.map((permission) => {
    const on = given.includes(permission), next = most.filter((one) => one === permission ? !on : given.includes(one)), none = idle(permission), where = called === every ? every.toLowerCase() : called;
    return h("td", { class: "permission", "data-label": permission }, permitted(permission, `${client.name} in ${called}`, { on, fixed: Boolean(none) && !on, idle: none,
      change: () => change(() => api.changeClient(client.id, send(next)), next.length ? `${client.name} can ${next.join(", ")} in ${where}` : `${client.name} can't use ${where} now`) }));
  });
  const lacking = (space) => (permission) => {
    const needed = needs[permission] ?? [permission], lacks = can ? needed.filter((one) => !can.get(space).includes(one)) : [];
    return lacks.length ? `${device.name} can't ${lacks.join(" or ")} in ${space}` : null;
  };
  const rows = spaces.map((space) => h("tr", null, h("th", { scope: "row" }, space), boxes(space, givenIn(client, space), lacking(space), (next) => ({ spaces: { [space]: next } }))));
  if (placed || shared) rows.push(h("tr", { class: "every" }, h("th", { scope: "row" }, every), boxes(every, client.every_space, () => null, (next) => ({ every_space: next }))));
  return table(["Space", ...most], rows, "client-permissions");
}

/** What to ask before a client is removed. */
const removing = (client) => client.type === "vacuum" ? "Remove this client? What it sent stays, and a vacuum you add for the same device goes on from there. To only change its token, regenerate it." : "Remove this client?";

/** A form that adds a client in this space, of any type that works for one user, except one that copies for another
 *  knowr, which knowr link connects from there. added takes the client and its token. */
function adding(types, added) {
  const name = h("input", { required: true, maxlength: "64", placeholder: "such as codex", ...typed });
  const kind = h("select", { onchange: () => show() }, Object.keys(types).filter((type) => !types[type].shared && type !== "copy").map((type) => h("option", { value: type }, type)));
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

/** The Clients tab: each client, the steps that connect an agent, and a form that adds a client. The row of the client
 *  with this ID is open at first. */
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
        client.expires && h("span", { class: "faint" }, `Expires ${date(client.expires)}`)),
      made?.client.id === client.id && token(),
      h("div", { class: "grids" }, permissionTable(client, device, data, change))];
  };

  const draw = () => {
    const focused = place.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    const several = new Set(data.clients.map((client) => client.user).filter(Boolean)).size > 1;
    const rows = data.clients.map((client) => opening(open === client.id, () => { open = open === client.id ? null : client.id; draw(); }, { name: client.name, "data-reveal": client.id === wanted ? "center" : null },
      [h("code", null, client.id), ...(several ? [client.user ?? "Everyone"] : []), client.device ?? "None", client.type, [date(client.created), client.expired && h("span", { class: "problem" }, " Expired")]], () => settings(client)));
    fill(place, rows.length ? table(["Name", "Client ID", ...(several ? ["User"] : []), "Device", "Type", "Added"], rows, "overview clients") : h("p", { class: "none" }, "No clients yet."));
    if (focused) place.querySelector(`[aria-label="${CSS.escape(focused)}"]`)?.focus();
  };

  const [agents] = await Promise.all([api.setups(), load()]);
  draw();
  return [
    box(["Clients ", info("clients")], { beside: guide("connecting-agents.md#your-clients", "Clients, and what each may do") }, place),
    box("Connect an agent", {}, connecting(agents)),
    box("Add a client", {}, adding(data.types, show)),
  ];
}
