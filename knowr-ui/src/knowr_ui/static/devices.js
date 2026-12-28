// The Devices page: what each device, and each client on it, can do in which spaces, and requests to connect.

import * as api from "./api.js";
import { press, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { copyable, docs, guide } from "./connect.js";
import { count, fill, h, icon } from "./dom.js";
import { since } from "./health.js";
import { heading, sentence } from "./views.js";

const IN_SPACE = ["ask", "tell"];
const ON_CLIENT = ["ask", "tell", "distill", "rules"];
/** How many spaces, or devices, a row names before it only counts the rest, and how many an opened one lists at first. */
const NAMED = 3, LISTED = 8;
const joined = (names) => names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;
const typed = { autocomplete: "off", autocapitalize: "none", spellcheck: "false" };

/** What the page shows: by device or by space, the words it's filtered by, the row that's open, the lists shown whole,
 *  the client whose spaces are being picked, the device setup code of the request that's being looked at, and the name
 *  of a device that was approved, until it's there. */
const view = { by: "device", words: "", open: null, whole: new Set(), picking: null, request: null, arriving: null };

/** A box that says how to connect a device, takes the device setup code it shows, and then shows what that's for. */
function connecting(waiting, update) {
  const place = h("div");
  const problem = h("p", { class: "problem", role: "alert" });
  const code = h("input", { class: "code", required: true, maxlength: "16", placeholder: "WDJB-MJHT", ...typed, autocapitalize: "characters" });
  const start = () => {
    view.request = null;
    code.value = "";
    fill(place, h("h2", null, "Connect a device"), h("ol", { class: "setup" },
      h("li", null, h("p", null, "On the other device, run this, with your knowr's HTTPS address in place of the example:"), copyable("knowr connect claude-code --url https://knowr.example.com --apply"),
        h("p", { class: "guides" }, docs("connecting-agents.md#from-another-device", "Other agents, and installing the command"), docs("https.md", "Set up HTTPS"), docs("spaces.md#keep-copies-for-when-the-other-knowr-is-off", "Link a device that has its own knowr"))),
      h("li", null, h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); look(); } },
        h("label", null, h("span", null, "Enter device setup code"), code), h("button", null, "Continue"), waiting > 0 && h("span", { class: "faint" }, `${count(waiting, "request")} ${waiting === 1 ? "is" : "are"} waiting`)))));
  };
  const look = async (name) => {
    try {
      const found = await api.lookAt({ code: code.value, ...(name && { name }) });
      fill(problem, found.taken && `${sentence(found.taken)}.`);
      show(found);
    } catch (error) {
      if (error.status === 404) start();
      fill(problem, `${sentence(error.message)}.`);
    }
  };
  const show = (found) => {
    view.request = found.code;
    const name = h("input", { value: found.name, required: true, maxlength: "32", ...typed, onchange: () => name.value.trim() !== found.name && look(name.value.trim()) });
    const approve = async (event) => {
      event.preventDefault();
      if (name.value.trim() !== found.name) return;
      try {
        const { note } = await api.approve({ code: code.value, name: found.name, device: found.device });
        toast(`Approved. ${found.name} connects by itself in a few seconds.`);
        if (note) toast(`${sentence(note)}.`);
        start();
        view.arriving = found.name;
        await update();
      } catch (error) {
        fill(problem, `${sentence(error.message)}.`);
      }
    };
    const refuse = async (event) => {
      if (!await press(event.currentTarget, () => api.refuse(code.value), "Refused")) return;
      start();
      await update();
    };
    const can = [...(found.space ? [[found.space, IN_SPACE]] : []), ...Object.entries(found.spaces)].map(([space, permissions]) => `${permissions.join(", ")} in ${space}`);
    const row = (name, ...text) => h("tr", null, h("th", { scope: "row" }, name), h("td", null, text));
    fill(place, h("form", { class: "joining", onsubmit: approve },
      h("h2", null, "Connect a device"),
      h("p", null, found.device ? "A device you have already, " : "A new device, ", "which calls itself ", h("strong", null, found.calls_itself), ", asks to connect ", joined(found.clients.map((client) => client.label)), "."),
      h("label", null, h("span", null, "Name"), name),
      h("table", null, h("tbody", null,
        row(found.name, can.join("; ")),
        found.clients.map((client) => row(client.label, client.permissions.join(", "), client.replaces && h("span", { class: "faint" }, ` It's ${client.replaces}, which gets a new token. The old one stops working.`))))),
      h("p", { class: "warn" }, "Approve it only if you started this, and the device setup code ", h("strong", { class: "code" }, found.code), " is on that device's screen now."),
      h("div", { class: "controls" }, h("button", { class: "primary", disabled: Boolean(found.taken) }, "Approve"), h("button", { type: "button", onclick: refuse }, "Refuse"))));
  };
  start();
  return h("section", { class: "box connecting" }, place, problem);
}

