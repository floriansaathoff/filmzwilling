// Browser flow for tests/test_e2e.py: search page with the controller only (on-screen keyboard,
// results with predictions, rating in the sheet) and the phone layout of the page.
// node tests/e2e/search_pad.mjs <base-url> [shot-dir]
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
  window.connectPad = () => { navigator.getGamepads = () => [pad]; window.dispatchEvent(new Event("gamepadconnected")); };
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
const api = async (path, body, method = "POST") => (await fetch(base + path, body ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})).json();
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

try {
  const queue = await api("/api/queue?limit=32");
  for (const [i, item] of queue.items.entries()) await api("/api/rate", { film_id: item.film_id, score: (i * 7) % 11, context: "queue" });
  for (let i = 0; i < 100 && !(await api("/api/recommendations?limit=1")).items?.length; i++) await wait(200);

  // --- desktop with controller ---
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.addInitScript(padScript);
  await page.goto(`${base}/suche`);
  await page.evaluate(() => window.connectPad());
  await wait(200);
  const press = async (...names) => { for (const n of names) await page.evaluate((b) => window.pad.press(b), n); };
  const focused = () => page.evaluate(() => document.activeElement?.dataset?.key || document.activeElement?.id || document.activeElement?.className);
  check((await focused()) === "search-input", `search field not focused: ${await focused()}`);
  await press("a");
  check(await page.isVisible("#osk"), "on-screen keyboard did not open");
  check((await focused()) === "A", `keyboard should start on A, got ${await focused()}`);
  await press("right", "right", "right", "right", "right");
  check((await focused()) === "H", `D-pad should reach H, got ${await focused()}`);
  await press("a", "left", "left", "left", "left", "left", "a");
  check((await page.inputValue("#search-input")) === "Ha", `typed "${await page.inputValue("#search-input")}"`);
  await press("x");
  check((await page.inputValue("#search-input")) === "H", "X should delete a character");
  await press("a");
  await press("start");
  check(!(await page.isVisible("#osk")), "Start should close the keyboard");
  await page.waitForSelector("#search-grid .tile", { timeout: 10000 });
  const tiles = await page.$$eval("#search-grid .tile", (n) => n.map((t) => t.querySelector(".tile-match")?.textContent || ""));
  check(tiles.length > 0, "no results");
  check(tiles.some((t) => /\d,\d/.test(t)), `no predicted notes in ${tiles.join(" | ")}`);
  check(new URL(page.url()).searchParams.get("q") === "Ha", "query not kept in the URL");
  if (shotDir) await page.screenshot({ path: `${shotDir}/search-desktop.png` });

  // Rate the first unrated hit with the controller in the sheet.
  for (let i = 0; i < 20; i++) {
    const own = await page.evaluate(() => document.activeElement?.classList?.contains("tile") && !document.activeElement.querySelector(".tile-yours"));
    if (own) break;
    await press("right");
  }
  const title = await page.evaluate(() => document.activeElement.querySelector(".tile-title").textContent);
  const filmId = await page.evaluate(() => Number(document.activeElement.dataset.filmId));
  await press("a");
  await page.waitForSelector(".sheet-layer");
  check(await page.isVisible(".sheet .meta-pill >> text=Prognose"), "sheet shows no prediction");
  for (let i = 0; i < 6 && !(await page.evaluate(() => Boolean(document.activeElement?.closest(".sheet-rate")))); i++) await press("down");
  check(await page.evaluate(() => Boolean(document.activeElement?.closest(".sheet-rate"))), "cannot reach the rating buttons");
  if (shotDir) await page.screenshot({ path: `${shotDir}/search-sheet.png` });
  const score = Number(await page.evaluate(() => document.activeElement.textContent));
  await press("a");
  await page.waitForSelector(`.tile[data-film-id="${filmId}"] .tile-yours`);
  await wait(400);
  const found = await api(`/api/search?q=${encodeURIComponent(title)}`);
  check(found.items.find((i) => i.film_id === filmId)?.own_score === score, "rating not stored");

  // --- phone ---
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  phone.on("pageerror", (e) => errors.push(String(e)));
  await phone.goto(`${base}/suche?q=Ha`);
  await phone.waitForSelector("#search-grid .tile");
  const overflow = () => phone.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  check((await overflow()) <= 0, "phone: sideways scrolling on the search page");
  if (shotDir) await phone.screenshot({ path: `${shotDir}/search-phone.png` });
  await phone.tap("#search-keyboard");
  check(await phone.isVisible("#osk"), "phone: keyboard toggle");
  check((await overflow()) <= 0, "phone: keyboard wider than the screen");
  await wait(600);
  const keyBox = await phone.locator('[data-key="Q"]').boundingBox();
  check(keyBox.height >= 44, `phone: keys too small to tap (${keyBox.height}px)`);
  await phone.tap('[data-key="space"]');
  if (shotDir) await phone.screenshot({ path: `${shotDir}/search-phone-keyboard.png` });

  check(errors.length === 0, `page errors: ${errors.join("; ")}`);
  console.log(JSON.stringify({ ok: true, results: tiles.length }));
} catch (error) {
  console.error(String(error && error.stack || error), errors);
  process.exitCode = 1;
} finally {
  await browser.close();
}
