// Clients: what each one may do, and in which spaces, on the Devices page and on Configuration's Clients tab.

import * as api from "./api.js";
import { press, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { connecting, copyable, guide } from "./connect.js";
import { box, count, date, facts, fill, h, opening } from "./dom.js";
import { info } from "./help.js";

export const IN_SPACE = ["ask", "tell"];
export const ON_CLIENT = ["ask", "tell", "distill", "rules"];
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

export const table = (heads, rows, look = "") => h("table", { class: look }, h("thead", null, h("tr", null, heads.map((head) => h("th", { scope: "col", class: ON_CLIENT.includes(head) ? "permission" : null }, head)))), h("tbody", null, rows));

/** A check box for a permission. note says more about it, and idle why it has no effect. */
export const permitted = (permission, whose, { on, fixed, note, idle, change }) => h("input", {
  type: "checkbox", checked: on, disabled: fixed, class: on && idle ? "idle" : null, title: (on && idle && `No effect: ${idle}`) || idle || note || null, "aria-label": `${permission} for ${whose}`,
  onchange: (event) => { event.target.disabled = true; change(event.target.checked); },
});

/** What a device can do in each space it has, as far as its user's role lets it, its own first. */
export const applying = (device) => new Map([...(device.space ? [[device.space, IN_SPACE]] : []),
  ...Object.entries(device.spaces).map(([space, permissions]) => [space, permissions.filter((permission) => device.can_have[space]?.includes(permission))])]);
export const having = (device, permission) => [...applying(device)].filter(([, permissions]) => permissions.includes(permission)).map(([space]) => space);
/** The spaces of a client's that it can do something in, by what that needs of its device. */
const working = (client, device, permission, needs) => (needs[permission] ?? [permission]).map((needed) => having(device, needed)).reduce((all, some) => all.filter((space) => some.includes(space))).filter((space) => client.every_space || client.spaces.includes(space));

/** The spaces a client could have: its device's, or for one that's on no device, those of who is signed in. */
const possible = (device) => device ? [...applying(device).keys()] : state.spaces.map((space) => space.name);
const spacesOf = (client, device) => client.every_space ? possible(device) : client.spaces.filter((space) => possible(device).includes(space));

/** A check box for each permission that a client can have, by its name. They change it at once. */
export function permissionBoxes(client, device, { types, needs }, change) {
  const { most } = types[client.type], has = spacesOf(client, device);
  return new Map(most.filter((permission) => ON_CLIENT.includes(permission)).map((permission) => {
    const on = client.permissions.includes(permission), next = most.filter((one) => one === permission ? !on : client.permissions.includes(one));
    const works = device ? working(client, device, permission, needs) : has, needed = needs[permission] ?? [permission];
    return [permission, permitted(permission, client.name, { on, fixed: most.length === 1, note: `In ${works.join(", ")}`, idle: device && !works.length && `${device.name} can't ${needed.length > 1 ? "both " : ""}${needed.join(" and ")} in ${has.length === 1 ? has[0] : `any space that ${client.name} has`}`,
      change: () => change(() => api.changeClient(client.id, { permissions: next }), `${client.name} has ${next.join(", ")}`) })];
  }));
}

/** A check box for each space that a client could have, and one for every space. They change it at once. */
export function spaceBoxes(client, device, change) {
  const all = possible(device), has = spacesOf(client, device);
  const set = (body, message) => change(() => api.changeClient(client.id, body), message);
  const only = (space, on) => all.filter((one) => one === space ? on : has.includes(one));
  return h("fieldset", { class: "client-spaces" }, h("legend", null, `Spaces of ${client.name}`),
    h("label", null, h("input", { type: "checkbox", checked: client.every_space, "aria-label": `every space for ${client.name}`, onchange: (event) => set(event.target.checked ? { every_space: true } : { spaces: all }, `${client.name} has ${event.target.checked ? "every space, and new ones too" : `${count(all.length, "space")}, and no new ones`}`) }), "every space, new ones too"),
    all.map((space) => h("label", null, h("input", { type: "checkbox", checked: has.includes(space), disabled: client.every_space || (has.length === 1 && has[0] === space), "aria-label": `${space} for ${client.name}`, onchange: (event) => set({ spaces: only(space, event.target.checked) }, `${client.name} ${event.target.checked ? "has" : "doesn't have"} ${space}${event.target.checked ? "" : " now"}`) }), space)));
}

/** What to ask before a client is removed. */
export const removing = (client) => client.type === "vacuum" ? "Remove this client? What it sent stays, and a vacuum you add for the same device goes on from there. To only change its token, regenerate it." : "Remove this client?";

/** A form that adds a client in this space, of any type that works for one user, except one that copies for another
 *  knowr, which knowr link connects from there. added takes the client and its token. */
function adding(types, added) {
  const name = h("input", { required: true, maxlength: "64", placeholder: "such as codex-desk", ...typed });
  const kind = h("select", { onchange: () => show() }, Object.keys(types).filter((type) => !types[type].shared && type !== "copy").map((type) => h("option", { value: type }, type)));
  const expires = h("input", { type: "date", required: true });
  const more = h("div", { class: "given" });
  let boxes = [];
  const show = () => {
    const { given, most, dated } = types[kind.value];
    boxes = (most.length > 1 ? most : []).map((one) => h("input", { type: "checkbox", value: one, checked: given.includes(one) }));
    fill(more, boxes.map((one) => h("label", null, one, h("span", null, one.value))), dated && h("label", null, h("span", null, "Expires"), expires));
  };
  show();
  const submit = async (event) => {
    event.preventDefault();
    const body = { name: name.value.trim(), type: kind.value, spaces: [state.space] };
    if (boxes.length) body.permissions = boxes.filter((one) => one.checked).map((one) => one.value);
    if (types[kind.value].dated) body.expires = new Date(`${expires.value}T23:59:59`).toISOString();
    let made;
    if (!(await press(event.submitter, async () => { made = await api.addClient(body); }, `Added ${body.name}`))) return;
    name.value = "";
    await added(made);
  };
  return h("form", { class: "adding", onsubmit: submit },
    h("div", { class: "chooser" }, h("label", null, h("span", null, "Name"), name), h("label", null, h("span", null, "Type"), kind)), more,
    h("p", { class: "faint" }, `It can use the space ${state.space}. You'll see its token once.`), h("button", { class: "primary" }, "Add client"));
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
    const device = data.devices.find((one) => one.user === client.user && one.name === client.device), boxes = [...permissionBoxes(client, device, data, change)];
    return [made?.client.id === client.id && token(),
      h("div", { class: "grids" },
        h("div", null, h("h3", null, "Permissions"), boxes.length ? h("div", { class: "client-permissions" }, boxes.map(([permission, input]) => h("label", null, input, permission))) : h("p", null, client.permissions.join(", "))),
        h("div", null, h("h3", null, "Spaces"), spaceBoxes(client, device, change))),
      facts([["Type", client.type], ["Added", date(client.created)], client.expires && ["Expires", date(client.expires)]]),
      h("div", { class: "device-settings" },
        asking("Regenerate token", "", "The current token will stop working. Regenerate it?", "Regenerate", async () => { await show(await api.regenerateToken(client.id)); toast(`${client.name} has a new token`); }),
        asking("Remove client", "danger", removing(client), "Remove", async () => { await api.removeClient(client.id); toast(`Removed ${client.name}`); await update(); }))];
  };

  const draw = () => {
    const focused = place.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    const several = new Set(data.clients.map((client) => client.user).filter(Boolean)).size > 1;
    const rows = data.clients.map((client) => opening(open === client.id, () => { open = open === client.id ? null : client.id; draw(); }, { name: client.name, "data-reveal": client.id === wanted ? "center" : null },
      [h("code", null, client.id), ...(several ? [client.user ?? "Everyone"] : []), client.device ?? "None", client.permissions.join(", "), client.expired ? h("span", { class: "problem" }, "Expired") : client.every_space ? "every space" : client.spaces.join(", ")], () => settings(client)));
    fill(place, rows.length ? table(["Name", "Client ID", ...(several ? ["User"] : []), "Device", "Permissions", "Spaces"], rows, "overview clients") : h("p", { class: "none" }, "No clients yet."));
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
