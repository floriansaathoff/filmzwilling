// One twin: all of their MovieLens ratings as a poster grid (paged), sheet with trailer and rating.
import { el, getJSON, postJSON, toast } from "./api.js";
import { setupFilterPanel } from "./filterpanel.js";
import { setupKeyboard } from "./osk.js";
import { openTrailer } from "./player.js";
import { openSheet } from "./sheet.js";
import { play } from "./sfx.js";
import { offersNode, padFocus, setAmbient } from "./ui.js";

const app = document.getElementById("twin-app");
const rank = app.dataset.rank;
const controls = document.getElementById("twin-controls");
const filters = document.getElementById("filters");
const NUMBERS = ["min_score", "year_from", "year_to", "min_runtime", "max_runtime"];
const grid = document.getElementById("twin-grid");
const more = document.getElementById("twin-more");
const count = document.getElementById("twin-count");
const hint = document.getElementById("twin-hint");
const themeForm = document.getElementById("theme-form");
const themeInput = document.getElementById("theme-input");
const themeChips = [...document.querySelectorAll("#theme-chips [data-theme]")];
const providerBoxes = [...filters.querySelectorAll('input[name="providers"]')];
const mineBox = document.getElementById("providers-mine");
const mineBoxes = mineBox ? [...mineBox.closest(".chip-row").querySelectorAll('input[name="providers"]')] : [];
const items = new WeakMap();
let offset = 0;
const PAGE = 120;

function readUrl() {
  const params = new URLSearchParams(location.search);
  controls.elements.sort.value = params.get("sort") || "score";
  controls.elements.show.value = params.get("show") || "all";
  const genres = new Set((params.get("genres") || "").split(",").filter(Boolean));
  filters.querySelectorAll('input[name="genres"]').forEach((box) => { box.checked = genres.has(box.value); });
  for (const name of NUMBERS) filters.elements[name].value = params.get(name) || "";
  const providers = new Set((params.get("providers") || "").split(",").filter(Boolean));
  providerBoxes.forEach((box) => { box.checked = providers.has(box.value); });
  if (filters.elements.rent_buy) filters.elements.rent_buy.checked = params.get("rent_buy") === "1";
  themeInput.value = params.get("theme") || "";
  syncChips();
}

// "Alle meine Anbieter" and the theme chips only mirror the provider chips and the text field.
function syncChips() {
  if (mineBox) mineBox.checked = mineBoxes.length > 0 && mineBoxes.every((box) => box.checked);
  const theme = themeInput.value.trim().toLowerCase();
  themeChips.forEach((chip) => chip.setAttribute("aria-pressed", String(chip.dataset.theme.toLowerCase() === theme)));
}

function params() {
  const p = new URLSearchParams();
  if (controls.elements.sort.value !== "score") p.set("sort", controls.elements.sort.value);
  if (controls.elements.show.value !== "all") p.set("show", controls.elements.show.value);
  const genres = [...filters.querySelectorAll('input[name="genres"]:checked')].map((b) => b.value);
  if (genres.length) p.set("genres", genres.join(","));
  for (const name of NUMBERS) {
    const value = filters.elements[name].value.trim().replace(",", ".");
    if (value) p.set(name, value);
  }
  const providers = providerBoxes.filter((box) => box.checked).map((box) => box.value);
  if (providers.length) p.set("providers", providers.join(","));
  if (filters.elements.rent_buy?.checked) p.set("rent_buy", "1");
  const theme = themeInput.value.trim();
  if (theme) p.set("theme", theme);
  return p;
}

function tile(item) {
  const node = el("article", { class: "tile", tabindex: "0", "aria-label": `${item.title}, Zwilling ${item.their_score_text}`, dataset: { filmId: item.film_id } });
  const yours = el("span", { class: "tile-yours", hidden: item.your_score === null || item.your_score === undefined, text: `du ${item.your_score ?? ""}` });
  node.append(
    el("div", { class: "tile-art" },
      el("img", { class: "tile-poster", src: item.poster_url, alt: "", loading: "lazy" }),
      el("span", { class: "tile-match", title: "Note des Zwillings" }, item.their_score_text),
      yours,
      offersNode(item, Boolean(filters.elements.rent_buy?.checked))),
    el("h3", { class: "tile-title", text: item.title, title: item.title }),
    el("p", { class: "tile-meta", text: [item.year, item.runtime ? `${item.runtime} Min.` : null].filter(Boolean).join(" · ") }),
  );
  node.addEventListener("click", () => open(item, yours));
  node.addEventListener("keydown", (e) => {
    if (e.target !== node) return;
    if (e.key === "Enter") open(item, yours);
    if (e.key === "t" || e.key === "T") openTrailer(item);
  });
  node.addEventListener("focus", () => setAmbient(item.poster_url));
  items.set(node, item);
  return node;
}

function open(item, yours) {
  openSheet({ ...item, reason: `Zwilling: ${item.their_score_text}${item.your_score !== null && item.your_score !== undefined ? ` · du: ${item.your_score}` : ""}` }, {
    onRate: async (score) => {
      try {
        await postJSON("/api/rate", { film_id: item.film_id, score, context: "twin" });
        item.your_score = score;
        yours.hidden = false;
        yours.textContent = `du ${score}`;
        toast(`„${item.title}“ mit ${score} bewertet`);
      } catch (error) {
        toast(error.message, "error");
      }
    },
  });
}

