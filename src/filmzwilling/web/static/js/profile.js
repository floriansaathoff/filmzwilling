// "Wer schaut?": pick a profile, type its PIN, add or edit profiles. Works with mouse, touch,
// keyboard (digits, Backspace, Escape) and controller (D-pad and A, X deletes, B goes back).
import { api, el, getJSON, postJSON, putJSON, toast } from "./api.js";
import { applyKey, PAD_KEYS } from "./keyboard.js";
import { renderKeyboard } from "./osk.js";
import { PIN_KEYS, PIN_LENGTH, PinEntry } from "./pin.js";
import { play } from "./sfx.js";
import { icon, padFocus } from "./ui.js";

const stage = document.getElementById("profile-app");
const next = stage.dataset.next || "/";
const colors = Number(stage.dataset.colors);
const nameLength = Number(stage.dataset.nameLength);
const current = Number(stage.dataset.current) || null;
const firstId = Number(stage.dataset.first);
const edit = "edit" in stage.dataset;
let profiles = [];
// The open view: {pad(button), key(event), back()}, all optional.
let view = {};

const leave = () => { location.href = next; };
const upper = (name) => ([...name][0] || "?").toLocaleUpperCase("de-DE");
const avatar = (name, color) => el("span", { class: `avatar avatar-${color}`, "aria-hidden": "true", text: upper(name) });

function show(nodes, handlers, focus) {
  view = handlers;
  stage.replaceChildren(...nodes.filter(Boolean));
  const target = typeof focus === "string" ? stage.querySelector(focus) : focus;
  if (target) padFocus(target);
}

// --- picker ------------------------------------------------------------------------------
function showPicker(focusId = current) {
  const tiles = profiles.map((p) =>
    el("button", { type: "button", class: "profile-tile", dataset: { id: p.id }, onclick: () => choose(p) },
      avatar(p.name, p.color),
      el("span", {}, p.name, p.has_pin ? null : el("small", { text: "PIN festlegen" }))));
  tiles.push(el("button", { type: "button", class: "profile-tile", id: "profile-add", onclick: addProfile },
    el("span", { class: "avatar avatar-add", "aria-hidden": "true" }, icon("add")),
    el("span", { text: "Profil hinzufügen" })));
  show([
    el("h1", { text: "Wer schaut?" }),
    el("div", { class: "profile-grid" }, tiles),
    current ? el("div", { class: "button-row" }, el("button", { type: "button", class: "secondary", onclick: leave }, icon("back"), "Zurück")) : null,
  ], { back: current ? leave : null }, tiles.find((t) => Number(t.dataset.id) === focusId) || tiles[0]);
}

function choose(p) {
  const login = (pin) => postJSON(`/api/profiles/${p.id}/login`, { pin }).then(leave);
  askPin({
    name: p.name,
    color: p.color,
    title: p.has_pin ? `Hallo ${p.name}` : `PIN für ${p.name} festlegen`,
    confirm: !p.has_pin,
    submit: login,
    back: () => showPicker(p.id),
    forgot: p.has_pin ? p.name : null,
  });
}

function addProfile() {
  const open = profiles.find((p) => !p.has_pin);
  if (open) {
    toast(`Lege zuerst für ${open.name} eine PIN fest`);
    choose(open);
    return;
  }
  const used = new Set(profiles.map((p) => p.color));
  const free = Array.from({ length: colors }, (_, i) => i).find((i) => !used.has(i)) ?? 0;
  editName({
    title: "Neues Profil",
    name: "",
    color: free,
    action: "Weiter zur PIN",
    submit: async (name, color) => askPin({
      name,
      color,
      title: `PIN für ${name} festlegen`,
      confirm: true,
      submit: (pin) => postJSON("/api/profiles", { name, color, pin }).then(leave),
      back: () => showPicker(),
    }),
    back: () => showPicker(),
  });
}

