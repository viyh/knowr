// Connecting an agent: a picker, and the steps for the agent it picks.

import { REPOSITORY } from "./app.js";
import { copier, fill, h, icon } from "./dom.js";
import { hinted } from "./help.js";

/** Text to copy, with a button that copies it. Text of several lines has the button in its corner. */
export const copyable = (text) => h("div", { class: text.includes("\n") ? "copyable block" : "copyable" }, h("pre", null, text), copier(text));

const opens = (page) => ({ href: `${REPOSITORY}/blob/main/docs/${page}`, target: "_blank", rel: "noopener noreferrer" });
/** A link to a page of knowr's documentation. */
export const docs = (page, text) => h("a", { class: "docs", ...opens(page) }, icon("link"), text);
/** The same as an icon, for the end of a section's bar. Its text shows on hover or focus. */
export const guide = (page, text) => h("a", { class: "guide-link", "aria-label": text, ...opens(page), ...hinted(text) }, icon("guide"));

let picked = null;

/** Picks an agent and shows how to connect it. */
export function connecting(agents) {
  const steps = h("div", { class: "setup", "aria-live": "polite" });
  const show = (client) => {
    picked = client;
    const agent = agents.find((item) => item.client === client);
    fill(steps, agent.steps.map((step) => [h("p", null, step.say), copyable(step.copy)]), docs(agent.docs, `More about connecting ${agent.name}`));
  };
  const select = h("select", { onchange: () => show(select.value) }, agents.map((agent) => h("option", { value: agent.client, selected: agent.client === picked }, agent.name)));
  show(select.value);
  return [h("div", { class: "chooser" }, h("label", null, h("span", null, "Agent"), select)), steps];
}