/** A check box for a permission. note says more about it, and idle why it has no effect. */
const permitted = (permission, whose, { on, fixed, note, idle, change }) => h("td", { class: "permission" }, h("input", {
  type: "checkbox", checked: on, disabled: fixed, class: on && idle ? "idle" : null, title: (on && idle && `No effect: ${idle}`) || idle || note || null, "aria-label": `${permission} for ${whose}`,
  onchange: (event) => { event.target.disabled = true; change(event.target.checked); },
}));

/** What a device can do in each space it has, as far as its user's role lets it, its own first. */
const applying = (device) => new Map([...(device.space ? [[device.space, IN_SPACE]] : []),
  ...Object.entries(device.spaces).map(([space, permissions]) => [space, permissions.filter((permission) => device.can_have[space]?.includes(permission))])]);
const having = (device, permission) => [...applying(device)].filter(([, permissions]) => permissions.includes(permission)).map(([space]) => space);
/** The spaces of a client's that it can do something in, by what that needs of its device. */
const working = (client, device, permission, needs) => (needs[permission] ?? [permission]).map((needed) => having(device, needed)).reduce((all, some) => all.filter((space) => some.includes(space))).filter((space) => client.every_space || client.spaces.includes(space));

const matching = (text) => !view.words || text.toLowerCase().includes(view.words);
/** Names in the order given, with those that the filter finds first. */
const found = (names) => view.words ? [...names].sort((one, other) => matching(other) - matching(one)) : names;
/** The first few names, and how many more there are. */
const few = (names) => names.length === 0 ? h("span", { class: "faint" }, "-") : [found(names).slice(0, NAMED).map((name, place) => [place > 0 && ", ", view.words && matching(name) ? h("mark", null, name) : name]),
  names.length > NAMED && h("span", { class: "faint", title: names.join(", ") }, ` +${names.length - NAMED}`)];

const table = (heads, rows, look = "") => h("table", { class: look }, h("thead", null, h("tr", null, heads.map((head) => h("th", { scope: "col", class: ON_CLIENT.includes(head) ? "permission" : null }, head)))), h("tbody", null, rows));
/** A list's first rows, and a button for the rest. */
function some(key, rows, draw) {
  if (view.whole.has(key) || rows.length <= LISTED + 1) return [rows];
  return [rows.slice(0, LISTED), h("button", { class: "link", onclick: () => { view.whole.add(key); draw(); } }, `Show ${rows.length - LISTED} more`)];
}
/** A menu that adds what's picked. */
const adding = (label, names, add) => names.length > 0 && h("select", { class: "adding", "aria-label": label, onchange: (event) => { event.target.disabled = true; add(event.target.value); } }, h("option", { value: "" }, label), found(names).map((name) => h("option", null, name)));

