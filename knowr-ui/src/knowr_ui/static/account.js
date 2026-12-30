// The Account page: the settings of who is signed in, which every user has.

import * as api from "./api.js";
import { keeping, readSpaces, state, toast } from "./app.js";
import { asking } from "./configure.js";
import { fill, h } from "./dom.js";
import { heading, sentence } from "./views.js";

const setting = (name, about, ...control) => h("div", { class: "setting" }, h("div", null, h("strong", null, name), h("p", null, about)), control);

/** The user's password, and a form to change it. */
function password() {
  const place = h("div");
  const field = (label, name, props) => {
    const input = h("input", { type: "password", name, required: true, ...props });
    return [input, h("label", null, h("span", null, label), input)];
  };
  const close = () => fill(place);
  const open = () => {
    const [now, first] = field("Current password", "password", { autocomplete: "current-password" });
    const [next, second] = field("New password", "new", { autocomplete: "new-password", minlength: "15" });
    const [again, third] = field("Confirm new password", "again", { autocomplete: "new-password" });
    const problem = h("p", { class: "problem", role: "alert" });
    const submit = async (event) => {
      event.preventDefault();
      if (next.value !== again.value) return fill(problem, "Passwords don't match.");
      try {
        await api.changePassword(now.value, next.value);
      } catch (error) {
        return fill(problem, `${sentence(error.message)}.`);
      }
      close();
      toast("Password changed");
    };
    fill(place, h("form", { class: "sign-in", onsubmit: submit }, first, second, third, h("div", { class: "controls" }, h("button", { class: "primary" }, "Change password"), h("button", { type: "button", onclick: close }, "Cancel")), problem));
    now.focus();
  };
  return [setting("Password", "Changing it signs you out everywhere else.", h("div", { class: "controls" }, h("button", { onclick: open }, "Change password"))), place];
}

/** Where the user asks and adds when they name no space. */
function defaultSpace() {
  const choose = async () => {
    try {
      await api.chooseDefaultSpace(chosen.value);
      await readSpaces();
      toast("Default space changed");
    } catch (error) {
      chosen.value = state.defaultSpace ?? "";
      toast(error.message, { bad: true });
    }
  };
  const chosen = h("select", { "aria-label": "Default space", onchange: choose },
    !state.defaultSpace && h("option", { value: "", disabled: true, selected: true }, "None"),
    keeping().map(({ name }) => h("option", { value: name, selected: name === state.defaultSpace }, name)));
  return setting("Default space", "The one you ask and tell when you name none. Your agents use the spaces their device gets.", chosen);
}

export const accountView = () => h("div", { class: "column" },
  heading("Account"),
  h("section", { class: "box" },
    setting("Username", [state.user.name, state.user.admin && ", an administrator"]),
    password(),
    keeping().length > 1 && defaultSpace(),
    setting("Sign-ins", "You stay signed in when knowr restarts.",
      asking("Sign out everywhere", "danger", "Sign out in every browser and terminal?", "Sign out", async () => { await api.signOutAll(); location.reload(); }))));
