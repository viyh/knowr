// The Devices page: what each device can do in each space, the clients on it, and requests to connect.

import * as api from "./api.js";
import { link, press, refresh, state, toast } from "./app.js";
import { applying, changing, givenIn, having, IN_SPACE, lacking, listing, permissionTable, permitted, redraw, table, typed } from "./clients.js";
import { asking, SHARING } from "./configure.js";
import { copyable, docs, guide } from "./connect.js";
import { count, fill, fold, folds, h, icon, titled } from "./dom.js";
import { since } from "./health.js";
import { heading, sentence, sharingId } from "./views.js";

/** How many spaces a device's line names before it only counts the rest. */
const NAMED = 3;
const joined = (names) => names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;

/** What the page shows: by device or by space, the words it's filtered by, the device setup code of the request
 *  that's being looked at, and the name of a device that was approved, until it's there. */
const view = { by: "device", words: "", request: null, arriving: null };

/** A box that says how to connect a device, takes the device setup code it shows, and then shows what that's for. It
 *  starts open if a request is waiting. */
function connecting(waiting, update) {
  const place = h("div");
  const problem = h("p", { class: "problem", role: "alert" });
  const code = h("input", { class: "code", required: true, maxlength: "16", placeholder: "WDJB-MJHT", ...typed, autocapitalize: "characters" });
  const start = () => {
    view.request = null;
    code.value = "";
    fill(place, h("ol", { class: "setup" },
      h("li", null, h("p", null, "On the other device, run this, with your knowr's HTTPS address in place of the example:"), copyable("knowr connect claude-code --url https://knowr.example.com --apply"),
        h("p", { class: "guides" }, docs("connecting-agents.md#from-another-device", "Other agents, and installing the command"), docs("https.md", "Set up HTTPS"), docs("spaces.md#keep-copies-for-when-the-other-knowr-is-off", "Link a device that has its own knowr"))),
      h("li", null, h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); look(); } },
        h("label", null, h("span", null, "Enter device setup code"), code), h("button", null, "Continue")))));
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
      h("p", null, found.device ? "A device you have already, " : "A new device, ", "which calls itself ", h("strong", null, found.calls_itself), ", asks to connect ", joined(found.clients.map((client) => client.label)), "."),
      h("label", null, h("span", null, "Name"), name),
      h("table", null, h("tbody", null,
        row(found.name, can.join("; ")),
        found.clients.map((client) => row(client.label, client.permissions.join(", "), client.replaces && h("span", { class: "faint" }, ` It's ${client.replaces}, which gets a new token. The old one stops working.`), client.several.length > 0 && h("span", { class: "faint" }, ` It could be ${joined(client.several)}, so it's added as another client, and those stay as they are.`))))),
      h("p", { class: "warn" }, "Approve it only if you started this, and the device setup code ", h("strong", { class: "code" }, found.code), " is on that device's screen now."),
      h("div", { class: "controls" }, h("button", { class: "primary", disabled: Boolean(found.taken) }, "Approve"), h("button", { type: "button", onclick: refuse }, "Refuse"))));
  };
  start();
  const inside = h("div", { class: "fold-body connecting", hidden: !waiting });
  fill(inside, place, problem);
  const line = h("button", { class: "fold-line", "aria-expanded": String(!inside.hidden), onclick: () => { inside.hidden = !inside.hidden; line.setAttribute("aria-expanded", String(!inside.hidden)); } },
    icon("chevron"), titled("Connect a device", "", waiting > 0 && `${count(waiting, "request")} waiting`));
  return h("section", { class: "fold" }, line, inside);
}

const matching = (text) => !view.words || text.toLowerCase().includes(view.words);
/** Names in the order given, with those that the filter finds first. */
const found = (names) => view.words ? [...names].sort((one, other) => matching(other) - matching(one)) : names;
/** The first few names, and how many more there are. */
const few = (names) => names.length === 0 ? h("span", { class: "faint" }, "-") : [found(names).slice(0, NAMED).map((name, place) => [place > 0 && ", ", view.words && matching(name) ? h("mark", null, name) : name]),
  names.length > NAMED && h("span", { class: "faint", title: names.join(", ") }, ` +${names.length - NAMED}`)];

/** A menu that adds what's picked to a device or a space. */
const adding = (label, key, whose, names, add) => names.length > 0 && h("select", { class: "adding", "data-key": key, "aria-label": `${label} to ${whose}`, onchange: (event) => { event.target.disabled = true; add(event.target.value); } }, h("option", { value: "" }, label), found(names).map((name) => h("option", null, name)));

