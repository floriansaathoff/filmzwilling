// DOM of the on-screen keyboard (search and profile name); layout and rules are in keyboard.js.
import { el } from "./api.js";
import { KEY_ROWS, SPECIAL_KEYS } from "./keyboard.js";
import { icon } from "./ui.js";

const SPECIAL_ICONS = { space: null, backspace: "backspace", clear: "close", done: "check" };
const PAD_HINTS = { backspace: "X", space: "Y", done: "Start" };

function keyButton(key, label, extra = {}) {
  const iconName = SPECIAL_ICONS[key];
  return el("button", { type: "button", class: `osk-key${label.length > 1 ? " wide" : ""}`, dataset: { key }, "aria-label": label, ...extra },
    iconName ? icon(iconName) : null,
    el("span", { text: label }),
    PAD_HINTS[key] ? el("kbd", { class: "pad", text: PAD_HINTS[key] }) : null);
}

/** Fill `osk` with keys and call `press(key)` for each one. */
export function renderKeyboard(osk, press) {
  osk.append(
    ...KEY_ROWS.map((row) => el("div", { class: "osk-row" }, row.map((k) => keyButton(k, k)))),
    el("div", { class: "osk-row osk-special" }, SPECIAL_KEYS.map(([key, label]) => keyButton(key, label, key === "done" ? { "data-pad-default": true } : {}))),
  );
  // Pressing a key must not move the focus away from the key (the pad keeps typing there).
  osk.addEventListener("mousedown", (e) => e.preventDefault());
  osk.addEventListener("click", (e) => {
    const button = e.target.closest(".osk-key");
    if (button) press(button.dataset.key);
  });
}