let request = 0;
let waitTimer = null;

async function load({ append = false, refresh = false } = {}) {
  const mine = ++request;
  clearTimeout(waitTimer);
  grid.setAttribute("aria-busy", "true");
  // A refresh keeps everything that was already on the page (the API returns at most 300).
  const limit = refresh ? Math.min(300, Math.max(PAGE, offset)) : PAGE;
  if (!append) offset = 0;
  const p = params();
  history.replaceState(null, "", p.toString() ? `?${p}` : location.pathname);
  const query = p.toString();
  p.set("offset", String(offset));
  p.set("limit", String(limit));
  try {
    const data = await getJSON(`/api/twins/${rank}?${p}`);
    if (mine !== request) return [];
    const focused = !append && grid.contains(document.activeElement) ? document.activeElement.dataset.filmId : null;
    const nodes = data.items.map(tile);
    if (append) grid.append(...nodes);
    else grid.replaceChildren(...nodes);
    offset += data.items.length;
    count.textContent = `${Math.min(offset, data.total)} von ${data.total} Filmen`;
    more.hidden = offset >= data.total;
    if (!append && data.items.length) setAmbient(data.items[0].poster_url);
    if (!data.total) grid.replaceChildren(el("p", { class: "muted", text: "Keine Filme in dieser Auswahl." }));
    const again = focused && grid.querySelector(`.tile[data-film-id="${focused}"]`);
    if (again) padFocus(again);
    showWaiting(data);
    if (data.loading) waitForData(query, mine);
    return nodes;
  } catch (error) {
    if (mine === request) toast(error.message, "error");
    return [];
  } finally {
    if (mine === request) grid.removeAttribute("aria-busy");
  }
}

function showWaiting(data) {
  hint.hidden = !data.waiting;
  const films = data.waiting === 1 ? "einem Film" : `${data.waiting} Filmen`;
  hint.textContent = data.loading
    ? `Bei ${films} laden noch Anbieter und Themen. Die Liste ergänzt sich gleich von selbst.`
    : `Bei ${films} fehlen noch Anbieter oder Themen.`;
}

// While the server still loads data, only the hint counts down; the list changes once, at the end.
function waitForData(query, mine) {
  waitTimer = setTimeout(async () => {
    try {
      const data = await getJSON(`/api/twins/${rank}?${query}${query ? "&" : ""}limit=1`);
      if (mine !== request) return;
      if (data.loading) {
        showWaiting(data);
        waitForData(query, mine);
      } else if (!document.querySelector(".sheet-layer")) {
        load({ refresh: true });
      } else {
        waitForData(query, mine);
      }
    } catch { /* the next filter change tries again */ }
  }, 3000);
}

function focusFirst() {
  const first = grid.querySelector(".tile");
  padFocus(first || themeInput);
  if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
}

controls.addEventListener("change", () => load());
controls.addEventListener("submit", (event) => event.preventDefault());
let timer = null;
const schedule = (delay = 250) => { clearTimeout(timer); timer = setTimeout(load, delay); };
filters.addEventListener("submit", (event) => { event.preventDefault(); schedule(0); });
filters.addEventListener("input", (event) => {
  if (event.target === mineBox) mineBoxes.forEach((box) => { box.checked = mineBox.checked; });
  syncChips();
  schedule();
});
themeInput.addEventListener("input", () => { syncChips(); schedule(350); });
themeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  schedule(0);
  themeInput.blur();
});
themeChips.forEach((chip) => chip.addEventListener("click", () => {
  themeInput.value = chip.getAttribute("aria-pressed") === "true" ? "" : chip.dataset.theme;
  play("toggle");
  syncChips();
  schedule(0);
}));
setupKeyboard({
  input: themeInput,
  osk: document.getElementById("osk"),
  toggle: document.getElementById("theme-keyboard"),
  onType: () => { syncChips(); schedule(450); },
  onDone: () => { clearTimeout(timer); load().then(focusFirst); },
  onCancel: () => schedule(0),
});
setupFilterPanel({
  form: filters,
  toggle: document.getElementById("toggle-filters"),
  storageKey: "fz-twin-filters-open",
  onReset: () => {
    const show = controls.elements.show.value;
    const sort = controls.elements.sort.value;
    history.replaceState(null, "", location.pathname);
    readUrl();
    controls.elements.show.value = show;
    controls.elements.sort.value = sort;
    load();
  },
});
more.addEventListener("click", async () => {
  const nodes = await load({ append: true });
  if (nodes[0]) nodes[0].focus({ focusVisible: true });
});

// Controller: Y plays the trailer of the focused film, B goes back to all twins.
document.addEventListener("fz:pad", (event) => {
  const { button } = event.detail;
  const node = document.activeElement;
  if (button === "y" && node && items.has(node)) {
    event.preventDefault();
    openTrailer(items.get(node));
  } else if (button === "b" && !document.querySelector(".sheet-layer") && filters.hidden) {
    event.preventDefault();
    location.href = "/zwillinge";
  }
});

readUrl();
load();
