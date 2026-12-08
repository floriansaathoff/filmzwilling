// "Suchen": any film with the note the twins predict, rate it right there. The on-screen
// keyboard makes the text input work with a controller (A on the field opens it).
import { el, getJSON, putJSON, toast } from "./api.js";
import { applyKey, KEY_ROWS, PAD_KEYS, SPECIAL_KEYS } from "./keyboard.js";
import { openTrailer } from "./player.js";
import { openSheet } from "./sheet.js";
import { play } from "./sfx.js";
import { icon, setAmbient } from "./ui.js";

const form = document.getElementById("search-form");
const input = document.getElementById("search-input");
const grid = document.getElementById("search-grid");
const meta = document.getElementById("search-meta");
const osk = document.getElementById("osk");
const oskToggle = document.getElementById("search-keyboard");
const tileItems = new WeakMap();
const SPECIAL_ICONS = { space: null, backspace: "backspace", clear: "close", done: "check" };
const PAD_HINTS = { backspace: "X", space: "Y", done: "Start" };

function padFocus(node) {
  document.querySelectorAll(".pad-focus").forEach((n) => n.classList.remove("pad-focus"));
  node.focus({ preventScroll: true });
  if (document.body.classList.contains("pad-mode")) node.classList.add("pad-focus");
}

let timer = null;

// --- results ---------------------------------------------------------------------------
function badge(item) {
  const p = item.prediction;
  if (!p) return el("span", { class: "tile-match none", title: "Keine Vorhersage möglich" }, "–");
  const neighbors = p.method === "neighbors";
  const label = neighbors ? "geschätzt" : p.confident ? "Prognose" : "unsicher";
  const title = neighbors
    ? "Nicht in MovieLens: geschätzt aus ähnlichen Filmen"
    : p.confident ? "Vorhersage deiner Note" : "Unsichere Vorhersage: wenige Zwillinge kennen den Film";
  return el("span", { class: `tile-match${p.confident ? "" : " uncertain"}`, title },
    p.score_text, el("small", { text: label }));
}

function reasonText(item) {
  if (item.prediction) return item.prediction.reason;
  if (!item.in_movielens) return "Nicht in MovieLens: keine Vorhersage";
  return "";
}

function tile(item) {
  const node = el("article", {
    class: "tile",
    tabindex: "0",
    "aria-label": `${item.title}${item.year ? ` (${item.year})` : ""}${item.prediction ? `, Prognose ${item.prediction.score_text}` : ""}${item.own_score !== null ? `, deine Note ${item.own_score}` : ""}`,
    dataset: { filmId: item.film_id },
  });
  node.append(
    el("div", { class: "tile-art" },
      el("img", { class: "tile-poster", src: item.poster_url, alt: "", loading: "lazy" }),
      badge(item),
      item.own_score !== null ? el("span", { class: "tile-yours", title: "Deine Note" }, icon("check"), String(item.own_score)) : null),
    el("h3", { class: "tile-title", text: item.title, title: item.title }),
    el("p", { class: "tile-meta", text: [item.year, item.runtime ? `${item.runtime} Min.` : null].filter(Boolean).join(" · ") }),
    el("p", { class: "tile-reason", text: reasonText(item) }),
  );
  const open = () => openSheet(sheetItem(item), { onRate: (score) => rate(item, score, node) });
  node.addEventListener("click", open);
  node.addEventListener("keydown", (e) => {
    if (e.target !== node) return;
    if (e.key === "Enter") open();
    if (e.key === "t" || e.key === "T") openTrailer(item);
  });
  node.addEventListener("focus", () => setAmbient(item.poster_url));
  tileItems.set(node, item);
  return node;
}

function sheetItem(item) {
  return { ...item, score_label: "Prognose", reason: reasonText(item) };
}

async function rate(item, score, node) {
  const before = item.own_score;
  item.own_score = score;
  const fresh = tile(item);
  node.replaceWith(fresh);
  fresh.focus({ preventScroll: true });
  try {
    await putJSON(`/api/ratings/${item.film_id}`, { score });
    toast(`${item.title}: ${score} gespeichert`);
  } catch (error) {
    item.own_score = before;
    const back = tile(item);
    fresh.replaceWith(back);
    toast(error.message, "error");
  }
}

let requestNo = 0;
let focusResults = false;

function focusFirstResult() {
  const first = grid.querySelector(".tile");
  focusResults = false;
  padFocus(first || input);
  if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
}