// --- PIN pad -----------------------------------------------------------------------------
function askPin({ name, color, title, confirm = false, submit, back, forgot = null }) {
  const entry = new PinEntry({ confirm });
  const start = confirm ? "Vier Ziffern, die du dir merkst" : "PIN eingeben";
  const message = el("p", { class: "muted", role: "status", text: start });
  const dots = el("div", { class: "pin-dots", "aria-hidden": "true" }, Array.from({ length: PIN_LENGTH }, () => el("span")));
  let busy = false;

  const say = (text, kind = "") => { message.textContent = text; message.dataset.kind = kind; };
  const render = (count = entry.digits.length) => [...dots.children].forEach((d, i) => d.classList.toggle("on", i < count));
  function wrong(text) {
    entry.reset();
    render();
    say(text, "error");
    play("error");
    dots.classList.remove("shake");
    void dots.offsetWidth; // restart the animation
    dots.classList.add("shake");
  }

  async function press(key) {
    if (busy) return;
    const result = entry.press(key);
    if (result.type === "leave") {
      play("back");
      back();
      return;
    }
    if (result.type === "ignored") return;
    render();
    if (result.type === "mismatch") {
      wrong("Die PINs waren verschieden. Bitte von vorn.");
      return;
    }
    play(key === "delete" ? "back" : "toggle");
    if (result.type === "repeat") say("Zur Sicherheit noch einmal");
    else if (message.dataset.kind === "error") say(entry.repeating ? "Zur Sicherheit noch einmal" : start);
    if (result.type !== "done") return;
    busy = true;
    render(PIN_LENGTH);
    try {
      await submit(result.pin);
    } catch (error) {
      wrong(error.message);
    } finally {
      busy = false;
    }
  }

  const keys = PIN_KEYS.map((key) => {
    const special = { back: "Zurück", delete: "Ziffer löschen" }[key];
    return el("button", { type: "button", class: "pin-key", dataset: { key }, "aria-label": special || key, title: special, onclick: () => press(key) },
      special ? icon(key === "back" ? "back" : "backspace") : key);
  });
  show([
    el("div", { class: "pin-head" }, avatar(name, color), el("h1", { text: title }), message),
    dots,
    el("div", { class: "pin-pad" }, keys),
    forgot ? el("p", { class: "muted pin-hint", text: `PIN vergessen? „filmzwilling reset-pin ${forgot}“ auf dem Server entfernt sie.` }) : null,
  ], {
    pad: (button) => {
      if (button === "x") {
        press("delete");
        return true;
      }
      // No key is selected at first; the D-pad (or A) starts in the middle of the pad.
      if (!["up", "down", "left", "right", "a"].includes(button) || stage.contains(document.activeElement)) return false;
      padFocus(keys[PIN_KEYS.indexOf("5")]);
      play("move");
      return true;
    },
    key: (event) => {
      if (/^[0-9]$/.test(event.key)) press(event.key);
      else if (event.key === "Backspace") press("delete");
      else return false;
      return true;
    },
    back: () => press("back"),
  });
}

