// The Devices page: connecting one with the code it shows, and what each one gets.

import * as api from "./api.js";
import { press, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { guide } from "./connect.js";
import { box, count, facts, fill, h } from "./dom.js";
import { since } from "./health.js";
import { heading, sentence } from "./views.js";

const GETS = [["", "Nothing"], ["read", "Read only"], ["add", "Read and add"]];
const joined = (names) => names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;
const setting = (name, about, ...control) => h("div", { class: "setting" }, h("div", null, h("strong", null, name), about && h("p", null, about)), control);

/** The device whose settings are open, by its ID. */
let changing = null;

/** The box that takes a device's code, and then says what it asks for. later updates the page once the device is there. */
function connecting(waiting, update, later) {
  const place = h("div");
  const code = h("input", { class: "code", required: true, maxlength: "16", placeholder: "WDJB-MJHT", "aria-label": "Code", autocomplete: "off", autocapitalize: "characters", spellcheck: "false" });
  const problem = h("p", { class: "problem", role: "alert" });
  const start = (said) => {
    code.value = "";
    fill(problem);
    fill(place, h("p", null, "A device that asks to connect shows a code. Type it here.", waiting > 0 && ` ${count(waiting, "device")} ${waiting === 1 ? "is" : "are"} asking now.`),
      h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); look(); } }, code, h("button", { class: "primary" }, "Continue")), problem, said && h("p", { role: "status" }, said));
  };
  const look = async (name) => {
    try {
      show(await api.lookAt({ code: code.value, ...(name && { name }) }));
    } catch (error) {
      if (error.status === 404) start();
      fill(problem, `${sentence(error.message)}.`);
    }
  };
  const show = ({ code: typed, name, taken, device, clients, spaces }) => {
    fill(problem, taken && `${taken}.`);
    const called = h("input", { value: name, required: true, maxlength: "32", autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
    const boxes = Object.entries(spaces ?? {}).map(([space, own]) => h("input", { type: "checkbox", value: space, checked: own }));
    const rules = h("input", { type: "checkbox" });
    const already = clients.some((client) => client.permissions.includes("rules"));
    const choice = clients.some((client) => client.can_have.includes("rules"));
    const copies = clients.some((client) => client.permissions.includes("copy"));
    const replaced = clients.filter((client) => client.replaces).map((client) => client.label);
    const one = replaced.length === 1;
    const again = () => called.value.trim() !== name && look(called.value.trim());
    const connect = async (event) => {
      event.preventDefault();
      if (called.value.trim() !== name) return;
      const body = { code: code.value, name, rules: rules.checked, ...(spaces && { spaces: boxes.some((one) => one.checked) ? boxes.filter((one) => one.checked).map((one) => one.value) : ["device"] }) };
      try {
        const { note } = await api.approve(body);
        toast(`${name} can connect now. It finishes by itself in a few seconds.`);
        if (note) toast(`${sentence(note)}.`);
        await update();
        later();
      } catch (error) {
        fill(problem, `${sentence(error.message)}.`);
      }
    };
    const refuse = async (event) => {
      if (await press(event.currentTarget, () => api.refuse(code.value), `${name} isn't connected`)) await update();
    };
    fill(place, h("form", { class: "joining", onsubmit: connect },
      h("h3", null, device ? `Your device ${name}` : `A new device that calls itself ${name}`),
      h("p", null, `It asks to connect ${joined(clients.map((client) => client.label))}.`, replaced.length > 0 && ` ${sentence(joined(replaced))} ${one ? "is" : "are"} on it already. ${one ? "It keeps its" : "They keep their"} spaces and permissions, and ${one ? "gets a new token. The old one stops" : "get new tokens. The old ones stop"} working.`),
      h("label", null, h("span", null, "Name"), called),
      device ? h("p", null, `It gets ${joined([device.space, ...Object.entries(device.spaces).map(([space, how]) => how === "read" ? `${space} (read only)` : space)].filter(Boolean))}, as it does now.`)
        : h("fieldset", null, h("legend", null, "It gets a space of its own", boxes.length > 0 && ", and can read"), boxes.map((one) => h("label", null, one, one.value, spaces[one.value] && h("span", { class: "faint" }, "your own space")))),
      copies && h("p", null, "Its knowr keeps a copy of each space that it can read here, except its own."),
      already ? h("p", null, "Its agents can set rules.") : choice && h("label", { class: "tick" }, rules, "Let its agents set rules"),
      h("p", { class: "warn" }, "Connect it only if you started this, and the code ", h("strong", { class: "code" }, typed), " is on that device's screen now."),
      h("div", { class: "controls" }, h("button", { class: "primary" }, "Connect"), h("button", { type: "button", onclick: refuse }, "Don't connect")), problem));
    called.addEventListener("change", again);
  };
  start();
  return box("Connect a device", { beside: guide("spaces.md", "Devices and spaces") }, place);
}

/** A device: what it gets, what's on it, and with Change, its settings. */
function shown(device, clients, several, update) {
  const there = clients.filter((client) => client.user === device.user && client.device === device.name);
  const change = async (body, message) => {
    try {
      await api.changeDevice(device.id, body);
      toast(message);
    } catch (error) {
      toast(error.message, { bad: true });
    }
    await update();
  };
  const open = changing === device.id;
  const gets = [device.space && [device.space, " ", h("span", { class: "faint" }, "its own")], ...Object.entries(device.spaces).map(([space, how]) => how === "read" ? [space, " ", h("span", { class: "faint" }, "read only")] : [space])].filter(Boolean);
  return box(device.name, { beside: [
    (device.here || several) && h("span", { class: "faint" }, [several && device.user, device.here && "knowr runs here"].filter(Boolean).join(", ")),
    h("button", { "aria-label": `${open ? "Done with" : "Change"} ${device.name}`, "aria-expanded": String(open), onclick: () => { changing = open ? null : device.id; update(); } }, open ? "Done" : "Change")] },
    facts([
      ["Spaces", gets.length ? gets.map((one) => h("div", null, one)) : "None"],
      ["On it", there.length ? there.map((client) => h("div", null, client.name, " ", h("span", { class: "faint" }, client.last_used ? ["used ", since(client.last_used, " ago")] : "never used"))) : "Nothing yet"],
      device.public_folders.length > 0 && ["Public folders", device.public_folders.map((folder) => h("div", null, h("code", null, folder)))],
    ], "device"),
    open && settings(device, change, update));
}

/** What can change about a device. */
function settings(device, change, update) {
  const named = h("input", { value: device.name, required: true, maxlength: "32", "aria-label": "Name", autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
  const folder = h("input", { required: true, placeholder: "~/Code/kiln-app", "aria-label": "Public folder", autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
  const access = (space, now) => {
    const select = h("select", { "aria-label": `What it gets of ${space}`, onchange: () => change(select.value ? { spaces: { [space]: select.value } } : { take: [space] }, `${device.name} changed`) },
      GETS.map(([value, text]) => h("option", { value, selected: value === now }, text)));
    return setting(space, { user: "Your own space", shared: "A shared space" }[kindOf(space)], select);
  };
  const kindOf = (space) => state.spaces.find((item) => item.name === space)?.kind;
  const order = ([one], [other]) => (kindOf(other) === "user") - (kindOf(one) === "user") || one.localeCompare(other);
  return h("div", { class: "changes" },
    [...Object.entries(device.spaces), ...device.more.map((space) => [space, ""])].sort(order).map(([space, how]) => access(space, how)),
    setting("Public folders", "Folders whose files other people can read, such as a public repository's. Agents there get only what belongs to that project.",
      h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); change({ public: [folder.value.trim()] }, "Folder added"); } }, folder, h("button", null, "Add")),
      device.public_folders.length > 0 && h("ul", { class: "folders-list" }, device.public_folders.map((one) => h("li", null, h("code", null, one), h("button", { class: "link", onclick: () => change({ private: [one] }, "Folder removed") }, "Remove"))))),
    setting("Name", "Its agents stay connected.",
      h("form", { class: "controls", onsubmit: (event) => { event.preventDefault(); change({ name: named.value.trim() }, "Device renamed"); } }, named, h("button", null, "Rename"))),
    !device.here && setting("Remove", "What's on it can't use knowr anymore. What it added stays.",
      asking("Remove", "danger", `Remove ${device.name}?`, "Remove", async () => { await api.removeDevice(device.id); toast(`${device.name} is removed`); await update(); })));
}

export async function devicesView() {
  const page = h("div", { class: "column" });
  const update = async () => {
    const [devices, clients, waiting] = await Promise.all([api.devices(), api.clients(), api.asking()]);
    const focused = page.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    const several = new Set(devices.map((device) => device.user)).size > 1;
    fill(page, heading("Devices", "The computers your agents run on, and the spaces each one gets."), connecting(waiting, update, later), devices.map((device) => shown(device, clients, several, update)));
    if (focused) page.querySelector(`[aria-label="${CSS.escape(focused)}"]`)?.focus();
  };
  const later = () => setTimeout(() => page.isConnected && !changing && !page.querySelector(".joining") && !page.querySelector("input.code").value && update(), 5000);
  await update();
  return page;
}