async function search() {
  clearTimeout(timer);
  const q = input.value.trim();
  const url = new URL(location.href);
  if (q) url.searchParams.set("q", q);
  else url.searchParams.delete("q");
  history.replaceState(null, "", url);
  if (q.length < 2) {
    requestNo += 1;
    grid.replaceChildren();
    meta.textContent = q ? "Noch ein Buchstabe mehr …" : "";
    if (focusResults) focusFirstResult();
    return;
  }
  const mine = ++requestNo;
  meta.textContent = "Suche …";
  try {
    // Local hits first (no network), then the same search with TMDB.
    const local = await getJSON(`/api/search?q=${encodeURIComponent(q)}&tmdb=0`);
    if (mine !== requestNo) return;
    showResults(local.items, q, local.online);
    if (!local.online) return;
    const full = await getJSON(`/api/search?q=${encodeURIComponent(q)}`);
    if (mine !== requestNo) return;
    mergeResults(full.items, q);
  } catch (error) {
    if (mine !== requestNo) return;
    if (!grid.querySelector(".tile")) {
      meta.textContent = "";
      if (focusResults) focusFirstResult();
    }
    toast(error.message, "error");
  }
}

function resultText(count, q, pending) {
  const text = count ? `${count} Treffer für „${q}“` : pending ? "" : `Nichts gefunden für „${q}“.`;
  return pending ? `${text}${text ? " · " : ""}TMDB wird gefragt …` : text;
}

function showResults(items, q, pending) {
  grid.replaceChildren(...items.map(tile));
  meta.textContent = resultText(items.length, q, pending);
  if (items.length) setAmbient(items[0].poster_url);
  if (focusResults && (items.length || !pending)) focusFirstResult();
}

// While someone moves through the results, tiles keep their place: updated in place, new ones
// at the end. Otherwise the list takes TMDB's order (more relevant).
function mergeResults(items, q) {
  const active = document.activeElement;
  const focusedId = grid.contains(active) && active.classList.contains("tile") ? active.dataset.filmId : null;
  if (focusedId === null) {
    showResults(items, q, false);
    return;
  }
  const fresh = new Map(items.map((item) => [String(item.film_id), item]));
  const shown = [...grid.querySelectorAll(".tile")].map((node) => fresh.get(node.dataset.filmId) || tileItems.get(node));
  const shownIds = new Set(shown.map((item) => String(item.film_id)));
  const merged = [...shown, ...items.filter((item) => !shownIds.has(String(item.film_id)))];
  grid.replaceChildren(...merged.map(tile));
  meta.textContent = resultText(merged.length, q, false);
  const again = grid.querySelector(`.tile[data-film-id="${focusedId}"]`);
  if (again) padFocus(again);
}

const scheduleSearch = (delay = 300) => { clearTimeout(timer); timer = setTimeout(search, delay); };
input.addEventListener("input", () => scheduleSearch());
form.addEventListener("submit", (e) => {
  e.preventDefault();
  scheduleSearch(0);
  input.blur();
});

// Controller on a focused tile: Y plays the trailer.
document.addEventListener("fz:pad", (event) => {
  const node = document.activeElement;
  if (!node || !node.classList || !node.classList.contains("tile")) return;
  const item = tileItems.get(node);
  if (item && event.detail.button === "y") {
    event.preventDefault();
    openTrailer(item);
  }
});

// --- on-screen keyboard ----------------------------------------------------------------
function keyButton(key, label, extra = {}) {
  const iconName = SPECIAL_ICONS[key];
  return el("button", { type: "button", class: `osk-key${label.length > 1 ? " wide" : ""}`, dataset: { key }, "aria-label": label, ...extra },
    iconName ? icon(iconName) : null,
    el("span", { text: label }),
    PAD_HINTS[key] ? el("kbd", { class: "pad", text: PAD_HINTS[key] }) : null);
}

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

function press(key) {
  const { value, done } = applyKey(input.value, key);
  if (value !== input.value) {
    input.value = value;
    scheduleSearch(450);
  }
  play(key === "backspace" || key === "clear" ? "back" : "toggle");
  if (done) closeKeyboard({ toResults: true });
}

function openKeyboard() {
  if (!osk.hidden) return;
  osk.hidden = false;
  oskToggle.setAttribute("aria-expanded", "true");
  play("open");
  padFocus(osk.querySelector('[data-key="A"]'));
  osk.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function closeKeyboard({ toResults = false } = {}) {
  if (osk.hidden) return;
  osk.hidden = true;
  oskToggle.setAttribute("aria-expanded", "false");
  play("close");
  if (toResults) {
    // The search for the last typed letters may still be running: focus its first hit then.
    focusResults = true;
    search();
  } else {
    scheduleSearch(0);
    padFocus(input);
  }
}

oskToggle.addEventListener("click", () => (osk.hidden ? openKeyboard() : closeKeyboard()));

document.addEventListener("fz:pad", (event) => {
  const { button } = event.detail;
  if (document.querySelector(".sheet-layer")) return;
  const active = document.activeElement;
  if (osk.hidden) {
    // A on the search field opens the keyboard instead of the (invisible) system keyboard.
    if (active === input && button === "a") {
      event.preventDefault();
      openKeyboard();
    }
    return;
  }
  if (PAD_KEYS[button]) {
    event.preventDefault();
    press(PAD_KEYS[button]);
  } else if (button === "b") {
    event.preventDefault();
    closeKeyboard();
  }
});

if (input.value.trim()) search();
else if (!matchMedia("(pointer: coarse)").matches) input.focus({ preventScroll: true });