// --- name and colour ---------------------------------------------------------------------
function editName({ title, name, color, action, submit, back, extra = [] }) {
  let chosen = color;
  const input = el("input", { type: "text", id: "profile-name", maxlength: nameLength, placeholder: "Name", "aria-label": "Name", autocomplete: "off", value: name });
  const osk = el("div", { class: "osk glass-panel", id: "profile-osk", hidden: true, "aria-label": "Bildschirmtastatur" });
  const swatches = Array.from({ length: colors }, (_, i) =>
    el("button", { type: "button", class: `color-key avatar-${i}`, "aria-label": `Farbe ${i + 1}`, "aria-pressed": String(i === chosen), onclick: () => {
      chosen = i;
      swatches.forEach((s, k) => s.setAttribute("aria-pressed", String(k === i)));
    } }));
  const save = el("button", { type: "submit", class: "big-action" }, icon("check"), el("span", { text: action }));

  const press = (key) => {
    const { value, done } = applyKey(input.value, key);
    input.value = value.slice(0, nameLength);
    play(key === "backspace" || key === "clear" ? "back" : "toggle");
    if (done) toggleKeyboard(false, save);
  };
  function toggleKeyboard(open, focus) {
    osk.hidden = !open;
    play(open ? "open" : "close");
    padFocus(open ? osk.querySelector('[data-key="A"]') : focus);
  }
  renderKeyboard(osk, press);

  const form = el("form", { class: "profile-form", onsubmit: async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) {
      toast("Bitte einen Namen eingeben", "error");
      padFocus(input);
      return;
    }
    try {
      await submit(text, chosen);
    } catch (error) {
      toast(error.message, "error");
    }
  } },
  el("label", { class: "search" }, input), osk,
  el("div", { class: "color-row", role: "group", "aria-label": "Farbe" }, swatches),
  el("div", { class: "button-row" }, save, extra,
    el("button", { type: "button", class: "secondary", onclick: back }, icon("back"), "Zurück")));
  show([el("h1", { text: title }), form], {
    pad: (button) => {
      if (osk.hidden) {
        if (button !== "a" || document.activeElement !== input) return false;
        toggleKeyboard(true);
        return true;
      }
      if (!PAD_KEYS[button]) return false;
      press(PAD_KEYS[button]);
      return true;
    },
    back: () => (osk.hidden ? back() : toggleKeyboard(false, input)),
  }, input);
}

// --- edit the own profile ----------------------------------------------------------------
function showEdit() {
  const me = profiles.find((p) => p.id === current);
  const action = (iconName, text, onclick) => el("button", { type: "button", class: "secondary", onclick }, icon(iconName), text);
  editName({
    title: "Profil bearbeiten",
    name: me.name,
    color: me.color,
    action: "Speichern",
    submit: (name, color) => putJSON("/api/profile", { name, color }).then(leave),
    back: leave,
    extra: [
      action("tune", me.has_pin ? "PIN ändern" : "PIN festlegen", () => changePin(me)),
      me.id !== firstId ? action("block", "Profil löschen", () => confirmDelete(me)) : null,
    ].filter(Boolean),
  });
}

function changePin(me, old = null) {
  if (me.has_pin && old === null) {
    // The old PIN is checked together with the new one, so a login request tests it first.
    askPin({ ...me, title: "Bisherige PIN", back: showEdit, submit: (pin) => postJSON(`/api/profiles/${me.id}/login`, { pin }).then(() => changePin(me, pin)) });
    return;
  }
  askPin({ ...me, title: "Neue PIN", confirm: true, back: showEdit, submit: (pin) => putJSON("/api/profile/pin", { old, new: pin }).then(leave) });
}

function confirmDelete(me) {
  show([
    el("h1", { text: `${me.name} löschen?` }),
    el("p", { class: "muted", text: "Bewertungen, Zwillinge und Empfehlungen dieses Profils werden gelöscht. Die Bewertungen bleiben als CSV-Datei im Backup-Ordner." }),
    el("div", { class: "button-row" },
      el("button", { type: "button", id: "keep-profile", onclick: showEdit, text: "Behalten" }),
      el("button", { type: "button", class: "secondary", onclick: () => askPin({ ...me, title: "Zum Löschen PIN eingeben", back: showEdit, submit: (pin) => api("DELETE", "/api/profile", { pin }).then(() => { location.href = "/profil"; }) }) }, icon("block"), "Löschen")),
  ], { back: showEdit }, "#keep-profile");
}

// --- input -------------------------------------------------------------------------------
document.addEventListener("fz:pad", (event) => {
  const { button } = event.detail;
  if (view.pad?.(button)) event.preventDefault();
  else if (button === "b" && view.back) {
    event.preventDefault();
    view.back();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (view.key?.(event)) event.preventDefault();
  else if (event.key === "Escape" && view.back) view.back();
});

getJSON("/api/profiles")
  .then((data) => {
    profiles = data.items;
    if (edit) showEdit();
    else showPicker();
  })
  .catch((error) => toast(error.message, "error"));
