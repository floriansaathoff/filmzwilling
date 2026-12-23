// Browser flow for tests/test_e2e.py: provider filter and theme search on a twin's page, with
// the controller only, and the phone layout of the page.
// node tests/e2e/twin_filters.mjs <base-url> [shot-dir]
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.argv[2];
const shotDir = process.argv[3];
const browser = await chromium.launch();
const errors = [];
const padScript = () => {
  const names = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "home"];
  const pad = { id: "Test Controller (STANDARD GAMEPAD)", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0], buttons: names.map(() => ({ pressed: false, value: 0 })) };
  navigator.getGamepads = () => [pad];
  window.pad = {
    async press(name) {
      const b = pad.buttons[names.indexOf(name)];
      b.pressed = true; b.value = 1;
      await new Promise((r) => setTimeout(r, 120));
      b.pressed = false; b.value = 0;
      await new Promise((r) => setTimeout(r, 60));
    },
  };
};
const check = (cond, message) => { if (!cond) throw new Error(message); };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (path, body) => (await fetch(base + path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})).json();

try {
  const queue = await api("/api/queue?limit=32");
  for (const [i, item] of queue.items.entries()) await api("/api/rate", { film_id: item.film_id, score: (i * 7) % 11, context: "queue" });
  for (let i = 0; i < 100 && !(await api("/api/recommendations?limit=1")).items?.length; i++) await wait(200);

  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.addInitScript(padScript);
  const press = async (...names) => { for (const n of names) await page.evaluate((b) => window.pad.press(b), n); };
  const active = (fn) => page.evaluate(fn);
  const total = async () => Number((await page.textContent("#twin-count")).match(/von (\d+)/)[1]);
  const settle = async (test, message) => {
    // Only a finished list counts: the URL changes before the answer arrives.
    for (let i = 0; i < 80; i++) {
      if (!(await page.$("#twin-grid[aria-busy]")) && await test()) return;
      await wait(100);
    }
    throw new Error(message);
  };
  const param = (name) => new URL(page.url()).searchParams.get(name);
  await page.goto(`${base}/zwillinge/1`);
  await page.waitForSelector("#twin-grid .tile");
  const everything = await total();
  check(await page.locator("#twin-grid .offers > *").count() > 0, "no providers on the posters");

  // --- theme: field, on-screen keyboard, "Fertig" ---
  await press("down");
  for (let i = 0; i < 12 && (await active(() => document.activeElement.id)) !== "theme-input"; i++) await press("down");
  check(await active(() => document.activeElement.id) === "theme-input", "theme field not reachable with the D-pad");
  await press("a");
  check(await page.isVisible("#osk"), "A on the field does not open the keyboard");
  check(await active(() => document.activeElement.dataset.key) === "A", "keyboard has no focus");
  const rows = ["1234567890ß", "QWERTZUIOPÜ", "ASDFGHJKLÖÄ", "YXCVBNM-':&"];
  const place = (key) => { const row = rows.findIndex((r) => r.includes(key)); return [row, rows[row].indexOf(key)]; };
  for (const letter of "HEIST") {
    for (let i = 0; i < 30; i++) {
      const [row, col] = place(await active(() => document.activeElement.dataset.key));
      const [toRow, toCol] = place(letter);
      if (row === toRow && col === toCol) break;
      await press(row !== toRow ? (row < toRow ? "down" : "up") : col < toCol ? "right" : "left");
    }
    await press("a");
  }
  const typed = await page.inputValue("#theme-input");
  check(typed === "Heist", `typed ${typed}`);
  if (shotDir) { await wait(800); await page.screenshot({ path: `${shotDir}/theme-keyboard.png` }); }
  await press("start");
  check(!(await page.isVisible("#osk")), "Start does not close the keyboard");
  check(!(await page.isVisible("#filters")), "Start in the keyboard also opened the filters");
  await settle(async () => param("theme") === "Heist" && (await total()) < everything, "theme does not filter");
  const heist = await total();
  check(heist > 0, "no film for the theme");
  await settle(() => active(() => document.activeElement?.classList.contains("tile")), "focus is not on the first hit");
  check(await page.getAttribute('[data-theme="Heist"]', "aria-pressed") === "true", "chip does not follow the text");

  // B in the open keyboard closes it and stays on the page.
  await page.focus("#theme-input");
  await press("a", "b");
  check(!(await page.isVisible("#osk")) && page.url().includes("/zwillinge/1"), "B leaves the page from the keyboard");

  // --- theme chips: down from the field, right, A ---
  await press("down");
  check(await active(() => Boolean(document.activeElement.dataset.theme)), "chips not reachable from the field");
  for (let i = 0; i < 20 && (await active(() => document.activeElement.dataset.theme)) !== "Halloween"; i++) await press("right");
  await wait(600);
  const last = await active(() => { const r = document.activeElement.getBoundingClientRect(); return { theme: document.activeElement.dataset.theme, right: r.right }; });
  check(last.theme === "Halloween" && last.right <= 1280, `last chip not reachable or hidden: ${JSON.stringify(last)}`);
  await page.focus('[data-theme="Heist"]');
  await press("a");
  await settle(async () => (await total()) === everything, "second press does not clear the theme");

  // --- providers in the filter panel ---
  await press("start");
  await settle(() => page.isVisible("#filters"), "Start does not open the filters");
  check(await active(() => document.activeElement.id) === "providers-mine", "filters do not start with my providers");
  await press("a");
  await settle(async () => param("providers") && (await total()) < everything, "my providers do not filter");
  const mine = await total();
  await page.waitForFunction(() => [...document.querySelectorAll("#twin-grid .tile")].every((t) => t.querySelector(".offers > *")));
  if (shotDir) { await wait(600); await page.screenshot({ path: `${shotDir}/twin-providers.png` }); }
  await press("right", "a");
  check(!(await page.isChecked("#providers-mine")), "my providers stays on without one of them");
  await settle(async () => (await total()) <= mine, "removing a provider widens the list");
  // Both filters together, kept in the URL after a reload.
  await page.click('[data-theme="Weihnachten"]');
  await settle(async () => param("theme") === "Weihnachten" && (await total()) < mine, "filters do not combine");
  const combined = await total();
  await page.reload();
  await page.waitForSelector("#twin-grid .tile, #twin-grid .muted");
  await settle(async () => (await page.textContent("#twin-count")) !== "" && (await total()) === combined, "filters lost after a reload");
  if (shotDir) await page.screenshot({ path: `${shotDir}/twin-combined.png` });
  await page.focus("#providers-mine");
  await press("x");
  await settle(async () => (await total()) === everything && !param("providers") && !param("theme"), "X does not reset");

  // --- data still loading (simulated: the demo is offline): one update at the end ---
  let polls = 0;
  await page.route("**/api/twins/1?*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    polls += 1;
    const loading = polls < 3;
    await route.fulfill({ response, json: { ...body, waiting: loading ? 40 - polls : 0, loading, items: loading ? body.items.slice(0, 3) : body.items } });
  });
  await page.click('[data-theme="Zeitreise"]');
  await page.waitForSelector("#twin-hint:not([hidden])");
  check(/39 Filmen laden/.test(await page.textContent("#twin-hint")), "no hint while loading");
  await page.focus("#twin-grid .tile");
  const kept = await active(() => document.activeElement.dataset.filmId);
  await page.waitForSelector("#twin-hint", { state: "hidden", timeout: 12000 });
  check(await active(() => document.activeElement.dataset.filmId) === kept, "focus lost when the list was completed");

  // --- phone ---
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  phone.on("pageerror", (e) => errors.push(String(e)));
  await phone.goto(`${base}/zwillinge/1`);
  await phone.waitForSelector("#twin-grid .tile");
  const overflow = () => phone.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  check((await overflow()) <= 0, "phone: sideways scrolling");
  await phone.tap('[data-theme="Weihnachten"]');
  await phone.waitForFunction(() => new URLSearchParams(location.search).get("theme") === "Weihnachten");
  const chip = await phone.locator('[data-theme="Weihnachten"]').boundingBox();
  check(chip.height >= 44, `phone: chips too small (${chip.height}px)`);
  await wait(500);
  if (shotDir) await phone.screenshot({ path: `${shotDir}/twin-phone.png` });
  await phone.tap("#toggle-filters");
  check((await overflow()) <= 0, "phone: filters wider than the screen");

  check(errors.length === 0, `page errors: ${errors.join("; ")}`);
  console.log(JSON.stringify({ ok: true, everything, heist, mine, combined }));
} catch (error) {
  console.error(String(error && error.stack || error), errors);
  process.exitCode = 1;
} finally {
  await browser.close();
}