export async function devicesView() {
  const page = h("div", { class: "column wide" });
  const place = h("div");
  let data;

  const load = async () => {
    const [{ devices, client_types: types, needs }, clients, waiting, shares] = await Promise.all([api.devices(), api.clients(), api.requests(), api.sharing()]);
    const several = new Set(devices.map((device) => device.user)).size > 1;
    data = { devices, types, needs, clients, waiting, shares, several, on: (device) => clients.filter((client) => client.user === device.user && client.device === device.name) };
    const arrived = devices.find((device) => device.name === view.arriving);
    if (!arrived) return;
    folds.set(arrived.id, true);
    [view.by, view.arriving] = ["device", null];
  };
  const update = async () => { await load(); draw(); };
  const change = changing(update);
  const kinds = () => new Map(state.spaces.map((space) => [space.name, space.kind]));
  const called = (device) => data.several ? `${device.name} (${device.user})` : device.name;

  /** The check boxes for what a device can do in a space, and why one is a lock. */
  const inSpace = (device, space) => {
    const own = space === device.space, has = own ? IN_SPACE : device.spaces[space] ?? [], could = own ? IN_SPACE : device.can_have[space] ?? [];
    const missing = IN_SPACE.filter((one) => !could.includes(one)), shares = data.shares.sharing.find((item) => item.device_id === device.id && item.space === space);
    return { note: missing.length > 0 ? h("small", null, `${device.user}'s role can't ${missing.join(" or ")} here`) : has.includes("tell") && shares && shares.mode !== "automatic" && h("small", null, `Sharing is ${SHARING[shares.mode]}, so clients can only ask here`), boxes: IN_SPACE.map((permission) => {
      const on = has.includes(permission), next = IN_SPACE.filter((one) => one === permission ? !on : has.includes(one));
      return permitted(permission, `${called(device)} in ${space}`, { key: `${device.id} ${space}`, on, fixed: own, note: own && "A device can always ask and tell its own space", idle: missing.includes(permission) && `${device.user}'s role in ${space} can't ${permission}`,
        change: () => change((confirm) => api.changeDevice(device.id, { spaces: { [space]: next }, confirm }), next.length ? `${device.name} can ${next.join(", ")} in ${space}` : `${device.name} doesn't have ${space} now`) });
    }) };
  };
  const give = (device, space) => change((confirm) => api.changeDevice(device.id, { spaces: { [space]: null }, confirm }), `${device.name} has ${space} now`);

  /** What a client can do, by the number of its device's spaces where it can. */
  const summary = (client, device) => {
    const can = applying(device);
    const shown = data.types[client.type].most.flatMap((permission) => {
      const could = [...can].filter(([, has]) => !lacking(has, permission, data.needs).length).map(([space]) => space), does = could.filter((space) => givenIn(client, space).includes(permission));
      if (!does.length) return [];
      return [does.length === 1 ? `${permission} in ${does[0]}` : does.length === could.length ? `${permission} in all ${could.length} spaces` : `${permission} in ${does.length} of ${could.length} spaces`];
    });
    return shown.length ? shown.map((text) => h("span", { class: "can" }, text)) : h("span", { class: "can none" }, "nothing");
  };
  const onDevice = (client, device) => fold(client.id, "client", [
    h("span", { class: "who" }, h("strong", null, view.words && matching(client.name) ? h("mark", null, client.name) : client.name), " ", h("span", { class: "faint" }, client.type, client.expired && ", expired")),
    h("span", { class: "client-can" }, summary(client, device)), h("span", { class: "faint when" }, client.last_used ? since(client.last_used, " ago") : "Never used")], () => permissionTable(client, device, data, change));

  /** How a device shares with a space, and what of it is shared and kept back. */
  const sharesWith = (item) => {
    const place = h("div", { class: "controls" }), key = `${sharingId(item)} sharing`;
    const save = (body, message) => change(async (confirm) => {
      const now = await api.changeSharing({ device: item.device_id, space: item.space_id, ...body, confirm });
      await refresh();
      return now;
    }, message);
    const set = (mode) => save({ mode: mode || null }, `${item.device} shares with ${item.space}: ${mode ? SHARING[mode] : `${SHARING[data.shares.default]}, the default`}`);
    const claims = (name, list, button, send) => list.length > 0 && fold(`${key} ${name}`, "", titled(name, "", count(list.length, "claim")), () => listing(`${key} ${name}`, list, (claim) =>
      h("div", { class: "fold-row" }, h("span", null, claim.text), h("button", { class: "link", "data-key": `${key} ${claim.claim}`, onclick: () => send(claim) }, button)), "claims"));
    fill(place, h("select", { "data-key": key, "aria-label": `How ${item.device} shares with ${item.space}`, onchange: (event) => { event.target.disabled = true; set(event.target.value); } },
      h("option", { value: "", selected: !item.set }, `Default (${SHARING[data.shares.default]})`), Object.entries(SHARING).map(([mode, name]) => h("option", { value: mode, selected: item.set && mode === item.mode }, name))));
    return h("div", { class: "sharing" }, h("div", { class: "fold-row" }, h("strong", null, item.space), item.kept_on && h("span", { class: "faint" }, `kept on ${item.kept_on}`), place),
      item.linked && h("p", { class: "faint" }, `This is about what ${item.device} has here. How it shares from the knowr on it is set there.`),
      (item.problem || item.not_shared) && h("p", { class: item.problem ? "problem" : "faint" }, `Nothing is shared: ${item.problem || item.not_shared}.`),
      item.asks_once && !item.not_shared && h("p", { class: "faint" }, "Asks you once, then shares by itself."),
      item.waiting.length > 0 && h("p", null, h("a", { href: link("review", sharingId(item)) }, `${count(item.waiting.length, "claim")} to review`)),
      claims("Shared", item.shared, "Don't share", (claim) => save({ keep: [claim.claim] }, "Kept back")),
      claims("Kept back", item.kept_back, "Share", (claim) => save({ share: { [claim.claim]: claim.sha256 } }, `Shared with ${item.space}`)));
  };

  const settings = (device) => {
    const name = h("input", { value: device.name, required: true, maxlength: "32", "data-key": `${device.id} name`, "aria-label": `Name of ${device.name}`, ...typed });
    const folder = h("input", { required: true, placeholder: "~/src/kiln-app", "data-key": `${device.id} folder`, "aria-label": `Public folder on ${device.name}`, ...typed });
    const folders = (list, message) => change(() => api.changeDevice(device.id, { public_folders: list }), message);
    const form = (field, button, send) => h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); send(field.value.trim()); } }, field, h("button", { "data-key": `${device.id} ${button}` }, button));
    return h("div", { class: "device-settings" },
      h("div", null, h("h3", null, "Name"), form(name, "Rename", (renamed) => change(() => api.changeDevice(device.id, { name: renamed }), "Device renamed"))),
      h("div", null, h("h3", { title: "Folders whose files other people can read, such as a public repository's. Sessions there get only what belongs to that project." }, "Public folders"),
        device.public_folders.map((one) => h("p", null, h("code", null, one), " ", h("button", { class: "link", "aria-label": `Remove ${one}`, onclick: () => folders(device.public_folders.filter((other) => other !== one), "Folder removed") }, "Remove"))),
        form(folder, "Add", (added) => folders([...device.public_folders, added], "Folder added"))),
      !device.here && h("div", null, h("h3", { title: "The clients on it can't use knowr any more. What they told stays." }, "Remove"),
        asking("Remove device", "danger", `Remove ${device.name} and its ${count(data.on(device).length, "client")}?`, "Remove", async () => { await api.removeDevice(device.id); toast(`${device.name} is removed`); await update(); })));
  };

  const byDevice = () => data.devices.filter((device) => [device.name, device.user, device.space ?? "", ...Object.keys(device.spaces), ...data.on(device).map((client) => client.name)].some(matching)).map((device) => {
    const clients = data.on(device), last = clients.map((client) => client.last_used).filter(Boolean).sort().at(-1);
    const cell = (name, look, ...value) => h("span", { class: look }, h("small", null, name), value);
    const notes = [data.several && device.user, device.here && "knowr runs here"].filter(Boolean).join(", ");
    return fold(device.id, "device", [icon("laptop"), h("span", { class: "fold-cells" }, h("span", { class: "called" }, h("strong", null, view.words && matching(device.name) ? h("mark", null, device.name) : device.name), notes && h("small", null, notes)),
      cell("Can ask", "spaces", few(having(device, "ask"))), cell("Can tell", "spaces", few(having(device, "tell"))), cell("Clients", "many", String(clients.length)), cell("Last used", "when", last ? since(last, " ago") : "Never"))], () => {
      const kind = kinds(), spaces = found([...applying(device).keys()]), shares = data.shares.sharing.filter((item) => item.device_id === device.id);
      const row = (space) => {
        const { note, boxes } = inSpace(device, space);
        return h("tr", null, h("th", { scope: "row" }, space, note), h("td", { class: "faint" }, space === device.space ? "device" : kind.get(space) ?? ""), boxes.map((box) => h("td", { class: "permission" }, box)));
      };
      return [
        fold(`${device.id} spaces`, "", titled(`What ${device.name} can do`, "The limit for every client on it", count(spaces.length, "space")), () => [
          listing(`${device.id} spaces`, spaces, row, "spaces", (rows) => table(["Space", "Kind", ...IN_SPACE], rows, "permissions")),
          adding("Add space", `${device.id} add`, device.name, Object.keys(device.can_have).filter((space) => !(space in device.spaces)), (space) => give(device, space))], true),
        shares.length > 0 && fold(`${device.id} sharing`, "", titled("Sharing", `What ${device.name} knows about a project goes to the shared space with its name`, count(shares.length, "space")), () => shares.map(sharesWith)),
        fold(`${device.id} clients`, "", titled(`Clients on ${device.name}`, `Each can do as much as ${device.name}, or less. A lock or a dim tick means ${device.name} can't.`, count(clients.length, "client")), () => clients.length
          ? listing(`${device.id} clients`, [...clients].sort((one, other) => (view.words ? matching(other.name) - matching(one.name) : 0) || one.name.localeCompare(other.name)), (client) => onDevice(client, device), "clients") : h("p", { class: "faint" }, "No clients"), true),
        fold(`${device.id} settings`, "", titled("Settings", device.here ? "Name and public folders" : "Name, public folders, and removing it"), () => settings(device))];
    });
  });

  const bySpace = () => {
    const order = { user: 0, shared: 1, device: 2 };
    const spaces = [...state.spaces].sort((one, other) => order[one.kind] - order[other.kind] || one.name.localeCompare(other.name));
    const holding = (space) => data.devices.filter((device) => device.space === space.name || space.name in device.spaces);
    return spaces.filter((space) => [space.name, space.kind, ...holding(space).flatMap((device) => [device.name, device.user])].some(matching)).map((space) => {
      const devices = holding(space);
      return fold(`${space.id} devices`, "space", [h("span", { class: "titled" }, h("strong", null, view.words && matching(space.name) ? h("mark", null, space.name) : space.name), " ", h("span", { class: "faint" }, space.kind)), h("span", { class: "faint" }, count(devices.length, "device"))], () => {
        const others = data.devices.filter((device) => !devices.includes(device) && space.name in device.can_have);
        const row = (device) => {
          const { note, boxes } = inSpace(device, space.name);
          return h("div", { class: "fold-row permissions" }, h("span", { class: "who" }, h("strong", null, called(device)), " ", h("span", { class: "faint" }, count(data.on(device).length, "client")), note), boxes.map((box, place) => h("label", null, box, IN_SPACE[place])));
        };
        return [devices.length ? listing(`${space.id} devices`, found(devices.map(called)).map((name) => devices.find((device) => called(device) === name)), row, "devices") : h("p", { class: "faint" }, "No devices"),
          adding("Add device", `${space.id} add`, space.name, others.map(called), (name) => give(others.find((device) => called(device) === name), space.name))];
      });
    });
  };

  const draw = () => redraw(place, () => {
    const boxes = (view.by === "device" ? byDevice : bySpace)();
    fill(place, boxes.length ? boxes : h("p", { class: "faint" }, "Nothing matches."));
  });

  await load();
  const words = h("input", { type: "search", value: view.words, placeholder: "Filter by device, client, or space", "aria-label": "Filter", ...typed, oninput: () => { view.words = words.value.trim().toLowerCase(); draw(); } });
  const by = ["device", "space"].map((one) => h("button", { "aria-pressed": String(view.by === one), onclick: () => {
    view.by = one;
    by.forEach((button, place) => button.setAttribute("aria-pressed", String(["device", "space"][place] === one)));
    draw();
  } }, `By ${one}`));
  const top = h("div");
  const again = async () => { await update(); if (!view.request) fill(top, connecting(data.waiting, arrive)); };
  const arrive = async () => {
    await again();
    for (let tries = 0; view.arriving && tries < 10 && page.isConnected; tries += 1) {
      await new Promise((done) => setTimeout(done, 3000));
      if (page.isConnected && !page.querySelector(".fold-body :focus")) await update();
    }
  };
  fill(top, connecting(data.waiting, arrive));
  fill(page, heading("Devices", "What each device can do in each space, and the clients on it."), top, h("div", { class: "devices-bar" }, h("div", { class: "segments" }, by), words, guide("spaces.md", "Devices and spaces")), place);
  draw();
  return page;
}
