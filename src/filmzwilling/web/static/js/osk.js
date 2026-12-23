// The on-screen keyboard as a page element: makes a text field usable with a controller (A on
// the field opens it). Layout and editing rules live in keyboard.js.
import { el } from "./api.js";
import { applyKey, KEY_ROWS, PAD_KEYS, SPECIAL_KEYS } from "./keyboard.js";
import { play } from "./sfx.js";
import { icon } from "./ui.js";

const SPECIAL_ICONS = { space: null, backspace: "backspace", clear: "close", done: "check" };
const PAD_HINTS = { backspace: "X", space: "Y", done: "Start" };

/** Focus a node and mark it for the controller. */
export function padFocus(node) {
  document.querySelectorAll(".pad-focus").forEach((n) => n.classList.remove("pad-focus"));
  node.focus({ preventScroll: true });
  if (document.body.classList.contains("pad-mode")) node.classList.add("pad-focus");
}

function keyButton(key, label, extra = {}) {
  const iconName = SPECIAL_ICONS[key];
  return el("button", { type: "button", class: `osk-key${label.length > 1 ? " wide" : ""}`, dataset: { key }, "aria-label": label, ...extra },
    iconName ? icon(iconName) : null,
    el("span", { text: label }),
    PAD_HINTS[key] ? el("kbd", { class: "pad", text: PAD_HINTS[key] }) : null);
}

/**
 * @param input the text field
 * @param osk the (hidden) box the keys are rendered into
 * @param toggle the button that opens/closes it
 * @param onType called after a key changed the text
 * @param onDone called when "Fertig" closed the keyboard (move the focus to the results)
 * @param onCancel called when B or the toggle closed it (the focus is back on the field)
 */
export function setupKeyboard({ input, osk, toggle, onType, onDone, onCancel }) {
  osk.append(
    ...KEY_ROWS.map((row) => el("div", { class: "osk-row" }, row.map((k) => keyButton(k, k)))),
    el("div", { class: "osk-row osk-special" }, SPECIAL_KEYS.map(([key, label]) => keyButton(key, label, key === "done" ? { "data-pad-default": true } : {}))),
  );

  function open() {
    if (!osk.hidden) return;
    osk.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    play("open");
    padFocus(osk.querySelector('[data-key="A"]'));
    osk.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function close({ done = false } = {}) {
    if (osk.hidden) return;
    osk.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    play("close");
    if (done) {
      onDone();
    } else {
      onCancel();
      padFocus(input);
    }
  }

  function press(key) {
    const { value, done } = applyKey(input.value, key);
    if (value !== input.value) {
      input.value = value;
      onType();
    }
    play(key === "backspace" || key === "clear" ? "back" : "toggle");
    if (done) close({ done: true });
  }

  // Pressing a key must not move the focus away from the key (the pad keeps typing there).
  osk.addEventListener("mousedown", (e) => e.preventDefault());
  osk.addEventListener("click", (e) => {
    const button = e.target.closest(".osk-key");
    if (button) press(button.dataset.key);
  });
  toggle.addEventListener("click", () => (osk.hidden ? open() : close()));

  document.addEventListener("fz:pad", (event) => {
    const { button } = event.detail;
    if (event.defaultPrevented || document.querySelector(".sheet-layer")) return;
    if (osk.hidden) {
      // A on the text field opens the keyboard instead of the (invisible) system keyboard.
      if (document.activeElement === input && button === "a") {
        event.preventDefault();
        open();
      }
      return;
    }
    if (PAD_KEYS[button]) {
      event.preventDefault();
      event.stopImmediatePropagation();
      press(PAD_KEYS[button]);
    } else if (button === "b") {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    }
  });
}