export async function devicesView() {
  const page = h("div", { class: "column wide" });
  const place = h("div");
  let data;

  const load = async () => {
    const [{ devices, client_types: types, needs }, clients, waiting] = await Promise.all([api.devices(), api.clients(), api.requests()]);
    const several = new Set(devices.map((device) => device.user)).size > 1;
    data = { devices, types, needs, clients, waiting, several, on: (device) => clients.filter((client) => client.user === device.user && client.device === device.name) };
    const arrived = devices.find((device) => device.name === view.arriving);
    if (arrived) [view.open, view.by, view.arriving] = [arrived.id, "device", null];
  };
  const update = async () => { await load(); draw(); };
  /** Sends a change, says what changed, and shows how things are now. */
  const change = async (send, message) => {
    try {
      await send();
      toast(message);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    await update();
  };
  const kinds = () => new Map(state.spaces.map((space) => [space.name, space.kind]));
  const called = (device) => data.several ? `${device.name} (${device.user})` : device.name;

  /** The check boxes for what a device can do in a space. */
  const inSpace = (device, space) => {
    const own = space === device.space, has = own ? IN_SPACE : device.spaces[space] ?? [], could = own ? IN_SPACE : device.can_have[space] ?? [];
    return IN_SPACE.map((permission) => {
      const on = has.includes(permission), next = IN_SPACE.filter((one) => one === permission ? !on : has.includes(one));
      return permitted(permission, `${called(device)} in ${space}`, { on, fixed: own || (!on && !could.includes(permission)), note: own && "A device can always ask and tell its own space", idle: !could.includes(permission) && `${device.user}'s role in ${space} can't ${permission}`,
        change: () => change(() => api.changeDevice(device.id, { spaces: { [space]: next } }), next.length ? `${device.name} can ${next.join(", ")} in ${space}` : `${device.name} doesn't have ${space} now`) });
    });
  };
  const give = (device, space) => change(() => api.changeDevice(device.id, { spaces: { [space]: ["ask"] } }), `${device.name} can ask in ${space}`);

  /** A client on a device: its spaces, and what it can do in them. */
  const onDevice = (client, device) => {
    const most = data.types[client.type].most, own = most.filter((permission) => !ON_CLIENT.includes(permission));
    const all = [...applying(device).keys()], has = client.every_space ? all : client.spaces.filter((space) => all.includes(space));
    const set = (body, message) => change(() => api.changeClient(client.id, body), message);
    const boxes = ON_CLIENT.map((permission) => {
      if (!most.includes(permission)) return h("td", { class: "permission" });
      const on = client.permissions.includes(permission), next = most.filter((one) => one === permission ? !on : client.permissions.includes(one));
      const works = working(client, device, permission, data.needs), needed = data.needs[permission] ?? [permission];
      return permitted(permission, client.name, { on, note: `In ${works.join(", ")}`, idle: !works.length && `${device.name} can't ${needed.length > 1 ? "both " : ""}${needed.join(" and ")} in ${has.length === 1 ? has[0] : `any space that ${client.name} has`}`, change: () => set({ permissions: next }, `${client.name} has ${next.join(", ")}`) });
    });
    const picking = view.picking === client.id;
    const pick = h("button", { class: "link", "aria-expanded": String(picking), "aria-label": `Spaces of ${client.name}`, title: has.join(", "), onclick: () => { view.picking = picking ? null : client.id; draw(); } }, client.every_space ? "every space" : has.length === 1 ? has[0] : count(has.length, "space"));
    const only = (space, on) => all.filter((one) => one === space ? on : has.includes(one));
    return [h("tr", null, h("th", { scope: "row" }, h("span", { title: client.last_used ? "" : "Never used" }, client.name), " ", own.length > 0 && h("span", { class: "faint" }, own.join(", "))), h("td", null, pick), boxes),
      picking && h("tr", { class: "picking" }, h("td", { colspan: "6" }, h("fieldset", null, h("legend", null, `Spaces of ${client.name}`),
        h("label", null, h("input", { type: "checkbox", checked: client.every_space, "aria-label": `every space for ${client.name}`, onchange: (event) => set(event.target.checked ? { every_space: true } : { spaces: all }, `${client.name} has ${event.target.checked ? "every space, and new ones too" : `${count(all.length, "space")}, and no new ones`}`) }), "every space, new ones too"),
        all.map((space) => h("label", null, h("input", { type: "checkbox", checked: has.includes(space), disabled: client.every_space || (has.length === 1 && has[0] === space), "aria-label": `${space} for ${client.name}`, onchange: (event) => set({ spaces: only(space, event.target.checked) }, `${client.name} ${event.target.checked ? "has" : "doesn't have"} ${space}${event.target.checked ? "" : " now"}`) }), space)))))];
  };

  const settings = (device) => {
    const name = h("input", { value: device.name, required: true, maxlength: "32", "aria-label": `Name of ${device.name}`, ...typed });
    const folder = h("input", { required: true, placeholder: "~/src/kiln-app", "aria-label": `Public folder on ${device.name}`, ...typed });
    const folders = (list, message) => change(() => api.changeDevice(device.id, { public_folders: list }), message);
    const form = (field, button, send) => h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); send(field.value.trim()); } }, field, h("button", null, button));
    return h("div", { class: "device-settings" },
      h("div", null, h("h3", { title: "Folders whose files other people can read, such as a public repository's. Sessions there get only what belongs to that project." }, "Public folders"),
        device.public_folders.map((one) => h("p", null, h("code", null, one), " ", h("button", { class: "link", "aria-label": `Remove ${one}`, onclick: () => folders(device.public_folders.filter((other) => other !== one), "Folder removed") }, "Remove"))),
        form(folder, "Add", (added) => folders([...device.public_folders, added], "Folder added"))),
      h("div", null, h("h3", null, "Name"), form(name, "Rename", (renamed) => change(() => api.changeDevice(device.id, { name: renamed }), "Device renamed"))),
      !device.here && h("div", null, h("h3", { title: "The clients on it can't use knowr any more. What they told stays." }, "Remove"),
        asking("Remove device", "danger", `Remove ${device.name} and its ${count(data.on(device).length, "client")}?`, "Remove", async () => { await api.removeDevice(device.id); toast(`${device.name} is removed`); await update(); })));
  };

  const line = (key, name, note, cells, opened) => {
    const open = view.open === key;
    return [h("tr", { class: "one", onclick: (event) => { if (!event.target.closest("button, a, input")) toggle(key, open); } },
      h("th", { scope: "row" }, h("button", { class: "name", "aria-expanded": String(open), onclick: () => toggle(key, open) }, icon("chevron"), name), note && h("small", null, note)), cells.map((cell) => h("td", null, cell))),
    open && h("tr", { class: "opened" }, h("td", { colspan: String(cells.length + 1) }, opened()))];
  };
  const toggle = (key, open) => { view.open = open ? null : key; view.picking = null; draw(); };

  const byDevice = () => {
    const rows = data.devices.filter((device) => [device.name, device.user, device.space ?? "", ...Object.keys(device.spaces), ...data.on(device).map((client) => client.name)].some(matching)).map((device) => {
      const clients = data.on(device), last = clients.map((client) => client.last_used).filter(Boolean).sort().at(-1), kind = kinds();
      const notes = [data.several && device.user, device.here && "knowr runs here"].filter(Boolean).join(", ");
      return line(device.id, device.name, notes, [[String(clients.length), h("span", { class: "narrow" }, clients.length === 1 ? " client" : " clients")], few(having(device, "ask")), few(having(device, "tell")), last ? since(last, " ago") : "Never"], () => {
        const names = found([device.space, ...Object.keys(device.spaces).sort((one, other) => (kind.get(other) === "user") - (kind.get(one) === "user") || one.localeCompare(other))].filter(Boolean));
        const [spaces, more] = some(`${device.id} spaces`, names.map((space) => h("tr", null, h("th", { scope: "row" }, space), h("td", { class: "faint" }, space === device.space ? "device" : kind.get(space) ?? ""), inSpace(device, space))), draw);
        const [shown, others] = some(`${device.id} clients`, clients.map((client) => onDevice(client, device)), draw);
        return [h("div", { class: "grids" },
          h("div", null, table(["Space", "Kind", ...IN_SPACE], spaces), more, adding("Add space", Object.keys(device.can_have).filter((space) => !(space in device.spaces)), (space) => give(device, space))),
          h("div", null, clients.length ? table(["Client", "Spaces", ...ON_CLIENT], shown) : h("p", { class: "faint" }, "No clients"), others)), settings(device)];
      });
    });
    return [table(["Device", "Clients", "ask", "tell", "Last used"], rows, "overview by-device"), rows];
  };

  const bySpace = () => {
    const order = { user: 0, shared: 1, device: 2 };
    const spaces = [...state.spaces].sort((one, other) => order[one.kind] - order[other.kind] || one.name.localeCompare(other.name));
    const holding = (space) => data.devices.filter((device) => device.space === space.name || space.name in device.spaces);
    const rows = spaces.filter((space) => [space.name, space.kind, ...holding(space).flatMap((device) => [device.name, device.user])].some(matching)).map((space) => {
      const devices = holding(space), can = (permission) => devices.filter((device) => having(device, permission).includes(space.name)).map(called);
      return line(space.name, space.name, null, [space.kind, few(can("ask")), few(can("tell"))], () => {
        const [shown, more] = some(`${space.id} devices`, found(devices.map(called)).map((name) => devices.find((device) => called(device) === name)).map((device) => h("tr", null, h("th", { scope: "row" }, called(device)), h("td", { class: "faint" }, count(data.on(device).length, "client")), inSpace(device, space.name))), draw);
        const others = data.devices.filter((device) => !devices.includes(device) && space.name in device.can_have);
        return h("div", { class: "grids" }, h("div", null, devices.length ? table(["Device", "Clients", ...IN_SPACE], shown) : h("p", { class: "faint" }, "No devices"), more, adding("Add device", others.map(called), (name) => give(others.find((device) => called(device) === name), space.name))));
      });
    });
    return [table(["Space", "Kind", "ask", "tell"], rows, "overview by-space"), rows];
  };

  const draw = () => {
    const focused = place.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    const [shown, rows] = (view.by === "device" ? byDevice : bySpace)();
    fill(place, rows.length ? shown : h("p", { class: "faint" }, "Nothing matches."));
    if (focused) place.querySelector(`[aria-label="${CSS.escape(focused)}"]`)?.focus();
  };

  await load();
  const words = h("input", { type: "search", value: view.words, placeholder: "Filter by device, client, or space", "aria-label": "Filter", ...typed, oninput: () => { view.words = words.value.trim().toLowerCase(); draw(); } });
  const by = ["device", "space"].map((one) => h("button", { "aria-pressed": String(view.by === one), onclick: () => {
    [view.by, view.open, view.picking] = [one, null, null];
    by.forEach((button, place) => button.setAttribute("aria-pressed", String(["device", "space"][place] === one)));
    draw();
  } }, `By ${one}`));
  const top = h("div");
  const again = async () => { await update(); if (!view.request) fill(top, connecting(data.waiting, arrive)); };
  const arrive = async () => {
    await again();
    for (let tries = 0; view.arriving && tries < 10 && page.isConnected; tries += 1) {
      await new Promise((done) => setTimeout(done, 3000));
      if (page.isConnected && !page.querySelector(".opened :focus")) await update();
    }
  };
  fill(top, connecting(data.waiting, arrive));
  fill(page, heading("Devices", "What each device, and each client on it, can do in which spaces."), top, h("section", { class: "box devices" }, h("div", { class: "devices-bar" }, h("div", { class: "segments" }, by), words, guide("spaces.md", "Devices and spaces")), place));
  draw();
  return page;
}
